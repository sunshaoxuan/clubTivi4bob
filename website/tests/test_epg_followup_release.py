"""Paired EPG release gates using authored modules and temporary repositories."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / 'deploy'))
import package_epg_followup as package
import activate_approved_backend as activator
import receive_resource_lifecycle as receiver
from test_backend_activator import System, bundle

PAIR = activator.EPG_FOLLOWUP_FILES


@pytest.fixture
def source(tmp_path, monkeypatch):
    repo = tmp_path / 'repo'
    (repo / 'website/deploy').mkdir(parents=True)
    (repo / 'docs').mkdir()
    baseline = {n: 'a' * 64 for n in PAIR}
    for name in PAIR:
        (repo / name).write_text('fixture = ' + repr(name) + '\n')
    (repo / 'docs/resource-lifecycle-production-source-hashes-20261203.json').write_text(json.dumps(baseline))
    for filename in ('package_epg_followup.py', 'activate_approved_backend.py'):
        (repo / 'website/deploy' / filename).write_bytes((Path(package.__file__).parent / filename).read_bytes())
    subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    subprocess.run(['git', '-C', str(repo), 'add', '.'], check=True)
    subprocess.run(['git', '-C', str(repo), '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.org',
                    '-c', 'commit.gpgsign=false', 'commit', '-qm', 'authored release fixture'], check=True)
    monkeypatch.setattr(package, 'ROOT', repo)
    sha = package.git('rev-parse', 'HEAD').decode().strip()
    return repo, sha, baseline


def test_real_packaging_cli_has_exact_pair_and_source_bytes(source, tmp_path):
    repo, sha, baseline = source
    output = tmp_path / 'stage'
    subprocess.run([sys.executable, str(repo / 'website/deploy/package_epg_followup.py'), sha, str(output)], check=True)
    assert set(p.name for p in output.iterdir()) == receiver.ENVELOPE
    assert (output / 'source-commit').read_text().strip() == sha
    assert json.loads((output / 'PRODUCTION-BASELINE.json').read_text()) == baseline
    files = activator.read_candidate(output / 'backend.tar.gz', baseline)
    assert set(files) == PAIR
    for name, data in files.items():
        assert data == package.git('show', sha + ':' + name)
    checks = receiver.checksums(output / 'SHA256SUMS', receiver.ENVELOPE - {'SHA256SUMS'})
    assert all(receiver.sha256(output / n) == value for n, value in checks.items())


@pytest.mark.parametrize('fault', ['missing', 'none', 'invalid', 'wrong_commit'])
def test_bad_baseline_or_wrong_commit_fails_before_output(source, tmp_path, fault):
    _, sha, baseline = source
    baseline = dict(baseline)
    name = min(PAIR)
    if fault == 'missing':
        baseline.pop(name)
    elif fault == 'none':
        baseline[name] = None
    elif fault == 'invalid':
        baseline[name] = 'not-a-sha256'
    else:
        sha = '0' * 40
    with pytest.raises(ValueError):
        package.package(sha, tmp_path / 'stage', baseline)
    assert not (tmp_path / 'stage').exists()


@pytest.mark.parametrize('fault', ['half_group', 'missing_archive', 'bad_after', 'live_drift', 'absent_before'])
def test_followup_pair_refuses_invalid_plan_before_stopping_services(tmp_path, fault):
    site = tmp_path / 'site'
    site.mkdir()
    contents = {n: b'new = True\n' for n in PAIR}
    for name in PAIR:
        (site / Path(name).name).write_bytes(b'old = True\n')
    plan = {n: {'before': [activator.digest(b'old = True\n')], 'after': activator.digest(data)}
            for n, data in contents.items()}
    first = min(PAIR)
    if fault == 'half_group':
        del plan[first]
        del contents[first]
    elif fault == 'missing_archive':
        del contents[first]
    elif fault == 'bad_after':
        contents[first] = b'wrong = True\n'
    elif fault == 'live_drift':
        (site / Path(first).name).write_bytes(b'changed = True\n')
    else:
        plan[first]['before'].append(None)
    archive = bundle(tmp_path / 'backend.tar.gz', contents)
    control = System()
    with pytest.raises(ValueError):
        activator.activate(archive, plan, {'website': site, 'tools/live_subtitles': tmp_path}, control=control)
    assert control.actions == []


def test_followup_failure_rolls_back_both_files_and_metadata(tmp_path, monkeypatch):
    site = tmp_path / 'site'
    site.mkdir()
    contents = {n: b'new = True\n' for n in PAIR}
    plan = {n: {'before': [activator.digest(b'old = True\n')], 'after': activator.digest(data)}
            for n, data in contents.items()}
    for name in PAIR:
        path = site / Path(name).name
        path.write_bytes(b'old = True\n')
        path.chmod(0o640)
    original = activator.replace
    count = 0
    def fail_second(change, data):
        nonlocal count
        count += 1
        if count == 2:
            raise RuntimeError('fixture second file failed')
        return original(change, data)
    monkeypatch.setattr(activator, 'replace', fail_second)
    control = System()
    with pytest.raises(RuntimeError, match='fixture second file failed'):
        activator.activate(bundle(tmp_path / 'backend.tar.gz', contents), plan,
                           {'website': site, 'tools/live_subtitles': tmp_path}, control=control)
    for name in PAIR:
        path = site / Path(name).name
        assert path.read_bytes() == b'old = True\n' and path.stat().st_mode & 0o777 == 0o640
    assert not list(site.glob('.bobtv-activation-*'))
    assert not any('bobtv-client-subtitles.service' in args for args in control.actions)


def test_followup_only_pauses_its_source_search_and_restores_timer(tmp_path):
    site = tmp_path / 'site'
    site.mkdir()
    contents = {n: b'new = True\n' for n in PAIR}
    plan = {n: {'before': [activator.digest(b'old = True\n')], 'after': activator.digest(data)}
            for n, data in contents.items()}
    for name in PAIR:
        (site / Path(name).name).write_bytes(b'old = True\n')
    class ActiveSource(System):
        def __call__(self, action, *args):
            if action == 'show':
                self.actions.append((action, *args))
                return 'active'
            return super().__call__(action, *args)
    control = ActiveSource()
    activator.activate(bundle(tmp_path / 'backend.tar.gz', contents), plan,
                       {'website': site, 'tools/live_subtitles': tmp_path}, control=control)
    assert ('stop', 'bobtv-epg-source-discovery.timer') in control.actions
    assert ('stop', 'bobtv-epg-source-discovery.service') in control.actions
    assert control.actions[-1] == ('start', 'bobtv-epg-source-discovery.timer')
    changed_units = {u for action, *args in control.actions if action != 'show' for u in args}
    assert changed_units == {'bobtv-epg-source-discovery.timer', 'bobtv-epg-source-discovery.service'}


def test_pipeline_followup_scope_is_explicit_and_pr_candidate_has_no_production_access():
    text = (Path(__file__).parents[2] / '.github/workflows/resource-lifecycle-backend.yml').read_text()
    assert 'options: [all, epg_followup, route_recovery, subtitle_resources, subtitle_guide]' in text and 'default: all' in text
    assert '[[ "$BOBTV_BACKEND_SCOPE" == all ]]' in text
    candidate = text.split('  followup-candidate:', 1)[1].split('  stage:', 1)[0]
    assert "github.event_name == 'pull_request'" in candidate
    assert 'environment:' not in candidate and 'secrets.' not in candidate and 'ssh ' not in candidate
    assert "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main' && inputs.activate" in text
