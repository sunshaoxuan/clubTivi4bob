"""Verify an Actions release against the live baseline before invoking PM's activator."""
import argparse
from contextlib import closing
import fcntl
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

ENVELOPE = {'backend.tar.gz', 'source-commit', 'PRODUCTION-BASELINE.sha256', 'SHA256SUMS'}
BASELINE_PATHS = ('website/epg_store.py', 'tools/live_subtitles/programme_guide.py')
MAX_ENVELOPE_BYTES = 128 * 1024 * 1024


def sha256(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def checksums(path, expected):
    entries = {}
    for line in path.read_text(encoding='ascii').splitlines():
        digest, name = line.split('  ', 1)
        if name not in expected or name in entries or not re.fullmatch(r'[a-f0-9]{64}', digest):
            raise ValueError('invalid_release_checksums')
        entries[name] = digest
    if set(entries) != set(expected):
        raise ValueError('incomplete_release_checksums')
    return entries


def unpack_envelope(source, directory):
    seen = set()
    with tarfile.open(fileobj=source, mode='r|') as archive:
        for member in archive:
            if (member.name not in ENVELOPE or member.name in seen or not member.isfile() or
                    not 0 < member.size <= (MAX_ENVELOPE_BYTES if member.name == 'backend.tar.gz' else 4096)):
                raise ValueError('invalid_release_envelope')
            seen.add(member.name)
            with closing(archive.extractfile(member)) as stream, (directory / member.name).open('xb') as output:
                while chunk := stream.read(1024 * 1024):
                    output.write(chunk)
    if seen != ENVELOPE:
        raise ValueError('incomplete_release_envelope')


def receive(source, commit, live_files, lock_path, activator, *, scratch=None):
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise ValueError('invalid_release_commit')
    with lock_path.open('a') as lease, tempfile.TemporaryDirectory(prefix='bobtv-release-', dir=scratch) as work:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        stage = Path(work)
        unpack_envelope(source, stage)
        for name, digest in checksums(stage / 'SHA256SUMS', ENVELOPE - {'SHA256SUMS'}).items():
            if sha256(stage / name) != digest:
                raise ValueError('release_checksum_mismatch')
        if (stage / 'source-commit').read_text(encoding='ascii').strip() != commit:
            raise ValueError('release_commit_mismatch')
        for name, digest in checksums(stage / 'PRODUCTION-BASELINE.sha256', BASELINE_PATHS).items():
            if live_files is not None and sha256(live_files[name]) != digest:
                raise ValueError('production_baseline_mismatch_' + Path(name).stem)
        subprocess.run([os.fspath(activator), commit, os.fspath(stage / 'backend.tar.gz')], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('commit')
    parser.add_argument('--epg-store', type=Path)
    parser.add_argument('--programme-guide', type=Path)
    parser.add_argument('--lock', required=True, type=Path)
    parser.add_argument('--activator', required=True, type=Path)
    args = parser.parse_args()
    if bool(args.epg_store) != bool(args.programme_guide):
        parser.error('provide both baseline paths or use the activator’s approved file plan')
    live_files = dict(zip(BASELINE_PATHS, (args.epg_store, args.programme_guide))) if args.epg_store else None
    try:
        receive(sys.stdin.buffer, args.commit, live_files,
                args.lock, args.activator.resolve(strict=True))
    except (OSError, ValueError, tarfile.TarError, subprocess.CalledProcessError) as error:
        print(f'BobTV release rejected: {error if isinstance(error, ValueError) else type(error).__name__}',
              file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
