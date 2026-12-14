"""Build the existing release envelope with an optional EPG-only file scope."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

from activate_approved_backend import DIGEST, EPG_OBSERVATION_FILES, SITE, SUBTITLES

BASE = '707632fbad01de86fe1277b8c6ab6035073156e0'
EPG_FILES = EPG_OBSERVATION_FILES | {'website/epg_catalog.py'}


def select_files(changed, observed, content, scope='all'):
    if scope not in ('all', 'epg'):
        raise ValueError('invalid_package_scope')
    approved = {f'website/{n}' for n in SITE} | {f'tools/live_subtitles/{n}' for n in SUBTITLES}
    selected = approved.intersection(changed)
    if selected & EPG_OBSERVATION_FILES:
        for name in EPG_OBSERVATION_FILES:
            if not isinstance(observed.get(name), str) or not DIGEST.fullmatch(observed[name]):
                raise ValueError('missing_verified_epg_baseline')
        selected.update(EPG_OBSERVATION_FILES)
        selected = {n for n in selected if n in EPG_OBSERVATION_FILES or
                    observed[n] != hashlib.sha256(content(n)).hexdigest()}
    if scope == 'epg':
        selected &= EPG_FILES
        if selected != EPG_FILES:
            raise ValueError('incomplete_epg_package')
    if not selected:
        raise ValueError('empty_package')
    return sorted(selected)


def package(commit, output, scope='all'):
    def git(*args):
        return subprocess.check_output(['git', *args])
    if scope not in ('all', 'epg'):
        raise ValueError('invalid_package_scope')
    if git('rev-parse', 'HEAD').decode().strip() != commit:
        raise ValueError('checkout_commit_mismatch')
    observed = json.loads(git('show', f'{commit}:docs/resource-lifecycle-production-source-hashes-20261203.json'))
    changed = git('diff', '--name-only', '--diff-filter=AM', BASE, commit).decode().splitlines()
    content = lambda n: git('show', f'{commit}:{n}')
    selected = select_files(changed, observed, content, scope)
    output = Path(output)
    output.mkdir()  # Never mix a new candidate with stale files.
    git('archive', '--format=tar.gz', f'--output={output / "backend.tar.gz"}', commit, '--', *selected)
    with tarfile.open(output / 'backend.tar.gz') as bundle:
        files = {m.name: bundle.extractfile(m).read() for m in bundle if m.isfile()}
    if set(files) != set(selected) or any(data != content(n) for n, data in files.items()):
        raise ValueError('archive_source_mismatch')
    (output / 'source-commit').write_text(commit + '\n')
    (output / 'PRODUCTION-BASELINE.json').write_text(json.dumps({n: observed[n] for n in selected}, indent=2) + '\n')
    names = ('backend.tar.gz', 'source-commit', 'PRODUCTION-BASELINE.json')
    (output / 'SHA256SUMS').write_text(''.join(
        f'{hashlib.sha256((output / n).read_bytes()).hexdigest()}  {n}\n' for n in names))
    return selected


if __name__ == '__main__':
    package(sys.argv[1], sys.argv[2], os.environ.get('BOBTV_PACKAGE_SCOPE', 'all'))
