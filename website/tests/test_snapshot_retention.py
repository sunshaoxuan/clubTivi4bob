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
    reader = SnapshotResponse(tmp_path, directory / (stale + '.json.gz'))
    try:
        assert collect(tmp_path, lambda: active, now=CLIENT_GRACE_SECONDS)['reason'] == 'publisher_or_reader_active'
    finally:
        reader.lease.close()
    assert collect(tmp_path, lambda: active, now=CLIENT_GRACE_SECONDS, byte_limit=3)['reason'] == 'byte_limit'
    assert collect(tmp_path, lambda: active, now=CLIENT_GRACE_SECONDS, limit=1)['files'] == 1
    assert (directory / (active + '.json.gz')).exists()
    assert (directory / (returning + '.json.gz')).exists()
