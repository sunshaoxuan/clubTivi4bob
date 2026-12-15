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
