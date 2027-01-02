"""Authored guides and an isolated database; no network and no real approvals."""
from datetime import datetime, timezone
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import sys

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import catalog_inventory
import epg_coverage
import epg_discovery as discovery
import epg_ingest as ingest
import epg_guide_index as index
import epg_public_guides as guides
import epg_store as store

NOW = 1797613200
CN = {'id': 'guide-a', 'name': '湖南卫视', 'epgId': None, 'countryCode': 'CN', 'regionCode': None, 'routes': []}
ZDF = {'id': 'guide-z', 'name': 'ZDF HD', 'epgId': 'ZDF.de@SD', 'countryCode': 'DE', 'regionCode': None, 'routes': []}
A, B = guides.SOURCES[0], guides.SOURCES[1]


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime('%Y%m%d%H%M%S +0000')


def guide(*stations, hours=10, label='Show'):
    """Hourly programmes from one hour ago: (id, display name) pairs."""
    body = ''.join(f'<channel id="{i}"><display-name lang="x">{n}</display-name></channel>' for i, n in stations)
    for i, _ in stations:
        body += ''.join(f'<programme channel="{i}" start="{stamp(NOW + 3600 * h)}" stop="{stamp(NOW + 3600 * h + 3600)}">'
                        f'<title>{label} {h}</title><desc>not kept</desc></programme>' for h in range(-1, hours))
    return ('<?xml version="1.0"?><!DOCTYPE tv SYSTEM "xmltv.dtd"><tv>' + body + '</tv>').encode()


@pytest.fixture
def world(tmp_path, monkeypatch):
    channels = [dict(CN), dict(ZDF)]
    monkeypatch.setattr(discovery, 'load_catalog', lambda _: ({'version': 'fixture'}, channels))
    monkeypatch.setattr(catalog_inventory, 'DATA', tmp_path)
    monkeypatch.setattr(guides, 'SOURCES', (A, B))
    discovery._INDEX.clear()

    def sync():
        with ingest.database(tmp_path / 'epg') as conn:
            discovery.sync_catalog(conn, {'version': 'fixture'}, channels, NOW)
    sync()
    return tmp_path, channels, sync


def serve(bodies):
    def fetch(source, target):
        body = bodies.get(source['id'], b'<tv/>')
        if isinstance(body, Exception):
            raise body
        target.write(body)
        return hashlib.sha256(body).hexdigest()
    return fetch


def published(root, now=NOW):
    with ingest.database(root / 'epg') as conn:
        try:
            payload = store.build_payload(conn, now)
        except ingest.EpgError:
            return {}
    return {c['id']: [(p['startUtc'], p['title']) for p in payload['programmes'] if p['channelId'] == c['id']]
            for c in payload['channels']}


def found(channels, body, countries=('CN', 'HK', 'MO', 'TW'), names={}, direct={}, **options):
    return guides.matches(guides.Cards(channels, names), {'countries': countries, **options}, io.BytesIO(body), NOW, direct)


def matched(*args, **options):
    """Channel ID: (how, the guide's own ID)."""
    return {i: (tier, own) for i, (_, tier, own, _, _) in found(*args, **options)[0].items()}


def test_exact_names_are_published_with_compact_provenance(world):
    root, _, _ = world
    result = guides.run(root, now=NOW, fetcher=serve({A['id']: gzip.compress(guide(('x1', '湖南卫视高清'), ('x2', '湖南卫视国际')))}))
    assert (result['matched'], result['newChannels'], result['coveredChannels'], result['error']) == (1, 1, 1, None)
    assert [t for _, t in published(root)['guide-a']] == [f'Show {h}' for h in range(-1, 10)]
    with ingest.database(root / 'epg') as conn:
        payload = store.build_payload(conn, NOW)
        assert set(payload['programmes'][0]['provenance']) == {'approval'}
        assert payload['channels'][0]['catalogIdentityHash'] == discovery.fingerprint({k: CN[k] for k in
            ('id', 'name', 'epgId', 'countryCode', 'regionCode')})
        assert epg_coverage.summarize(conn, NOW)['currentAndFutureChannels'] == 1
        assert conn.execute('SELECT locked FROM epg_mapping_approvals').fetchone()[0] == 0
    with ingest.database(root / 'epg') as conn:  # a later change of the approval withdraws the rows
        conn.execute('UPDATE epg_mapping_approvals SET confidence=0.99')
    assert published(root) == {}


