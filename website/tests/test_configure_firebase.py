"""The live Firebase switch rewrites only the four project fields and backs up first."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import pytest
ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('configure_firebase', ROOT / 'tools/accounts/configure_firebase.py')
cf = importlib.util.module_from_spec(spec); spec.loader.exec_module(cf)
LIVE_COMMIT = '19f358a2'  # accounts.py deployed on ccnode when the switch was made


@pytest.fixture
def live(tmp_path):
    site = tmp_path / 'site'; site.mkdir()
    for name in ('accounts.py', 'route_lead_review.py', 'route_lead_review.js', 'route_lead_review.html'):
        commit = LIVE_COMMIT if name.endswith('.py') else 'ccf92380'
        (site / name).write_bytes(subprocess.check_output(['git', '-C', str(ROOT), 'show', f'{commit}:website/{name}']))
    config = tmp_path / 'accounts.json'
    config.write_text(json.dumps({'secret': 's' * 40, 'smtp_password': 'keep', 'firebase_api_key': 'old-key',
        'firebase_auth_domain': 'r-hospital-c8069.firebaseapp.com', 'firebase_project_id': 'r-hospital-c8069',
        'firebase_app_id': '1:1:web:old'}))
    return site, config, tmp_path / 'backups'


def run(site, config, backups, dry=False, admins=cf.EXPECTED_ADMINS):
    return subprocess.run([sys.executable, '-c', cf.UPDATE, str(config), str(site), str(backups), '1' if dry else '0'],
        input=json.dumps({'fields': cf.FIREBASE, 'admins': admins}), text=True, encoding='utf-8', capture_output=True)


def test_switch_keeps_other_fields_and_backs_up(live):
    site, config, backups = live
    original = config.read_bytes()
    out = run(site, config, backups); assert out.returncode == 0, out.stderr
    result = json.loads(out.stdout)
    assert result['before'] == 'r-hospital-c8069' and result['after'] == 'bobtv-8c79f' and result['changed']
    values = json.loads(config.read_text())
    assert {k: values[k] for k in cf.FIREBASE} == cf.FIREBASE
    assert values['secret'] == 's' * 40 and values['smtp_password'] == 'keep'
    folder = Path(result['backup'])
    assert (folder / 'accounts.json').read_bytes() == original
    assert json.loads((folder / 'manifest.json').read_text())['before']['firebase_project_id'] == 'r-hospital-c8069'
    again = json.loads(run(site, config, backups).stdout)
    assert again['changed'] is False and 'backup' not in again


def test_dry_run_changes_nothing(live):
    site, config, backups = live
    original = config.read_bytes()
    assert json.loads(run(site, config, backups, dry=True).stdout)['dryRun'] is True
    assert config.read_bytes() == original and not backups.exists()


def test_refuses_when_admin_allowlist_differs(live):
    site, config, backups = live
    original = config.read_bytes()
    out = run(site, config, backups, admins="ADMINS = frozenset({'someone@example.com'})")
    assert out.returncode and config.read_bytes() == original and not backups.exists()
