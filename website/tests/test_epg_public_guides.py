"""Authored guides and an isolated database; no network and no real approvals."""
from datetime import datetime, timezone
import gzip
import hashlib
import io
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
import catalog_inventory
import epg_coverage
import epg_discovery as discovery
import epg_ingest as ingest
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


def found(channels, body, countries=('CN', 'HK', 'MO', 'TW')):
    return guides.matches(channels, {'countries': countries}, io.BytesIO(body), NOW)


def test_exact_names_are_published_with_compact_provenance(world):
    root, _, _ = world
    result = guides.run(root, now=NOW, fetcher=serve({A['id']: gzip.compress(guide(('x1', '湖南卫视高清'), ('x2', '湖南卫视国际')))}))
    assert (result['matched'], result['newChannels'], result['coveredChannels'], result['error']) == (1, 1, 1, None)
    assert [t for _, t in published(root)['guide-a']] == [f'Show {h}' for h in range(-1, 10)]
    with ingest.database(root / 'epg') as conn:
        payload = store.build_payload(conn, NOW)
        assert set(payload['programmes'][0]['provenance']) == {'sourceUrl', 'approval'}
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
    ({'name': 'Euronews', 'epgId': None, 'countryCode': 'FR'}, False),
    ({'name': 'True Crime', 'epgId': 'TrueCrime.uk@SD', 'countryCode': 'GB'}, True),
    ({'name': 'Матч!', 'epgId': None, 'countryCode': 'RU'}, True),
    ({'name': 'Матч!', 'epgId': 'Match.by', 'countryCode': 'RU'}, False),
    ({'name': 'CCTV-1', 'epgId': None, 'countryCode': 'CN'}, True),
    ({'name': 'Discovery', 'epgId': None, 'countryCode': 'TW'}, False)])
def test_the_catalogue_identifier_must_agree(channel, expected):
    assert bool(guides.identifier_agrees(channel)) is expected


def test_ambiguous_names_and_useless_schedules_are_left_out():
    card = dict(CN)
    assert found([card], guide(('x', '湖南卫视')))[0].keys() == {'guide-a'}
    assert not found([card, {**card, 'id': 'twin'}], guide(('x', '湖南卫视')))[0]
    assert found([{**card, 'epgId': '湖南卫视'}, {**card, 'id': 'twin'}], guide(('x', '湖南卫视')))[0].keys() == {'guide-a'}
    assert not found([card], guide(('x', '湖南卫视+1')))[0]
    assert not found([card], guide(('x', '湖南卫视')), countries=('DE',))[0]
    # The same name twice in the guide: fine when both say the same.
    twice = guide(('x', '湖南卫视'), ('y', '湖南卫视'))
    assert found([card], twice)[0]['guide-a'][1] == 'x'
    assert found([card], twice.replace(b'channel="y" start="' + stamp(NOW + 7200).encode() + b'" stop="', b'channel="y" start="'
        + stamp(NOW + 7260).encode() + b'" stop="'))[1] == {'ambiguous_in_guide': 1}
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


def test_failures_and_dropped_stations_keep_the_last_schedule(world):
    root, _, _ = world
    guides.run(root, now=NOW, fetcher=serve({A['id']: guide(('x', '湖南卫视'))}))
    before = published(root)
    later = NOW + A['refreshSeconds']
    guides.run(root, now=NOW + 1, fetcher=serve({B['id']: guide(('other', '别的台'))}))
    down = guides.run(root, now=later, fetcher=serve({A['id']: ingest.EpgError('http_503')}))
    assert (down['error'], down['failedGuides'], down['coveredChannels']) == ('http_503', 1, 1)
    assert published(root) == before
    again = later + 900
    assert guides.run(root, now=later + 899, fetcher=serve({}))['state'] == 'processed'  # B is due, A still waits
    dropped = guides.run(root, now=again, fetcher=serve({A['id']: guide(('other', '别的台'))}))
    assert dropped['matched'] == 0 and published(root) == before


def test_another_guide_takes_over_only_when_the_first_runs_out(world):
    root, _, _ = world
    guides.run(root, now=NOW, fetcher=serve({A['id']: guide(('x', '湖南卫视'), hours=10)}))
    second = guides.run(root, now=NOW + 1, fetcher=serve({B['id']: guide(('b9', '湖南卫视'), hours=20, label='Second')}))
    assert second['coveredElsewhere'] == 1 and published(root)['guide-a'][0][1] == 'Show -1'
    late = NOW + 6 * 3600
    with ingest.database(root / 'epg') as conn:
        conn.execute('UPDATE source_health SET next_retry=? WHERE id=?', (late + 99999, A['id']))
    result = guides.run(root, now=late, fetcher=serve({B['id']: guide(('b9', '湖南卫视'), hours=20, label='Second')}))
    assert result['updatedChannels'] == 1 and published(root, late)['guide-a'][-1][1] == 'Second 19'


