"""Mandatory dual-version test routing for the recovery-only review branch.

Every original forward test runs unchanged on the exact frozen forward commit.
Only the 16 explicitly classified new-feature cases are assigned to that version;
all other collected cases also run against captured recovery bytes. Nothing is
xfail/skip or continue-on-error. Test inventory and JUnit counts fail closed.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
FORWARD = '80ea5d106be774ff0fd3321bc8f6c59e488888c3'
PAYLOAD = '0f2f56f46065446d055b5ec8281585655abde11d'
NEW_TEST = 'website/tests/test_epg_followup_planning.py'
OLD_HASHES = {
    'website/epg_auto_search.py': 'f704b33ecef7706b7e34c6670b678653fcbf84745c70976c853f94a5ee60fb80',
    'website/epg_evidence_review.py': '2e9bae4c403e62466f060c24c7a637858d6dda6c3cde795bfcfedc1f132fba79',
}


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT, stderr=subprocess.DEVNULL)


def ensure_object(commit):
    if subprocess.run(['git', 'cat-file', '-e', commit + '^{commit}'], cwd=ROOT,
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        # Only fixed, reviewed public source objects, never data/model endpoints.
        subprocess.run(['git', 'fetch', '--no-tags', 'origin', commit], cwd=ROOT, check=True)
    if git('rev-parse', commit + '^{commit}').decode().strip() != commit:
        raise ValueError('fixed_source_commit_required')


def validate_sources():
    routing = json.loads((ROOT / 'docs/epg-recovery-version-routing-20261216.json').read_text())
    if routing['forwardCommit'] != FORWARD or routing['recoveryPayloadCommit'] != PAYLOAD:
        raise ValueError('version_identity_mismatch')
    for commit in (FORWARD, PAYLOAD):
        ensure_object(commit)
    for name, expected in OLD_HASHES.items():
        if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != expected:
            raise ValueError('recovery_payload_drift')
        if hashlib.sha256(git('show', PAYLOAD + ':' + name)).hexdigest() != expected:
            raise ValueError('recorded_recovery_source_mismatch')
    original = git('show', FORWARD + ':' + NEW_TEST)
    if (ROOT / NEW_TEST).read_bytes() != original or hashlib.sha256(original).hexdigest() != routing['originalNewAssertionsFileSha256']:
        raise ValueError('forward_assertions_changed')
    return routing


def collect(workspace, directory):
    destination = directory / 'collected.json'
    plugin = directory / 'version_inventory.py'
    plugin.write_text('''import json,os
from pathlib import Path
def pytest_collection_finish(session):
    Path(os.environ['BOBTV_TEST_INVENTORY']).write_text(json.dumps([x.nodeid for x in session.items]))
''')
    env = dict(os.environ, BOBTV_TEST_INVENTORY=str(destination))
    env['PYTHONPATH'] = str(directory) + os.pathsep + env.get('PYTHONPATH', '')
    subprocess.run([sys.executable, '-m', 'pytest', '--collect-only', '-q', '-p', 'version_inventory',
                    'website/tests', '-o', 'cache_dir=' + str(directory / 'cache')], cwd=workspace,
                   env=env, stdout=subprocess.DEVNULL, check=True)
    nodes = json.loads(destination.read_text())
    if len(nodes) != len(set(nodes)):
        raise ValueError('duplicate_test_identity')
    return nodes


def route_versions(forward_nodes, recovery_nodes, cases):
    new_only = [case['nodeid'] for case in cases]
    if len(new_only) != 16 or len(set(new_only)) != 16 or len(forward_nodes) != 1737:
        raise ValueError('frozen_forward_inventory_changed')
    legacy_compatible = {NEW_TEST + '::test_missing_fields_are_explicit_without_category_country_promotion[GB-Fixture Broadcaster Alpha]',
                         NEW_TEST + '::test_missing_fields_are_explicit_without_category_country_promotion[CA-Fixture Broadcaster Beta]',
                         NEW_TEST + '::test_changed_target_does_not_reuse_previous_identity_review'}
    expected_routed = {node for node in forward_nodes if node.startswith(NEW_TEST + '::')} - legacy_compatible
    if set(new_only) != expected_routed:
        raise ValueError('unexpected_version_routing')
    if not set(new_only) <= set(forward_nodes) & set(recovery_nodes):
        raise ValueError('classified_case_missing')
    if not set(forward_nodes) <= set(recovery_nodes):
        raise ValueError('original_test_removed')
    recovery_selected = [node for node in recovery_nodes if node not in set(new_only)]
    if set(new_only) - set(forward_nodes) or set(recovery_nodes) - (set(recovery_selected) | set(forward_nodes)):
        raise ValueError('unexecuted_test')
    return recovery_selected


def validate_junit(path, expected):
    cases = list(ET.parse(path).iter('testcase'))
    if len(cases) != expected or any(c.find(tag) is not None for c in cases for tag in ('failure', 'error', 'skipped')):
        raise ValueError('test_gate_incomplete_or_failed')


def run_tests(workspace, nodes, output, label):
    args = output / (label + '-arguments.txt')
    args.write_text('\n'.join(nodes) + '\n')
    junit = output / (label + '-junit.xml')
    subprocess.run([sys.executable, '-m', 'pytest', '-q', '@' + str(args),
                    '-o', 'cache_dir=' + str(output / (label + '-cache')),
                    '--junitxml=' + str(junit)], cwd=workspace, check=True)
    validate_junit(junit, len(nodes))


def run(output):
    routing = validate_sources()
    output.mkdir()
    with tempfile.TemporaryDirectory(prefix='bobtv-forward-frozen-') as temporary:
        forward = Path(temporary)
        archive = output / 'frozen-source.tar'
        archive.write_bytes(git('archive', FORWARD))
        with tarfile.open(archive) as source:
            source.extractall(forward, filter='data')
        archive.unlink()
        for label in ('forward-inventory', 'recovery-inventory'):
            (output / label).mkdir()
        forward_nodes = collect(forward, output / 'forward-inventory')
        recovery_nodes = collect(ROOT, output / 'recovery-inventory')
        selected = route_versions(forward_nodes, recovery_nodes, routing['cases'])
        # Both subprocess results are mandatory. Any original forward failure stops.
        run_tests(forward, forward_nodes, output, 'forward-80ea5d1-full')
        run_tests(ROOT, selected, output, 'recovery-compatible')
        result = {'forwardCommit': FORWARD, 'recoveryPayloadCommit': PAYLOAD,
                  'forwardPassed': len(forward_nodes), 'recoveryPassed': len(selected),
                  'testedCheckoutCommit': git('rev-parse', 'HEAD').decode().strip(),
                  'routedNewFeatureCases': 16, 'skipped': 0, 'waived': 0,
                  'compatibilityTestsOnBothVersions': 1721, 'newRecoveryTests': len(selected) - 1721,
                  'originalNewAssertionsSha256': routing['originalNewAssertionsFileSha256'],
                  'versionRouting': routing['cases'],
                  'originalTestsUnexecuted': 0, 'recoveryHashes': OLD_HASHES}
        (output / 'dual-version-result.json').write_text(json.dumps(result, indent=2) + '\n')
        print(json.dumps(result))
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    run(parser.parse_args().output)
