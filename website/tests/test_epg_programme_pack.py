"""Single-channel reading and a guide that outgrows the snapshot of released clients."""
import gzip
import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_epg_store import CHANNEL, NOW, conn, grant, ingest, public_fetch, update_source, xml  # noqa: F401
import epg_catalog
import epg_ingest as epg
import epg_programme_pack as pack
import epg_store as store
from snapshot_retention import CLIENT_GRACE_SECONDS, collect

KEY = pack.channel_key(CHANNEL['id'])


def publish(conn, directory, now=NOW):
    return store.publish(conn, directory, now=now, node_fetcher=public_fetch(directory, []))


@pytest.fixture
def client(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(epg_catalog, 'DIRECTORY', tmp_path / 'public')
    monkeypatch.setattr(epg_catalog, 'DATABASE', Path(conn.execute('PRAGMA database_list').fetchone()[2]))
    app = FastAPI()
    app.include_router(epg_catalog.router)
    return TestClient(app)


def test_channel_list_and_programmes_together_hold_the_whole_snapshot(conn, tmp_path, client):
    assert client.get('/api/v1/epg/programmes', params={'channels': KEY}).status_code == 503
    grant(conn)
    ingest(conn)
    manifest = publish(conn, tmp_path / 'public')
    whole = json.loads(gzip.decompress(client.get(manifest['snapshotUrl']).content))
    listed = client.get('/api/v1/epg/snapshots/' + manifest['channelList']['sha256'] + '.json.gz')
    assert len(listed.content) == manifest['channelList']['compressedBytes']
    listed = json.loads(gzip.decompress(listed.content))
    assert listed == {k: whole[k] for k in ('schemaVersion', 'channels', 'dataAttributions')}
    unknown = 'f' * 32
    response = client.get('/api/v1/epg/programmes', params={'channels': f'{KEY},{unknown}'})
    assert response.status_code == 200 and 'no-store' in response.headers['cache-control']
    assert json.loads(gzip.decompress(response.content)) == {
        'schemaVersion': 1, 'version': manifest['version'], 'programmes': {CHANNEL['id']: whole['programmes']}}


@pytest.mark.parametrize('channels', ['', 'x', KEY.upper(), KEY + ',', "' OR 1=1",
                                      ','.join(f'{i:032x}' for i in range(pack.MAX_CHANNELS + 1))])
def test_invalid_channel_requests_are_refused(client, channels):
    assert client.get('/api/v1/epg/programmes', params={'channels': channels}).status_code == 422


def test_changed_programmes_keep_the_channel_list_and_old_packs_are_removed(conn, tmp_path):
    grant(conn)
    ingest(conn)
    directory = tmp_path / 'public'
    first = publish(conn, directory)
    for step in (1, 2, 3):
        now = NOW + step * 900
        body = xml(f'Fixture version {step}')
        update_source(conn, tmp_path, body, now)
        ingest(conn, body, now)
        latest = publish(conn, directory, now)
        assert latest['sha256'] != first['sha256'] and latest['channelList'] == first['channelList']
        assert pack.pack_path(directory, latest['sha256']).is_file()
    assert len(list((directory / 'programmes').iterdir())) == pack.KEEP


def test_a_guide_beyond_the_old_limits_is_shortened_only_for_released_clients(conn, tmp_path, client, monkeypatch):
    grant(conn)
    rows = ''.join(f'<programme channel="fixture" start="202610{16 + d}{h:02d}0000 +0800" stop="202610{16 + d}{h:02d}5900 +0800">'
                   f'<title>Fixture {d} {h}</title></programme>' for d in range(6) for h in range(8, 20))
    body = f'<tv><channel id="fixture"><display-name>Synthetic Fixture</display-name></channel>{rows}</tv>'.encode()
    update_source(conn, tmp_path, body, NOW + 900)
    ingest(conn, body, NOW + 900)
    everything = store.build_payload(conn, NOW + 900)
    assert len(everything['programmes']) == 72
    monkeypatch.setattr(store, 'SNAPSHOT_DECODED', len(pack.encode(everything)) - 1)
    manifest = publish(conn, tmp_path / 'public', NOW + 900)
    assert 0 < manifest['programmeCount'] < 72 and manifest['channelCount'] == 1
    whole = json.loads(gzip.decompress(client.get(manifest['snapshotUrl']).content))
    assert whole['version'] == manifest['version'] != everything['version']
    assert len(whole['programmes']) == manifest['programmeCount']
    one = json.loads(gzip.decompress(client.get('/api/v1/epg/programmes', params={'channels': KEY}).content))
    assert one['programmes'][CHANNEL['id']] == everything['programmes']
    monkeypatch.setattr(store, 'SNAPSHOT_DECODED', 10)
    with pytest.raises(epg.EpgError, match='publication_decoded_limit'):
        publish(conn, tmp_path / 'public', NOW + 901)


def test_shortening_keeps_the_next_programme_of_every_channel(monkeypatch):
    row = lambda channel, start: {'channelId': channel, 'startUtc': NOW + start, 'stopUtc': NOW + start + 3600}
    rows = [row('near', 3600), row('near', 9 * 86400),
            row('far', -30 * 3600), row('far', -1800), row('far', 10 * 86400), row('far', 11 * 86400)]
    payload = {'schemaVersion': 1, 'programmes': rows, 'version': 'epg-x'}
    for limit, expected in ((6, rows), (4, [rows[0], rows[2], rows[3], rows[4]]), (3, [rows[0], rows[3], rows[4]])):
        monkeypatch.setattr(store, 'SNAPSHOT_PROGRAMMES', limit)
        guide, _ = store.complete_snapshot(payload, NOW)
        assert guide['programmes'] == expected
    monkeypatch.setattr(store, 'SNAPSHOT_PROGRAMMES', 2)
    with pytest.raises(epg.EpgError, match='publication_size_limit'):
        store.complete_snapshot(payload, NOW)


def test_retention_keeps_every_file_of_the_active_publication(tmp_path):
    folder = tmp_path / 'snapshots'
    folder.mkdir()
    guide, listed, old = ('a' * 64, 'b' * 64, 'c' * 64)
    for digest in (guide, listed, old):
        (folder / (digest + '.json.gz')).write_bytes(b'x')
    for now in (0, CLIENT_GRACE_SECONDS):
        report = collect(tmp_path, lambda: (guide, listed), now=now)
    assert report['files'] == 1
    assert sorted(p.name[0] for p in folder.iterdir() if p.name.endswith('.gz')) == ['a', 'b']


def test_a_damaged_receipt_is_refused(conn, tmp_path):
    grant(conn)
    ingest(conn)
    publish(conn, tmp_path / 'public')
    with conn:
        conn.execute("UPDATE epg_publication_manifests SET manifest=json_set(manifest,'$.channelList.sha256','../x')")
    with pytest.raises(epg.EpgError, match='invalid_publication_receipt'):
        store.active_manifest(conn)
