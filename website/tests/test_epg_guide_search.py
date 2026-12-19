"""Authored repositories and guides; no network."""
import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import epg_discovery as discovery
import epg_guide_search as search
import epg_ingest as ingest
import epg_public_guides as guides
from test_epg_public_guides import NOW, B, guide, moved, serve

STATIONS = [(f's{n}', f'Sender {n:02d}') for n in range(14)]
PATH = 'https://raw.githubusercontent.com/someone/tv/main/epg.xml.gz'


@pytest.fixture
def world(tmp_path, monkeypatch):
    cards = [{'id': f'guide-{n}', 'name': name, 'epgId': None, 'countryCode': 'DE', 'regionCode': None, 'routes': []}
             for n, (_, name) in enumerate(STATIONS)]
    monkeypatch.setattr(discovery, 'load_catalog', lambda _: ({'version': 'fixture'}, cards))
    monkeypatch.setattr(guides, 'SOURCES', (B | {'countries': ['DE']},))
    discovery._INDEX.clear()
    with ingest.database(tmp_path / 'epg') as conn:
        discovery.sync_catalog(conn, {'version': 'fixture'}, cards, NOW)
    names = {f'Sender{n}.de': [guides.loose_key(name)] for n, (_, name) in enumerate(STATIONS)}
    (tmp_path / 'epg/guide-index.json').write_text(json.dumps({'names': names}))
    guides.run(tmp_path, now=NOW, fetcher=serve({B['id']: guide(*STATIONS[:9])}))
    return tmp_path


def look(root, body, now=NOW, name='someone/tv', tree=None):
    asked = []

    def ask(url):
        asked.append(url)
        if 'search/repositories' in url:
            return {'items': [{'full_name': name, 'default_branch': 'main', 'stargazers_count': 2}]}
        return tree or {'tree': [{'type': 'blob', 'path': 'epg.xml.gz', 'size': 50_000}, {'type': 'blob', 'path': 'epg.xml', 'size': 900_000}]}

    def fetch(source, target):
        assert source['url'] == PATH
        target.write(body)
        return hashlib.sha256(body).hexdigest()
    return search.run(root, now=now, ask=ask, fetcher=fetch), asked


def test_a_guide_that_agrees_and_adds_channels_is_used_from_then_on(world):
    result, asked = look(world, guide(*STATIONS, hours=14).replace(b'Show 3<', b'Film<'))
    assert (result['state'], result['added'], result['filesRead']) == ('searched', 1, 1)
    added, = search.found(world / 'epg')
    assert added['countries'] == ['DE'] and added['second'] and added['url'] == PATH and 'family' not in added
    run = guides.run(world, now=NOW + 60, fetcher=serve({added['id']: guide(*STATIONS, hours=14)}))
    assert (run['newChannels'], run['coveredChannels']) == (5, 14)
    again, asked = look(world, b'', now=NOW + 3600)
    assert again['repositories'] == 0 and len(asked) == 1


@pytest.mark.parametrize('body,reason', [
    (guide(*STATIONS[:9]), 'nothing_new'),
    (moved(guide(*STATIONS, hours=20), -3), 'clock_unconfirmed'),
    (guide(*[(i, 'DE | ' + n) for i, n in STATIONS]), 'reseller'),
    (guide(*[(i, n + ' (Pluto TV)') for i, n in STATIONS]), 'streaming_service'),
    (guide(*STATIONS[:3]), 'no_channels'), (b'<tv><channel', 'invalid_xml')])
def test_other_guides_are_left_out(world, body, reason):
    result, _ = look(world, body)
    assert (result['added'], result['reasons']) == (0, {reason: 1}) and search.found(world / 'epg') == []


def test_a_copy_shares_the_voice_of_its_original(world):
    look(world, guide(*STATIONS))
    assert search.found(world / 'epg')[0]['family'] == B['id']


def test_a_guide_that_fails_later_is_dropped(world):
    look(world, guide(*STATIONS, hours=14))
    result, _ = look(world, guide(*STATIONS[:3]), now=NOW + search.AGAIN)
    assert result['dropped'] == 1 and search.found(world / 'epg') == []


def test_a_failed_search_moves_on_to_the_next_query(world):
    def broken(url):
        raise ingest.EpgError('http_403')
    assert search.run(world, now=NOW, ask=broken)['error'] == 'http_403'
    _, asked = look(world, b'<tv/>')
    assert search.quote_plus(search.QUERIES[1]) in asked[0]


def test_paths_and_known_repositories(world):
    tree = {'tree': [{'type': 'blob', 'path': p, 'size': s} for p, s in (('pom.xml', 20_000), ('a/epg.xml', 10 ** 6), ('a/epg.xml.gz', 10 ** 5),
        ('pluto/epg.xml', 10 ** 6), ('tiny-epg.xml', 10), ('x y.xml', 10 ** 5), ('huge.xml', 10 ** 9), ('dir.xml', 10 ** 5))]}
    assert search.files(tree) == ['a/epg.xml.gz', 'dir.xml', 'pom.xml']
    result, _ = look(world, b'', name='matthuisman/i.mjh.nz')
    assert result['repositories'] == 0
