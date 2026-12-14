import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tarfile

import pytest
sys.path.insert(0, str(Path(__file__).parents[1] / 'deploy'))
import package_backend as pack


def test_default_preserves_original_selection_and_epg_excludes_subtitles():
    extra = 'tools/live_subtitles/subtitle_catalog.py'
    changed = set(pack.EPG_FILES) | {extra}
    observed = {n: '0' * 64 for n in changed}
    content = lambda n: b'# synthetic\n'
    assert set(pack.select_files(changed, observed, content)) == changed
    assert set(pack.select_files(changed, observed, content, 'epg')) == pack.EPG_FILES
    observed[extra] = hashlib.sha256(content(extra)).hexdigest()
    assert extra not in pack.select_files(changed, observed, content)


@pytest.mark.parametrize('case', ['scope', 'baseline', 'catalog'])
def test_invalid_scope_and_incomplete_evidence_fail(case):
    changed = set(pack.EPG_FILES)
    observed = {n: '0' * 64 for n in changed}
    if case == 'baseline': observed.pop(next(iter(pack.EPG_OBSERVATION_FILES)))
    if case == 'catalog': changed.remove('website/epg_catalog.py')
    with pytest.raises(ValueError):
        pack.select_files(changed, observed, lambda n: b'fixture', 'bad' if case == 'scope' else 'epg')


@pytest.mark.parametrize('scope', ['all', 'epg'])
def test_real_cli_archive_matches_frozen_source_and_envelope(tmp_path, scope):
    import os
    root = Path(__file__).parents[2]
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
    root = Path(__file__).parents[2]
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


def test_pr_candidate_has_no_activation_and_production_conditions_remain():
    root = Path(__file__).parents[2]
    workflow = (root/'.github/workflows/resource-lifecycle-backend.yml').read_text()
    candidate = workflow.split('  candidate-package:', 1)[1].split('  stage:', 1)[0]
    assert "if: github.event_name == 'pull_request'" in candidate
    assert 'environment:' not in candidate and 'secrets.' not in candidate
    stage = workflow.split('  stage:', 1)[1].split('  activate:', 1)[0]
    activate = workflow.split('  activate:', 1)[1]
    assert "if: github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'" in stage
    assert "if: github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main' && inputs.activate" in activate
    assert 'environment: bobtv-production' in activate
