"""Requires the full release baseline history, as the real packager does."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import pytest
sys.path.insert(0, str(Path(__file__).parents[1]))
import package_backend as pack

@pytest.mark.parametrize('scope', ['all', 'epg'])
def test_real_cli_archive_matches_frozen_source_and_envelope(tmp_path, scope):
    import os
    root = Path(__file__).parents[3]
    sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
    destination = tmp_path / 'candidate'
    subprocess.run([sys.executable, 'website/deploy/package_backend.py', sha, str(destination)],
                   cwd=root, env={**os.environ, 'BOBTV_PACKAGE_SCOPE': scope}, check=True)
    baseline = json.loads((destination / 'PRODUCTION-BASELINE.json').read_text())
    with tarfile.open(destination / 'backend.tar.gz') as archive:
        files = {m.name: archive.extractfile(m).read() for m in archive if m.isfile()}
    assert set(files) == set(baseline)
    if scope == 'epg': assert set(files) == pack.EPG_FILES
    for name, data in files.items():
        assert data == subprocess.check_output(['git', 'show', f'{sha}:{name}'], cwd=root)
    assert (destination / 'source-commit').read_text().strip() == sha
    assert set(p.name for p in destination.iterdir()) == {'backend.tar.gz','source-commit','SHA256SUMS','PRODUCTION-BASELINE.json'}
    for line in (destination / 'SHA256SUMS').read_text().splitlines():
        digest, name = line.split('  ')
        assert hashlib.sha256((destination / name).read_bytes()).hexdigest() == digest


def test_default_cli_selection_matches_previous_workflow_algorithm(tmp_path):
    root = Path(__file__).parents[3]
    sha = subprocess.check_output(['git','rev-parse','HEAD'], cwd=root, text=True).strip()
    observed = json.loads((root/'docs/resource-lifecycle-production-source-hashes-20261203.json').read_text())
    changed = subprocess.check_output(['git','diff','--name-only','--diff-filter=AM',pack.BASE,sha],cwd=root,text=True).splitlines()
    approved = {f'website/{n}' for n in pack.SITE} | {f'tools/live_subtitles/{n}' for n in pack.SUBTITLES}
    expected = approved.intersection(changed)
    def content(name): return subprocess.check_output(['git','show',f'{sha}:{name}'],cwd=root)
    if expected & pack.EPG_OBSERVATION_FILES:
        expected.update(pack.EPG_OBSERVATION_FILES)
        expected = {n for n in expected if n in pack.EPG_OBSERVATION_FILES or observed[n] != hashlib.sha256(content(n)).hexdigest()}
    assert pack.select_files(changed, observed, content) == sorted(expected)

