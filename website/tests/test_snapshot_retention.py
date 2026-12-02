import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from snapshot_retention import CLIENT_GRACE_SECONDS, SnapshotResponse, collect, mark_activated, publication_lock


def test_snapshot_grace_publisher_reader_and_active_version(tmp_path):
    directory = tmp_path / 'snapshots'
    directory.mkdir()
    active, stale, returning = 'a' * 64, 'b' * 64, 'c' * 64
    for digest in (active, stale, returning):
        (directory / (digest + '.json.gz')).write_bytes(b'test')
    assert collect(tmp_path, lambda: active, now=0)['files'] == 0
    assert collect(tmp_path, lambda: active, now=CLIENT_GRACE_SECONDS - 1)['files'] == 0

    with publication_lock(tmp_path):
        assert collect(tmp_path, lambda: active, now=CLIENT_GRACE_SECONDS)['reason'] == 'publisher_or_reader_active'
        mark_activated(tmp_path, returning)
    reader = SnapshotResponse(directory / (stale + '.json.gz'))
    try:
        assert collect(tmp_path, lambda: active, now=CLIENT_GRACE_SECONDS)['reason'] == 'publisher_or_reader_active'
    finally:
        reader.lease.close()
    assert collect(tmp_path, lambda: active, now=CLIENT_GRACE_SECONDS, byte_limit=3)['reason'] == 'byte_limit'
    assert collect(tmp_path, lambda: active, now=CLIENT_GRACE_SECONDS, limit=1)['files'] == 1
    assert (directory / (active + '.json.gz')).exists()
    assert (directory / (returning + '.json.gz')).exists()


def test_epg_snapshot_endpoint_only_opens_read_handles(tmp_path, monkeypatch):
    import hashlib

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import epg_catalog

    data = b'synthetic compressed fixture'
    digest = hashlib.sha256(data).hexdigest()
    folder = tmp_path / 'snapshots'
    folder.mkdir()
    payload = folder / (digest + '.json.gz')
    payload.write_bytes(data)
    monkeypatch.setattr(epg_catalog, 'DIRECTORY', tmp_path)
    original_open = Path.open

    def readonly(path, mode='r', *args, **kwargs):
        if path.is_relative_to(tmp_path) and any(flag in mode for flag in 'wa+x'):
            raise PermissionError('read-only service filesystem')
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', readonly)
    app = FastAPI()
    app.include_router(epg_catalog.router)
    with TestClient(app) as client:
        response = client.get(f'/api/v1/epg/snapshots/{digest}.json.gz', headers={'Range': 'bytes=0-8'})
        assert response.status_code == 206
        assert response.content == data[:9]
    assert list(tmp_path.iterdir()) == [folder]