@pytest.mark.parametrize('channel,expected', [
    ({'name': 'ZDF', 'epgId': 'ZDF.de@SD', 'countryCode': 'DE'}, True),
    ({'name': 'ZDF', 'epgId': 'ZDF.at', 'countryCode': 'DE'}, False),
    ({'name': 'ZDF', 'epgId': 'Other.de', 'countryCode': 'DE'}, False),
    ({'name': 'M6', 'epgId': None, 'countryCode': 'FR'}, False),
    ({'name': 'True Crime', 'epgId': 'TrueCrime.uk@SD', 'countryCode': 'GB'}, True),
    ({'name': 'Матч!', 'epgId': None, 'countryCode': 'RU'}, True),
    ({'name': 'Матч!', 'epgId': 'Match.by', 'countryCode': 'RU'}, False),
    ({'name': 'CCTV-1', 'epgId': None, 'countryCode': 'CN'}, True),
    ({'name': 'ETV', 'epgId': None, 'countryCode': 'TW'}, False)])
def test_the_catalogue_identifier_must_agree(channel, expected):
    assert bool(guides.identifier_agrees(channel)) is expected


def shifted_in_part(body, minutes=25):
    """The programmes of station y begin later by a part of an hour."""
    def move(match):
        moved = datetime.strptime(match[2].decode(), '%Y%m%d%H%M%S').replace(tzinfo=timezone.utc).timestamp() + minutes * 60
        return match[1] + stamp(moved)[:14].encode()
    return re.sub(rb'(channel="y" start="|(?<=channel="y" start="\d{14} \+0000" )stop=")(\d{14})', move, body)


def test_ambiguous_names_and_useless_schedules_are_left_out():
    card = dict(CN)
    assert found([card], guide(('x', '湖南卫视')))[0].keys() == {'guide-a'}
    assert not found([card, {**card, 'id': 'twin'}], guide(('x', '湖南卫视')))[0]
    assert found([{**card, 'epgId': '湖南卫视'}, {**card, 'id': 'twin'}], guide(('x', '湖南卫视')))[0].keys() == {'guide-a'}
    assert not found([card], guide(('x', '湖南卫视+1')))[0]
    assert not found([card], guide(('x', '湖南卫视')), countries=('DE',))[0]
    # The same name twice in the guide: fine when both say the same.
    twice = guide(('x', '湖南卫视'), ('y', '湖南卫视'))
    assert matched([card], twice) == {'guide-a': ('name', 'x')}
    other = guide(('x', '湖南卫视')).replace(b'</tv>', b'') + shifted_in_part(guide(('y', '湖南卫视'), label='Other')).split(b'<tv>')[1]
    result = found([card], other)
    assert not result[0] and result[1]['ambiguous_in_guide'] == 1
    placeholder = guide(('x', '湖南卫视'), label='精彩节目').decode()
    for useless in (placeholder, placeholder.replace('+0000', ''), guide(('x', '湖南卫视'), hours=1).decode()):
        assert found([card], useless.encode())[0] == {}


def test_overlaps_are_trimmed_and_mixed_feeds_refused():
    line = [(NOW + 600 * i, NOW + 600 * i + 600, f'Show {i}') for i in range(-1, 20)]
    late = [(a, b + (60 if i == 3 else 0), t) for i, (a, b, t) in enumerate(line)]
    assert guides.schedule(late, NOW) == line
    assert guides.schedule(line + [(a + 300, b + 300, 'Other ' + t) for a, b, t in line], NOW) is None


def test_entities_and_broken_archives_are_refused():
    evil = guide(('x', '湖南卫视')).replace(b'<!DOCTYPE tv SYSTEM "xmltv.dtd">', b'<!DOCTYPE tv [<!ENTITY a "b">]>')
    with pytest.raises(ingest.EpgError, match='unsafe_xml_declaration'):
        found([dict(CN)], evil)
    with pytest.raises(ingest.EpgError, match='invalid_gzip'):
        found([dict(CN)], gzip.compress(guide(('x', '湖南卫视')))[:-20])
    with pytest.raises(ingest.EpgError, match='invalid_xml'):
        found([dict(CN)], b'<html><p>')


