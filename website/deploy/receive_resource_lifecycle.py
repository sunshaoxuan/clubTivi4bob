"""Verify an Actions release against the live baseline before invoking PM's activator."""
import argparse
from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile

from activate_approved_backend import DIGEST, EPG_FOLLOWUP_FILES, EPG_OBSERVATION_FILES, MAX_FILES, read_candidate, target_for

ENVELOPE = {'backend.tar.gz', 'source-commit', 'PRODUCTION-BASELINE.json', 'SHA256SUMS'}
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


def receive(source, commit, roots, lock_path, activator, *, scratch=None):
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
        baseline = json.loads((stage / 'PRODUCTION-BASELINE.json').read_text(encoding='ascii'))
        if not isinstance(baseline, dict) or not 0 < len(baseline) <= MAX_FILES:
            raise ValueError('invalid_production_baseline')
        for name, expected in baseline.items():
            if name in EPG_FOLLOWUP_FILES and expected is None:
                raise ValueError('epg_followup_requires_existing_file: ' + name)
            if name in EPG_OBSERVATION_FILES and expected is None:
                raise ValueError('epg_observation_requires_existing_file: ' + name)
            if expected is not None and (not isinstance(expected, str) or not DIGEST.fullmatch(expected)):
                raise ValueError('invalid_production_baseline_hash')
            path = target_for(name, roots)
            actual = sha256(path) if path.is_file() else None
            if actual != expected or (expected is None and path.exists()):
                raise ValueError('production_baseline_mismatch: ' + name)
        read_candidate(stage / 'backend.tar.gz', baseline)
        subprocess.run([os.fspath(activator), commit, os.fspath(stage / 'backend.tar.gz')], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('commit')
    parser.add_argument('--site', required=True, type=Path)
    parser.add_argument('--subtitles', required=True, type=Path)
    parser.add_argument('--lock', required=True, type=Path)
    parser.add_argument('--activator', required=True, type=Path)
    args = parser.parse_args()
    roots = {'website': args.site, 'tools/live_subtitles': args.subtitles}
    try:
        receive(sys.stdin.buffer, args.commit, roots, args.lock, args.activator.resolve(strict=True))
    except (OSError, ValueError, tarfile.TarError, subprocess.CalledProcessError) as error:
        print(f'BobTV release rejected: {error if isinstance(error, ValueError) else type(error).__name__}',
              file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