def test_renamed_card_is_matched_again_soon(world):
    root, channels, sync = world
    serve_all = serve({A['id']: guide(('x', '湖南卫视'), ('y', '湖南都市')), B['id']: guide(('other', '别的台'))})
    for step in range(2):
        guides.run(root, now=NOW + step, fetcher=serve_all)
    channels[0] = {**CN, 'name': '湖南都市'}
    sync()
    assert published(root) == {} and guides.run(root, now=NOW + 60, fetcher=serve({}))['state'] == 'idle'
    result = guides.run(root, now=NOW + 1900, fetcher=serve_all)
    assert (result['sourceId'], result['updatedChannels']) == (A['id'], 1) and 'guide-a' in published(root)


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


def test_a_busy_writer_costs_the_guide_nothing(world):
    import fcntl
    root, _, _ = world
    with (root / 'epg/worker.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert guides.run(root, now=NOW, lock_wait=0, fetcher=serve({A['id']: guide(('x', '湖南卫视'))}))['state'] == 'waiting_for_lock'
    assert guides.run(root, now=NOW + 1, fetcher=serve({A['id']: guide(('x', '湖南卫视'))}))['newChannels'] == 1


def test_a_guide_with_shifted_hours_is_refused(world):
    root, channels, sync = world
    stations = [(f'x{i}', f'卫视{"甲乙丙丁"[i]}') for i in range(4)]
    channels[:] = [{**CN, 'id': f'guide-{i}', 'name': name} for i, (_, name) in enumerate(stations)]
    discovery._INDEX.clear()
    sync()
    guides.run(root, now=NOW, fetcher=serve({A['id']: guide(*stations, hours=20)}))
    before = published(root)
    assert len(before) == 4
    # Late enough that the second guide could take over, but its clock is eight hours off.
    late, wrong = NOW + 16 * 3600, guide(*stations, hours=40).decode()
    moved = ''.join(part if i % 2 == 0 else stamp(datetime.strptime(part, '%Y%m%d%H%M%S +0000').replace(
        tzinfo=timezone.utc).timestamp() + 8 * 3600) for i, part in enumerate(__import__('re').split(r'(\d{14} \+0000)', wrong)))
    with ingest.database(root / 'epg') as conn:
        conn.execute('UPDATE source_health SET next_retry=1e12 WHERE id=?', (A['id'],))
    refused = guides.run(root, now=late, fetcher=serve({B['id']: moved.encode()}))
    assert (refused['error'], refused['failedGuides']) == ('clock_differs_from_other_guides', 1) and published(root) == before
    accepted = guides.run(root, now=late + 900, fetcher=serve({B['id']: wrong.encode()}))
    assert accepted['error'] is None and accepted['updatedChannels'] == 4


def test_known_wrong_labels_are_corrected_only_when_confirmed(world, monkeypatch):
    root, channels, sync = world
    stations = [(f'x{i}', f'卫视{"甲乙丙丁"[i]}') for i in range(4)]
    channels[:] = [{**CN, 'id': f'guide-{i}', 'name': name} for i, (_, name) in enumerate(stations)] + [
        {**CN, 'id': 'guide-ru', 'name': 'Матч!', 'countryCode': 'RU'}]
    discovery._INDEX.clear()
    sync()
    clock = {'clock': {'labels': {'+0000': '+0800'}, 'family': 'fixture'}}
    cn = {**B, 'id': 'public-guide-fixture-cn', **clock}
    ru = {**B, 'id': 'public-guide-fixture-ru', 'countries': ['RU'], **clock}
    monkeypatch.setattr(guides, 'SOURCES', (ru, A, cn))
    # Beijing wall time labelled as UTC.
    import re
    def beijing(body):
        return re.sub(r'\d{14} \+0000', lambda m: stamp(datetime.strptime(m[0], '%Y%m%d%H%M%S +0000').replace(
            tzinfo=timezone.utc).timestamp() + 8 * 3600), body.decode()).encode()
    bodies = {A['id']: guide(*stations), cn['id']: beijing(guide(*stations)), ru['id']: beijing(guide(('m', 'Матч!')))}
    assert guides.run(root, now=NOW, fetcher=serve(bodies))['error'] == 'clock_not_confirmed'
    assert guides.run(root, now=NOW + 1, fetcher=serve(bodies))['newChannels'] == 4
    assert guides.run(root, now=NOW + 2, fetcher=serve(bodies))['error'] is None
    assert guides.run(root, now=NOW + 900, fetcher=serve(bodies))['newChannels'] == 1
    assert published(root)['guide-ru'] == published(root)['guide-0']


def test_source_list_is_well_formed():
    assert len({s['id'] for s in guides.SOURCES}) == len({s['url'] for s in guides.SOURCES}) == len(guides.SOURCES)
    for source in guides.SOURCES:
        assert source['url'].startswith('https://') and not {'US', 'AU'} & set(source['countries'])
        assert source['refreshSeconds'] + guides.RUNNING_OUT < guides.AHEAD