def test_reviewed_publisher_and_withdrawn_mappings_are_not_touched(world):
    root, _, _ = world
    guides.run(root, now=NOW, fetcher=serve({A['id']: guide(('x', '湖南卫视'))}))
    for change in ('revoked=1', 'locked=1', "evidence=json_set(evidence,'$.automaticAdmission','publisher_provider_id_v1')"):
        with ingest.database(root / 'epg') as conn:
            saved = conn.execute('SELECT * FROM epg_mapping_approvals').fetchone()
            conn.execute('UPDATE epg_mapping_approvals SET ' + change)
            conn.execute('UPDATE source_health SET next_retry=CASE id WHEN ? THEN 0 ELSE 1e12 END', (A['id'],))
            expected = tuple(conn.execute('SELECT * FROM epg_mapping_approvals').fetchone())
        result = guides.run(root, now=NOW + 3600, fetcher=serve({A['id']: guide(('x', '湖南卫视'), label='New')}))
        with ingest.database(root / 'epg') as conn:
            assert result['coveredElsewhere'] == 1 and tuple(conn.execute('SELECT * FROM epg_mapping_approvals').fetchone()) == expected
            conn.execute('INSERT OR REPLACE INTO epg_mapping_approvals VALUES(?,?,?,?,?,?,?,?,?,?)', tuple(saved))
    with ingest.database(root / 'epg') as conn:
        conn.execute('UPDATE epg_data_grants SET revoked=1')
        conn.execute('UPDATE source_health SET next_retry=0 WHERE id=?', (A['id'],))
    assert guides.run(root, now=NOW + 7200, fetcher=serve({A['id']: guide(('x', '湖南卫视'))}))['error'] == 'source_disabled_by_operator'
    assert published(root) == {}


def moved(body, hours):
    return re.sub(r'\d{14} \+0000', lambda m: stamp(datetime.strptime(m[0], '%Y%m%d%H%M%S +0000').replace(
        tzinfo=timezone.utc).timestamp() + hours * 3600), body.decode()).encode()


def use(monkeypatch, *names, **options):
    """Replace the guide list by fixtures; options by name."""
    made = [{**A, 'id': 'public-guide-' + n, 'url': f'https://{n}.example.org/g.xml', **options.get(n, {})} for n in names]
    monkeypatch.setattr(guides, 'SOURCES', tuple(made))
    return ['public-guide-' + n for n in names]


def titles(root, now=NOW):
    return {i: rows[0][1].split()[0] for i, rows in published(root, now).items()}


STATIONS = [(f'x{i}', f'卫视{"甲乙丙丁戊"[i]}') for i in range(5)]


@pytest.fixture
def five(world):
    root, channels, sync = world
    channels[:] = [{**CN, 'id': f'guide-{i}', 'name': name} for i, (_, name) in enumerate(STATIONS)]
    discovery._INDEX.clear()
    sync()
    return root


def test_names_ids_and_feeds_lead_to_the_right_card():
    def card(i, name, epg=None, country='DE', urls=()):
        return {'id': i, 'name': name, 'epgId': epg, 'countryCode': country, 'regionCode': None, 'routes': [{'url': u} for u in urls]}
    names = {'Alpha.de': ['alpha', 'alphatv'], 'Beta.de': ['beta'], 'Beta.at': ['beta'], 'Twin1.de': ['twin'], 'Twin2.de': ['twin']}
    alpha = card('a', 'Alpha TV (Germany) (576i)', 'Alpha.de@SD')
    # A spelling known only to the channel database, accents, and the publisher's suffix.
    assert matched([alpha], guide(('1', 'Álpha')), ('DE',), names) == {'a': ('alias', '1')}
    assert matched([alpha], guide(('1', 'Alpha TV.de')), ('DE',), names, suffix=True) == {'a': ('name', '1')}
    assert not matched([alpha], guide(('1', 'Alpha TV.de')), ('DE',), names)
    assert not matched([alpha], guide(('1', 'Alpha')), ('AT',), names)
    # Every card of one station, but no other feed of it.
    cards = [alpha, card('a2', 'Alpha', 'Alpha.de@HD'), card('a3', 'Alpha West', 'Alpha.de@West')]
    assert matched(cards, guide(('1', 'Alpha')), ('DE',), names).keys() == {'a', 'a2'}
    assert matched(cards, guide(('west', 'whatever')), (), names, {'west': ['Alpha.de', 'West']}) == {'a3': ('direct', 'west')}
    # A name two stations share, a card with another station's ID, a station renamed since.
    assert not matched([card('t', 'Twin One', 'Twin1.de')], guide(('1', 'Twin')), ('DE',), names)
    assert not matched([card('w', 'Gamma', 'Beta.de')], guide(('1', 'Beta')), ('DE',), names)
    renamed = guides.Cards([card('o', 'Old Alpha', 'OldAlpha.de')], names, {'OldAlpha.de': 'Alpha.de'})
    assert renamed.station == {'o': 'Alpha.de'}
    # A streaming service's own channel ID in a route.
    own = '5ebc8688f3697d00072f7cf8'
    streamed = card('p', 'Fights', None, 'US', [f'https://stream.example.org/channel/{own}/master.m3u8'])
    assert matched([streamed], guide((own, 'Other name')), (), platform='PlutoTV') == {'p': ('route', own)}
    assert not matched([streamed], guide((own, 'Other name')), ())
    short = card('r', 'Fights', None, 'US', ['https://jmp2.uk/rok-123'])
    assert matched([short], guide(('123', 'Other name')), (), platform='Roku') == {'r': ('route', '123')}
    assert not matched([short], guide(('123', 'Other name')), (), platform='PlutoTV')
    # A full Chinese name with or without "station"; short names keep it.
    assert matched([card('n', '三立新闻', None, 'TW')], guide(('1', '三立新聞台'))) == {'n': ('name', '1')}
    both = [card('n', '三立新闻', '三立新闻HD', 'TW'), card('n2', '三立新闻台', None, 'TW')]
    assert matched(both, guide(('1', '三立新聞台'))).keys() == {'n', 'n2'}
    assert not matched([card('j', '翡翠', None, 'HK')], guide(('1', '翡翠台')))
    # Traditional and simplified script, as two cards or one.
    scripts = [card('s1', '民視新聞', None, 'TW'), card('s2', '民视新闻', None, 'TW')]
    assert matched(scripts, guide(('1', '民視新聞台'), ('2', '民視新聞'))) == {'s1': ('name', '1'), 's2': ('name', '1')}


