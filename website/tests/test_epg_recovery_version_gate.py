"""The recovery version router is fail-closed and preserves the frozen forward gate."""
import copy
import importlib.util
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

import pytest

ROOT = Path(__file__).parents[2]
spec = importlib.util.spec_from_file_location('recovery_versions', ROOT / 'tools/diagnostics/verify_epg_recovery_versions.py')
versions = importlib.util.module_from_spec(spec); spec.loader.exec_module(versions)


def inventory():
    routing = json.loads((ROOT / 'docs/epg-recovery-version-routing-20261216.json').read_text())
    cases = routing['cases']
    nodes = [c['nodeid'] for c in cases] + [
        versions.NEW_TEST + '::test_missing_fields_are_explicit_without_category_country_promotion[GB-Fixture Broadcaster Alpha]',
        versions.NEW_TEST + '::test_missing_fields_are_explicit_without_category_country_promotion[CA-Fixture Broadcaster Beta]',
        versions.NEW_TEST + '::test_changed_target_does_not_reuse_previous_identity_review',
    ] + ['website/tests/test_authored.py::test_case_' + str(i) for i in range(1718)]
    assert len(nodes) == 1737
    return nodes, cases


def test_all_original_assertions_run_on_frozen_forward_and_every_other_test_runs_on_recovery():
    forward, cases = inventory(); recovery = forward + ['website/tests/test_recovery.py::test_added']
    selected = versions.route_versions(forward, recovery, cases)
    assert len(selected) == 1722
    assert set(recovery) <= set(selected) | set(forward)
    assert len(set(forward) - set(selected)) == 16


@pytest.mark.parametrize('fault', ['removed_forward', 'removed_recovery', 'extra_route', 'different_route', 'missing_case'])
def test_missing_test_or_expanded_routing_fails(fault):
    forward, cases = inventory(); recovery = list(forward); cases = copy.deepcopy(cases)
    if fault == 'removed_forward': forward.pop()
    if fault == 'removed_recovery': recovery.pop()
    if fault == 'extra_route': cases.append(dict(cases[0]))
    if fault == 'different_route': cases[0]['nodeid'] = forward[-1]
    if fault == 'missing_case': recovery.remove(cases[0]['nodeid'])
    with pytest.raises(ValueError): versions.route_versions(forward, recovery, cases)


@pytest.mark.parametrize('outcome', ['failure', 'error', 'skipped', 'wrong_count'])
def test_junit_cannot_turn_failure_or_skip_into_a_pass(tmp_path, outcome):
    root = ET.Element('testsuite'); case = ET.SubElement(root, 'testcase', name='authored')
    if outcome != 'wrong_count': ET.SubElement(case, outcome)
    path = tmp_path / 'result.xml'; ET.ElementTree(root).write(path)
    with pytest.raises(ValueError): versions.validate_junit(path, 2 if outcome == 'wrong_count' else 1)


def test_deployment_sections_permissions_and_activation_conditions_unchanged():
    import subprocess
    path = '.github/workflows/resource-lifecycle-backend.yml'
    before = subprocess.check_output(['git', 'show', versions.FORWARD + ':' + path], cwd=ROOT, text=True)
    after = (ROOT / path).read_text()
    assert before.split('  followup-candidate:', 1)[1] == after.split('  followup-candidate:', 1)[1]
    assert before.split('jobs:', 1)[0] == after.split('jobs:', 1)[0]
    assert 'continue-on-error' not in after
    assert 'pytest.skip' not in (ROOT / 'tools/diagnostics/verify_epg_recovery_versions.py').read_text()


def test_runtime_and_original_new_assertions_are_bound_to_exact_versions():
    assert versions.validate_sources()['forwardCommit'] == versions.FORWARD
