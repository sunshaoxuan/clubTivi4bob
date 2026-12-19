"""Authored pages only; no network."""
from datetime import date, datetime, timezone
import gzip
import io
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import epg_discovery as discovery
import epg_guide_index as index
import epg_ingest as ingest
import epg_public_guides as guides
import epg_site_guides as sites

NOW = 1797613200
at = lambda *v: datetime(*v, tzinfo=timezone.utc).timestamp()


def row(begins, ends, title):
    return (f'<tr class="tbl_EPG_row"><td><time datetime="{begins}">x</time></td><td><time datetime="{ends}">x</time></td>'
            f'<td><div class="div_program_title_on_channel"><a><span>{title}</span></a></div></td></tr>')


def test_hours_follow_the_offset_the_page_states():
    page = 'utc: true,\nutcOffset: -8\n' + row('23:00', '01:00', 'Cine &amp; más') + row('01:00', '01:30', 'Noticias') + row('22:30', '00:15', 'Fútbol')
    rows = list(sites.Gatotv().parse('x', date(2026, 12, 19), page))
    assert rows == [('x', at(2026, 12, 19, 7), at(2026, 12, 19, 9), 'Cine & más'), ('x', at(2026, 12, 19, 9), at(2026, 12, 19, 9, 30), 'Noticias'),
                    ('x', at(2026, 12, 20, 6, 30), at(2026, 12, 20, 8, 15), 'Fútbol')]
    with pytest.raises(ingest.EpgError, match='missing_timezone'):
        list(sites.Gatotv().parse('x', date(2026, 12, 19), row('01:00', '02:00', 'No clock')))


def test_a_region_stays_with_the_name():
    page = '<a href="/canal/antena_3" title="x">Canal <b>Antena 3</b></a><a href="https://www.gatotv.com/canal/espn_mx">Canal ESPN (México)</a>'
    assert sites.Gatotv().channels(lambda _: page.encode()) == {'antena_3': ['Canal Antena 3', 'Antena 3'], 'espn_mx': ['Canal ESPN (México)']}


def test_hong_kong_hours_and_labels():
    value = [{'network_code': 'J', 'item': [{'epg': [
        {'start_datetime': '2026-12-19 20:00:00', 'programme_title_tc': '晚間新聞[粵]'}, {'start_datetime': '2026-12-19 20:30:00', 'programme_title_tc': '劇集'}]}]}]
    assert list(sites.MyTvSuper().parse(value)) == [('J', at(2026, 12, 19, 12), at(2026, 12, 19, 12, 30), '晚間新聞')]
    names = sites.MyTvSuper().channels(lambda _: json.dumps({'channels': [{'network_code': 'E', 'name_tc': '娛樂新聞台 (免費)', 'name_en': 'News'}]}))
    assert names == {'E': ['娛樂新聞台', 'News', 'TVB娛樂新聞台']}


class Opener:
    def __init__(self, pages):
        self.pages, self.asked = pages, []

    def open(self, request, timeout):
        self.asked.append((request.full_url, request.get_header('User-agent')))
        body = self.pages[request.full_url]
        if isinstance(body, Exception):
            raise body
        return io.BytesIO(body)


@pytest.mark.parametrize('rules,allowed', [(b'User-agent: *\nDisallow: /private', True), (b'User-agent: *\nDisallow: /', False),
                                           (ConnectionResetError(), False), (b'<html>no such page</html>', True)])
def test_a_page_is_read_only_with_permission_and_slowly(rules, allowed):
    opener, waits = Opener({'https://example.org/robots.txt': rules, 'https://example.org/a?x=1': b'page'}), []
    read = sites.Reader(opener, sleep=waits.append)
    if not allowed:
        with pytest.raises(ingest.EpgError, match='robots_disallow'):
            read('https://example.org/a?x=1')
        return
    assert read('https://example.org/a?x=1') == read('https://example.org/a?x=1') == b'page'
    assert waits == [sites.PAUSE] and {agent for _, agent in opener.asked} == {sites.AGENT}
    read.started -= sites.RUN_SECONDS + 1
    with pytest.raises(ingest.EpgError, match='fetch_deadline'):
        read('https://example.org/a?x=1')


class Site:
    home = page = 'https://example.org/list'

    def __init__(self):
        self.asked, self.broken = [], False

    def channels(self, read):
        return {'1': ['Alpha'], '2': ['Nobody has a card for this'], '../3': ['Alpha']}

    def programmes(self, read, ids, now):
        self.asked.append(ids)
        if self.broken:
            raise ingest.EpgError('http_403')
        return [(i, now + 3600 * h, now + 3600 * h + 3600, f'Show <{h}>') for i in ids for h in range(-1, 12)]


def test_a_site_becomes_a_guide_and_keeps_its_last_file(tmp_path, monkeypatch):
    card = {'id': 'guide-a', 'name': 'Alpha', 'epgId': 'Alpha.nl@SD', 'countryCode': 'NL', 'regionCode': None, 'routes': []}
    monkeypatch.setattr(discovery, 'load_catalog', lambda _: ({'version': 'fixture'}, [card]))
    discovery._INDEX.clear()
    site = Site()
    monkeypatch.setattr(sites, 'SITES', {'demo': (site, ('NL',), 'example.org', {})})
    monkeypatch.setattr(guides, 'SOURCES', ())
    reader = type('Pages', (), {'pages': 3})
    assert guides.all_guides({}, tmp_path / 'epg') == {}
    first = sites.run(tmp_path, now=NOW, reader=reader)
    assert (first['state'], first['channels'], first['programmes'], site.asked) == ('updated', 1, 13, [{'1'}])
    assert sites.run(tmp_path, now=NOW + 60, reader=reader)['state'] == 'idle'
    with ingest.database(tmp_path / 'epg') as conn:
        discovery.sync_catalog(conn, {'version': 'fixture'}, [card], NOW)
    read = guides.run(tmp_path, now=NOW, fetcher=lambda *_: pytest.fail('no network for a local file'))
    assert (read['guidesRead'], read['newChannels'], read['error']) == (1, 1, None)
    site.broken = True
    failed = sites.run(tmp_path, now=NOW + sites.REFRESH, reader=reader)
    assert (failed['state'], failed['error']) == ('failed', 'http_403')
    with gzip.open(tmp_path / 'epg/site-guides/demo.xml.gz', 'rt', encoding='utf8') as kept:
        assert 'Show &lt;3&gt;' in kept.read()
    assert sites.run(tmp_path, now=NOW + sites.REFRESH + 1800, reader=reader)['state'] == 'idle'


def test_one_broken_page_does_not_cost_the_site():
    def rows(own):
        if own == '3':
            raise ingest.EpgError('http_500')
        return [own]
    assert list(sites.each({str(n) for n in range(1, 8)}, rows)) == ['1', '2', '4', '5', '6', '7']

    def refused(_):
        raise ingest.EpgError('http_403')
    with pytest.raises(ingest.EpgError, match='http_403'):
        list(sites.each({'1'}, refused))


def test_sites_are_well_formed():
    assert {s['direct'] for s in sites.guides()} <= index.MAPPED
    for source in sites.guides():
        guides.validate_public_url(source['url'])
    assert all(s['refreshSeconds'] + guides.AHEAD + guides.EXTEND <= guides.KNOWN for s in sites.guides())