def test_failures_and_dropped_stations_keep_the_last_schedule(world):
    root, _, _ = world
    guides.run(root, now=NOW, fetcher=serve({A['id']: guide(('x', '湖南卫视'))}))
    before, later = published(root), NOW + A['refreshSeconds']
    down = guides.run(root, now=later, fetcher=serve({A['id']: ingest.EpgError('http_503')}))
    assert (down['error'], down['failedGuides'], down['coveredChannels']) == ('http_503', 1, 1)
    assert published(root) == before
    assert guides.run(root, now=later + 899, fetcher=serve({}))['guidesRead'] == 0
    dropped = guides.run(root, now=later + 900, fetcher=serve({A['id']: guide(('other', '别的台'))}))
    assert dropped['matched'] == 0 and published(root) == before
    assert guides.run(root, now=later + 900 + 2 * 86400, fetcher=serve({}))['guidesRead'] == 0  # nothing of ours: rarely read


def test_a_schedule_is_extended_from_what_is_known_without_reading_again(world, monkeypatch):
    root, _, _ = world
    use(monkeypatch, 'one', one={'refreshSeconds': 86400})
    body = serve({'public-guide-one': guide(('x', '湖南卫视'), hours=50)})
    guides.run(root, now=NOW, fetcher=body)
    last = lambda now: published(root, now)['guide-a'][-1][0]
    assert last(NOW) == NOW + 17 * 3600
    assert guides.run(root, now=NOW + 7 * 3600, fetcher=serve({}))['kept'] == 1 and last(NOW + 7 * 3600) == NOW + 17 * 3600
    result = guides.run(root, now=NOW + 12 * 3600, fetcher=serve({}))
    assert (result['guidesRead'], result['updatedChannels']) == (0, 1) and last(NOW + 12 * 3600) == NOW + 29 * 3600


def test_renamed_card_is_matched_again_soon(world):
    root, channels, sync = world
    serve_all = serve({A['id']: guide(('x', '湖南卫视'), ('y', '湖南都市'))})
    guides.run(root, now=NOW, fetcher=serve_all)
    channels[0] = {**CN, 'name': '湖南都市'}
    sync()
    assert published(root) == {} and guides.run(root, now=NOW + 60, fetcher=serve_all)['guidesRead'] == 0
    result = guides.run(root, now=NOW + 1900, fetcher=serve_all)
    assert result['updatedChannels'] == 1 and 'guide-a' in published(root)


def test_guides_read_before_the_comparison_existed_are_read_again(world):
    root, _, _ = world
    body = serve({A['id']: guide(('x', '湖南卫视'))})
    guides.run(root, now=NOW, fetcher=body)
    with ingest.database(root / 'epg') as conn:
        conn.execute('DROP TABLE epg_guide_candidates')
    assert guides.run(root, now=NOW + 60, fetcher=body)['matched'] == 1
    assert guides.run(root, now=NOW + 120, fetcher=serve({}))['guidesRead'] == 0


