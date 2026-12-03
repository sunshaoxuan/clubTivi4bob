"""Build and verify an offline EPG observation candidate from one Git commit."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile


ROOT = Path(__file__).resolve().parents[2]
MODULES = (
    'website/epg_auto_search_worker.py',
    'website/epg_identity_search.py',
    'website/epg_rotation_observation.py',
)


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def package(commit, output):
    # A fresh directory prevents stale manifests from being mistaken for a verified bundle.
    output.mkdir()
    archive = output / 'backend.tar.gz'
    archive.write_bytes(git('archive', '--format=tar.gz', commit, '--', *MODULES))
    hashes = {name: sha256(git('show', f'{commit}:{name}')) for name in MODULES}

    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        checkout = root / 'checkout'
        checkout.mkdir()
        dependency_archive = root / 'checkout.tar'
        dependency_archive.write_bytes(git('archive', commit, '--', 'website'))
        with tarfile.open(dependency_archive) as bundle:
            bundle.extractall(checkout, filter='data')
        extracted = root / 'candidate'
        with tarfile.open(archive) as bundle:
            files = [member for member in bundle.getmembers() if not member.isdir()]
            if sorted(member.name for member in files) != sorted(MODULES):
                raise ValueError('unexpected candidate archive members')
            for member in files:
                if not member.isfile() or sha256(bundle.extractfile(member).read()) != hashes[member.name]:
                    raise ValueError(f'candidate digest mismatch: {member.name}')
            bundle.extractall(extracted, filter='data')
        candidate_site = extracted / 'website'
        checkout_site = checkout / 'website'
        for name in MODULES:
            (checkout / name).unlink()
        subprocess.run([
            sys.executable, '-IB', '-c',
            'from pathlib import Path\n'
            'import importlib, sys\n'
            'candidate, dependencies, *names = sys.argv[1:]\n'
            'sys.path[:0] = [candidate, dependencies]\n'
            'for name in names:\n'
            '    module = importlib.import_module(name)\n'
            '    if Path(module.__file__).resolve() != Path(candidate, name + ".py"):\n'
            '        raise RuntimeError("loaded module outside candidate: " + name)\n'
            '    print("import OK:", name)\n',
            str(candidate_site), str(checkout_site), *(Path(name).stem for name in MODULES),
        ], cwd=root, check=True)

    source = output / 'source-commit'
    source.write_text(commit + '\n')
    manifest = output / 'manifest.json'
    manifest.write_text(json.dumps({
        'sourceCommit': commit,
        'archiveSha256': sha256(archive.read_bytes()),
        'files': hashes,
    }, indent=2) + '\n')
    (output / 'SHA256SUMS').write_text(''.join(
        f'{sha256(path.read_bytes())}  {path.name}\n' for path in (archive, source, manifest)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('commit', help='full candidate commit SHA')
    parser.add_argument('output', type=Path, help='new directory for the verified archive')
    args = parser.parse_args()
    if re.fullmatch(r'[0-9a-f]{40}', args.commit) is None:
        parser.error('commit must be a full 40-character SHA')
    if git('rev-parse', f'{args.commit}^{{commit}}').decode().strip() != args.commit:
        parser.error('SHA must identify the candidate commit itself')
    package(args.commit, args.output)
