"""Identical packages share one stored copy without changing either name."""
import hashlib

import mirror_releases


def test_alias_replacement_leaves_no_temporary_name(tmp_path):
    source, target = tmp_path / 'a.zip', tmp_path / 'b.zip'
    source.write_bytes(b'package')
    for _ in range(2):
        mirror_releases._compatibility_alias(source, target)
        assert sorted(p.name for p in tmp_path.iterdir()) == ['a.zip', 'b.zip']
        assert source.stat().st_ino == target.stat().st_ino


def test_only_verified_identical_files_are_shared(tmp_path):
    source, target = tmp_path / 'a.zip', tmp_path / 'b.zip'
    source.write_bytes(b'package')
    target.write_bytes(b'package')
    checksum = hashlib.sha256(b'package').hexdigest()
    assert not mirror_releases._share_identical(source, target, '0' * 64)
    assert not mirror_releases._share_identical(tmp_path / 'missing', target, checksum)
    assert mirror_releases._share_identical(source, target, checksum)
    assert source.stat().st_ino == target.stat().st_ino and target.read_bytes() == b'package'
    assert not mirror_releases._share_identical(source, target, checksum)
    target.unlink()
    target.write_bytes(b'changed')
    assert not mirror_releases._share_identical(source, target, checksum)
    assert target.read_bytes() == b'changed'
