import gzip
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
import service


def activate(root, value, corrupt=False):
    folder = root / 'channel-catalog'
    (folder / 'snapshots').mkdir(parents=True, exist_ok=True)
    raw = gzip.compress(json.dumps(value).encode())
    digest = hashlib.sha256(raw).hexdigest()
    (folder / 'snapshots' / (digest + '.json.gz')).write_bytes(b'corrupt' if corrupt else raw)
    (folder / 'manifest.json').write_text(json.dumps({'sha256': digest}))


def test_concurrent_local_snapshots_decode_once_and_follow_activation(tmp_path, monkeypatch):
    monkeypatch.setenv('BOBTV_SUBTITLE_SNAPSHOT_ROOT', str(tmp_path))
    service._SNAPSHOT_CACHE.clear()
    activate(tmp_path, {'channels': [{'id': str(i)} for i in range(9090)]})
    original = gzip.GzipFile
    with patch.object(gzip, 'GzipFile', wraps=original) as decompressor:
        with ThreadPoolExecutor(max_workers=32) as pool:
            values = list(pool.map(lambda _: service.snapshot('channel-catalog'), range(96)))
        assert decompressor.call_count == 1
        assert all(value is values[0] for value in values)
        activate(tmp_path, {'channels': [{'id': 'new'}]})
        current = service.snapshot('channel-catalog')
        assert current == {'channels': [{'id': 'new'}]}
        assert current is not values[0]
        assert decompressor.call_count == 2
        activate(tmp_path, {'channels': [{'id': 'bad'}]}, corrupt=True)
        with pytest.raises(ValueError, match='local_snapshot_checksum'):
            service.snapshot('channel-catalog')
        assert len(service._SNAPSHOT_CACHE) == 1


def test_local_snapshot_roots_cannot_share_cached_contents(tmp_path, monkeypatch):
    service._SNAPSHOT_CACHE.clear()
    first, second = tmp_path / 'first', tmp_path / 'second'
    activate(first, {'channels': [1]})
    activate(second, {'channels': [2]})
    monkeypatch.setenv('BOBTV_SUBTITLE_SNAPSHOT_ROOT', str(first))
    assert service.snapshot('channel-catalog')['channels'] == [1]
    monkeypatch.setenv('BOBTV_SUBTITLE_SNAPSHOT_ROOT', str(second))
    assert service.snapshot('channel-catalog')['channels'] == [2]