def test_a_busy_writer_costs_the_guide_nothing(world):
    import fcntl
    root, _, _ = world
    with (root / 'epg/worker.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert guides.run(root, now=NOW, lock_wait=0, fetcher=serve({A['id']: guide(('x', '湖南卫视'))}))['state'] == 'waiting_for_lock'
    result = guides.run(root, now=NOW + 1, fetcher=serve({}))  # compared now, without another download
    assert (result['guidesRead'], result['newChannels']) == (0, 1)


def test_most_guides_decide_and_an_even_dispute_shows_nothing(world, monkeypatch):
    root, _, _ = world
    a, b, c = use(monkeypatch, 'aa', 'bb', 'cc')
    wrong, right = guide(('x', '湖南卫视'), label='Wrong'), guide(('x', '湖南卫视'), label='Right')
    half = wrong.replace(b'channel="x" start', b'channel="y" start').replace(b'id="x"', b'id="y"')
    wrong = shifted_in_part(half)
    result = guides.run(root, now=NOW, fetcher=serve({a: wrong, b: right}))
    assert result['disputed'] == 1 and published(root) == {}
    with ingest.database(root / 'epg') as conn:
        conn.execute('UPDATE source_health SET next_retry=0 WHERE id=?', (c,))
    assert guides.run(root, now=NOW + 1, fetcher=serve({c: right}))['newChannels'] == 1 and titles(root) == {'guide-a': 'Right'}
    # The one in use stays when it stands against one other guide.
    with ingest.database(root / 'epg') as conn:
        used = conn.execute('SELECT source_id FROM epg_mapping_approvals').fetchone()[0]
        conn.execute('DELETE FROM epg_guide_candidates WHERE source_id=?', ((b, c)[used == b],))
    assert guides.run(root, now=NOW + 2, fetcher=serve({}))['kept'] == 1


def test_editions_of_one_day_are_not_a_dispute():
    line = [(NOW + 3600 * i, NOW + 3600 * i + 3600, f'节目{i}号内容') for i in range(-1, 12)]
    other = [(a, b, t if i % 4 == 0 else f'另外{i}') for i, (a, b, t) in enumerate(line)]
    other = [(a + (1200 if i % 4 else 0), b + (1200 if (i + 1) % 4 else 0), t) for i, (a, b, t) in enumerate(other)]
    said = {'public-guide-a': {'line': line, 'tier': 'name', 'until': NOW}, 'public-guide-b': {'line': other, 'tier': 'name', 'until': NOW}}
    known = {s: {'id': s, 'countries': ['CN']} for s in said}
    assert guides.relation(line, other) == 'other'
    ranked, _ = guides.grouped(said, known, 'CN')
    assert guides.settle(ranked, said) in (['public-guide-a'], ['public-guide-b'])
    # Two days with nothing in common: a third guide decides, else the one in use stays.
    stranger = [(a + 1500, b + 1500, f'别的{i}') for i, (a, b, _) in enumerate(line)]
    said['public-guide-b']['line'] = stranger
    assert guides.settle(guides.grouped(said, known, 'CN')[0], said) is None
    assert guides.settle(guides.grouped(said, known, 'CN')[0], said, 'public-guide-b') == ['public-guide-b']
    said['public-guide-c'] = {'line': [row if i % 3 == 0 else (row[0] + 700, row[1] + 700, f'再{i}') for i, row in enumerate(line)], 'tier': 'name', 'until': NOW}
    known['public-guide-c'] = {'id': 'public-guide-c', 'countries': ['CN'], 'second': True}
    assert guides.settle(guides.grouped(said, known, 'CN')[0], said) == ['public-guide-a']
    assert guides.relation(line, [(a, b, '黄金剧场:' + t) for a, b, t in line]) == 'same'


def test_a_guide_with_shifted_hours_is_refused(five, monkeypatch):
    a, b = use(monkeypatch, 'good', 'late', late={'second': True})
    late = moved(guide(*STATIONS, ('only', '独家台'), hours=40), -8)
    assert guides.run(five, now=NOW, fetcher=serve({b: late, a: guide(*STATIONS[:4], hours=20)}))['wrongHours'] == 1
    assert published(five).keys() == {f'guide-{i}' for i in range(4)}  # the fifth is only in the refused guide


def test_guides_known_for_wrong_hours_need_confirmation(five, monkeypatch):
    a, b = use(monkeypatch, 'good', 'other', other={'second': True, 'labels': {'+0000': '+0800'}, 'family': 'fixture'})
    wrong_label = moved(guide(*STATIONS), 8)  # Beijing wall time labelled as UTC
    alone = guides.run(five, now=NOW, fetcher=serve({b: wrong_label}))
    assert alone['unconfirmed'] == 5 and published(five) == {}
    with ingest.database(five / 'epg') as conn:
        conn.execute('UPDATE source_health SET next_retry=0')
    confirmed = guides.run(five, now=NOW + 1, fetcher=serve({a: guide(*STATIONS[:4]), b: wrong_label}))
    assert confirmed['newChannels'] == 5 and published(five)['guide-4'] == published(five)['guide-0']


def test_a_newscast_at_its_hour_proves_the_clock(five, monkeypatch):
    hour = datetime.fromtimestamp(NOW + 3 * 3600, timezone.utc).strftime('%H:%M')
    b, = use(monkeypatch, 'other', other={'second': True, 'anchor': ['x0', '^Show 3$', 'UTC', hour]})
    assert guides.run(five, now=NOW, fetcher=serve({b: guide(*STATIONS)}))['newChannels'] == 5
    assert not guides.on_the_hour(['x0', '^Show 3$', 'UTC', '00:01'], {'x0': [(NOW + 3 * 3600, NOW + 4 * 3600, 'Show 3')]})


def test_a_streaming_service_needs_its_own_route_or_a_second_service(five, monkeypatch):
    a, b = use(monkeypatch, 'plex', 'roku', plex={'platform': 'Plex'}, roku={'platform': 'Roku'})
    assert guides.run(five, now=NOW, fetcher=serve({a: guide(*STATIONS)}))['otherPlatform'] == 5
    with ingest.database(five / 'epg') as conn:
        conn.execute('UPDATE source_health SET next_retry=0')
    assert guides.run(five, now=NOW + 1, fetcher=serve({a: guide(*STATIONS), b: guide(*STATIONS[:2])}))['newChannels'] == 2


def test_one_run_reads_a_bounded_number_of_guides(five, monkeypatch):
    monkeypatch.setattr(guides, 'MAX_GUIDES', 2)
    use(monkeypatch, 'aa', 'bb', 'cc')
    result = guides.run(five, now=NOW, fetcher=serve({}))
    assert (result['guidesRead'], result['waitingGuides']) == (2, 1)
    ticks = iter(range(0, 10 ** 6, guides.RUN_SECONDS + 1))
    assert guides.run(five, now=NOW + 1, fetcher=serve({}), clock=lambda: next(ticks))['guidesRead'] == 0


LISTS = {
    index.CHANNELS: json.dumps([{'id': 'Alpha.de', 'name': 'Alpha', 'alt_names': ['Álpha Eins']}, {'id': 'Old.de', 'name': 'Old',
        'replaced_by': 'Alpha.de@HD'}, {'id': 'Mix.ro', 'name': 'Mix'}, {'id': 'Mix4K.ro', 'name': 'Mix 4K'}]),
    index.GUIDES: json.dumps([{'channel': 'Alpha.de', 'feed': 'HD', 'site': 'i.mjh.nz', 'site_id': 'Plex/de#77', 'site_name': 'Alpha Plex'},
        {'channel': 'Alpha.de', 'feed': None, 'site': 'epg.iptvx.one', 'site_id': 'alfa', 'site_name': 'Альфа'},
        {'channel': None, 'feed': None, 'site': 'i.mjh.nz', 'site_id': '../x#1', 'site_name': 'x'}]),
    index.OPENEPG: ' '.join(f'https://www.open-epg.com/files/{n}.xml.gz' for n in ('germany', 'belgium', 'atlantis', 'australia')),
    index.EPGSHARE: ' '.join(f'<a>epg_ripper_{n}.xml.gz</a>' for n in ('DE1', 'UK1', 'VN1', 'ALL_SOURCES1', 'US_LOCALS1'))}


def lists(changes={}):
    def fetch(source, target):
        value = {**LISTS, **changes}[source['url']]
        if isinstance(value, Exception):
            raise value
        target.write(value.encode())
        return 'digest'
    return fetch


def test_new_guides_and_names_are_found_and_lost_lists_keep_the_old(tmp_path):
    first = index.run(tmp_path, now=NOW, fetcher=lists())
    known = index.load(tmp_path / 'epg')
    assert (first['state'], first['newNames']) == ('updated', 0) and known['names']['Alpha.de'] == ['alpha', 'alphaeins', 'alphaplex', 'альфа']
    assert known['names']['Mix.ro'] == ['mix'] and known['names']['Mix4K.ro'] == []
    assert known['renamed'] == {'Old.de': 'Alpha.de'} and known['direct'] == {'Plex/de': {'77': ['Alpha.de', 'HD']}, 'iptvx': {'alfa': ['Alpha.de', '']}}
    found = guides.all_guides(known)
    assert {s[13:] for s in found if s.startswith(('public-guide-openepg', 'public-guide-epgshare', 'public-guide-mjh'))} == {
        'openepg-germany', 'openepg-belgium', 'epgshare-de1', 'epgshare-uk1', 'mjh-plex-de'}
    assert found['public-guide-epgshare-uk1']['countries'] == ['GB'] and found['public-guide-mjh-plex-de']['platform'] == 'Plex'
    second = index.run(tmp_path, now=NOW + 86400, fetcher=lists({index.CHANNELS: ingest.EpgError('http_503'), index.OPENEPG: '<html>',
        index.EPGSHARE: LISTS[index.EPGSHARE] + 'epg_ripper_AT1.xml.gz'}))
    assert (second['state'], second['errors'], second['newGuideIds']) == ('partial', ['iptv-org', 'openepg'], ['public-guide-epgshare-at1'])
    assert index.load(tmp_path / 'epg')['names'] == known['names'] and second['guides'] == first['guides'] + 1


def test_source_list_is_well_formed():
    listed = [*guides.SOURCES, *index.open_epg(' '.join(f'open-epg.com/files/{c}.xml.gz' for c in index.COUNTRIES)),
              *index.epgshare('epg_ripper_US2.xml.gz epg_ripper_US_SPORTS1.xml.gz')]
    assert len({s['id'] for s in listed}) == len({s['url'] for s in listed}) == len(listed)
    assert set(index.ANCHORS) <= set(index.COUNTRIES) and len(index.open_epg('open-epg.com/files/spain.xml.gz')) == 1
    for source in listed:
        assert source['url'].startswith('https://') and re.fullmatch(r'[a-z0-9-]{1,79}', source['id'])
        # What is known of a guide lasts until it is read again, with half a schedule to spare.
        assert source['refreshSeconds'] + guides.AHEAD + guides.EXTEND <= guides.KNOWN
        assert ('open-epg' not in source['url']) or source['refreshSeconds'] >= 86400


def test_a_schedule_is_judged_by_when_its_last_programme_begins(five, monkeypatch):
    """One guide ends with a programme of a whole day; another that says the same goes on for longer."""
    a, b = use(monkeypatch, 'a', 'b')
    short = guide(*STATIONS, hours=6).replace(f'stop="{stamp(NOW + 3600 * 6)}"'.encode(), f'stop="{stamp(NOW + 3600 * 29)}"'.encode())
    guides.run(five, now=NOW, fetcher=serve({a: short}))
    assert {max(begins for begins, _ in rows) for rows in published(five).values()} == {NOW + 3600 * 5}
    with ingest.database(five / 'epg') as conn:
        conn.execute('UPDATE source_health SET next_retry=0')
    guides.run(five, now=NOW + 1, fetcher=serve({a: short, b: guide(*STATIONS, hours=30)}))
    rows = published(five)
    assert len(rows) == 5 and all(max(begins for begins, _ in r) >= NOW + guides.EXTEND for r in rows.values())


def test_an_id_does_not_count_against_the_name_beside_it():
    cards = [dict(ZDF), {**ZDF, 'id': 'guide-k', 'name': 'KiKA', 'epgId': 'KiKA.de@SD'}]
    names = {'ZDF.de': ['zdf'], 'KiKA.de': ['kika']}
    stale = {'7': ['KiKA.de', 'SD'], '8': ['KiKA.de', 'SD']}
    assert matched(cards, guide(('7', 'ZDF')), ('DE',), names, stale) == {'guide-z': ('name', '7')}
    assert matched(cards, guide(('8', 'Kinderkanal')), ('DE',), names, stale) == {'guide-k': ('direct', '8')}


def test_a_plain_id_is_another_name_unless_it_is_common():
    def card(identity, name, plain):
        return {**CN, 'id': identity, 'name': name, 'epgId': plain}
    cards = [card('a', '凤凰卫视频道', '凤凰中文台'), card('b', '某县一套', '新闻综合'), card('c', '甲台电影', '电影天地'),
             card('d', '乙台电影', '电影天地'), card('e', '江苏体育', '湖南卫视'), dict(CN)]
    body = guide(('1', '凤凰中文台'), ('2', '新闻综合'), ('3', '电影天地'), ('4', '湖南卫视'))
    assert matched(cards, body) == {'a': ('alias', '1'), 'guide-a': ('name', '4')}


def test_a_confirmed_clock_is_remembered_for_a_while(five, monkeypatch):
    a, b = use(monkeypatch, 'good', 'other', other={'second': True})
    assert guides.run(five, now=NOW, fetcher=serve({a: guide(*STATIONS[:4]), b: guide(*STATIONS)}))['coveredChannels'] == 5
    with ingest.database(five / 'epg') as conn:
        conn.execute('DELETE FROM epg_guide_candidates WHERE source_id=?', (a,))
    assert 'unconfirmed' not in guides.run(five, now=NOW + 60, fetcher=serve({}))
    with ingest.database(five / 'epg') as conn:
        conn.execute("UPDATE epg_checkpoints SET value=? WHERE name LIKE 'guide_hour_proof:%'", (str(NOW - 4 * 86400),))
    assert guides.run(five, now=NOW + 120, fetcher=serve({}))['unconfirmed'] == 5


def test_a_guide_that_is_gone_is_not_overdue_and_one_that_is_back_is_read(five, monkeypatch):
    a, b = use(monkeypatch, 'a', 'b')
    both = guides.SOURCES
    guides.run(five, now=NOW, fetcher=serve({a: guide(*STATIONS), b: guide(*STATIONS)}))
    monkeypatch.setattr(guides, 'SOURCES', both[:1])
    guides.run(five, now=NOW + 60, fetcher=serve({}))
    with ingest.database(five / 'epg') as conn:
        state, retry = conn.execute('SELECT state,next_retry FROM source_health WHERE id=?', (b,)).fetchone()
    assert state == 'retired' and retry > NOW + 86400
    monkeypatch.setattr(guides, 'SOURCES', both)
    assert [r['sourceId'] for r in guides.run(five, now=NOW + 120, fetcher=serve({b: guide(*STATIONS)}))['reads']] == [b]


def test_moviesphere_dayparts_and_us_feed():
    titles = ['MovieSphere - Late Night', 'MovieSphere - Overnight Re-run', 'MovieSphere - Early Morning']
    line = [(NOW + i * 10800, NOW + (i + 1) * 10800, title) for i, title in enumerate(titles)]
    assert guides.schedule(line, NOW) is None
    movies = ['Late Night', 'John Wick: Chapter 3 - Parabellum', 'MovieSphere - Early Morning']
    real = [(a, b, title) for (a, b, _), title in zip(line, movies)]
    assert guides.schedule(real, NOW) == real

    cards = [dict(CN, name='MovieSphere', id=f, epgId='MovieSphere.us@' + f, countryCode='US')
             for f in ('US', 'AU')]
    catalog = guides.Cards(cards, {'MovieSphere.us': {'moviesphere'}})
    for feed, expected in [('', cards[0]), ('AU', cards[1]), ('US', cards[0])]:
        assert catalog.by_id({}, 'x', {'x': ('MovieSphere.us', feed)}) == ('direct', [expected])


def test_cached_dayparts_cannot_return_after_refresh(world):
    import zlib
    root, _, _ = world
    guides.run(root, now=NOW, fetcher=serve({A['id']: guide(('x', '湖南卫视'))}))
    assert published(root)
    with ingest.database(root / 'epg') as conn:
        slots = ['Late Night', 'Overnight Re-run', 'Early Morning']
        line = [(NOW + i * 10800, NOW + (i + 1) * 10800, 'Station - ' + slot)
                for i, slot in enumerate(slots)]
        conn.execute('UPDATE epg_guide_candidates SET line=?', (zlib.compress(json.dumps(line).encode()),))
        assert not list(guides.candidates(conn, {A['id']: A}, NOW)())
        conn.executemany('UPDATE epg_programmes SET title=? WHERE starts=?',
                         [('Station - ' + slot, NOW + i * 3600) for i, slot in enumerate(slots)])
    # The old cache also contains real shows. Preserve them without filling the gap.
    assert published(root)['guide-a'] == [(NOW + i * 3600, f'Show {i}') for i in [-1, *range(3, 10)]]
