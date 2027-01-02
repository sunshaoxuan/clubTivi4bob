"""Offline-only two-module publication; all service operations are synthetic."""
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tarfile
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / 'deploy'))
import activate_approved_backend as backend

SHA = '4ecdc3838b5085d688590edb456a07a19e81eff2'
SERVICE = backend.SUBTITLE_SERVICE
FILES = sorted(backend.SUBTITLE_RESOURCE_FILES)
OLD = b'identity = "old"\n'
NEW = b'identity = "new"\n'
EXEC = ('{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 service.py --client-only'
        ' ; ignore_errors=no ; start_time=n/a ; stop_time=n/a ; pid=0 ; code=(null) ; status=0/0 }')


def archive(path, contents):
    with tarfile.open(path, 'w:gz') as stream:
        for name, data in contents.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            stream.addfile(entry, io.BytesIO(data))
    return path


def case(root, pre='active'):
    root = Path(root)
    site, subtitles, protected = (root / name for name in ('site', 'subtitles', 'protected'))
    for folder in (site, subtitles, protected): folder.mkdir(mode=0o700)
    for name in FILES: (subtitles / Path(name).name).write_bytes(OLD)
    unit = root / 'subtitle.service'
    unit.write_bytes(b'[Service]\nType=simple\n')
    package = archive(root / 'candidate.tar.gz', dict.fromkeys(FILES, NEW))
    plan = {name: {'before': [backend.digest(OLD)], 'after': backend.digest(NEW)} for name in FILES}
    policy = dict(commit=SHA, archiveSha256=backend.digest(package.read_bytes()),
                  unitSha256=backend.digest(unit.read_bytes()),
                  execStartSha256=backend.subtitle_exec_digest(EXEC),
                  preState=pre, recoveryAllowed=True, dropIns={})
    context = dict(plan=plan, policy=policy, roots={'website': str(site), 'tools/live_subtitles': str(subtitles)},
                   protected=str(protected), unit=str(unit), archive=str(package))
    (root / 'context.json').write_text(json.dumps(context))
    (root / 'system.json').write_text(json.dumps({'active': pre, 'startFailures': 0}))
    return context


class System:
    def __init__(self, root):
        self.root = Path(root)
        self.context = json.loads((self.root / 'context.json').read_text())
        self.actions = []
        self.bad_new_health = False
        self.overrides = {}

    def state(self): return json.loads((self.root / 'system.json').read_text())

    def save(self, state):
        path = self.root / 'system.json'
        with path.open('w') as file:
            file.write(json.dumps(state)); file.flush(); os.fsync(file.fileno())

    def __call__(self, action, *args):
        self.actions.append((action, *args))
        assert args[-1] == SERVICE, 'website, EPG or timer control is forbidden'
        state = self.state()
        if action == 'show':
            field = args[0].split('=', 1)[1]
            fields = dict(ActiveState=state['active'], FragmentPath=self.context['unit'],
                          LoadState='loaded', DropInPaths='', TriggeredBy='', NeedDaemonReload='no',
                          Type='simple', User='bobtv', Group='bobtv',
                          WorkingDirectory=self.context['roots']['tools/live_subtitles'],
                          ExecStart=EXEC)
            return self.overrides.get(field, fields.get(field, ''))
        assert action in ('stop', 'start', 'is-active')
        if action == 'stop': state['active'] = 'inactive'
        if action == 'start':
            if state['startFailures']:
                state['startFailures'] -= 1; state['active'] = 'failed'; self.save(state)
                raise RuntimeError('synthetic start failure')
            state['active'] = 'active'
        self.save(state)
        if action == 'is-active': assert state['active'] == 'active'
        return state['active']

    def health(self):
        path = Path(self.context['roots']['tools/live_subtitles']) / Path(FILES[0]).name
        return not (self.bad_new_health and path.read_bytes() == NEW)

    @property
    def mutations(self): return [row for row in self.actions if row[0] != 'show']


def runner(root, context=None, control=None):
    context = context or json.loads((Path(root) / 'context.json').read_text())
    control = control or System(root)
    return backend.SubtitleResourceRelease(context['policy']['commit'], context['policy'],
        context['plan'], {k: Path(v) for k, v in context['roots'].items()},
        control=control, protected=Path(context['protected']), unit=Path(context['unit']),
        health=control.health, pause=lambda _: None)


def assert_files(context, expected):
    for name in FILES:
        path = Path(context['roots']['tools/live_subtitles']) / Path(name).name
        assert path.read_bytes() == expected
        assert path.stat().st_mode & 0o777 == 0o644
        assert path.stat().st_uid == os.geteuid()


@pytest.mark.parametrize('pre', ['active', 'inactive'])
def test_exact_group_preserves_original_state_and_never_controls_other_services(tmp_path, pre):
    context = case(tmp_path, pre); control = System(tmp_path); release = runner(tmp_path, control=control)
    assert release.run(context['archive']) is True
    assert_files(context, NEW)
    assert control.state()['active'] == pre
    assert ('start', SERVICE) in control.mutations if pre == 'active' else ('start', SERVICE) not in control.mutations
    assert release.run(context['archive']) is False
    assert release.run(None, recover=True) is False


@pytest.mark.parametrize('fault', ['scope', 'sha', 'no_policy', 'missing', 'extra', 'after', 'before', 'archive', 'prestate', 'unit', 'exec', 'dropin', 'trigger', 'reload'])
def test_bad_inputs_refuse_before_any_service_change(tmp_path, fault):
    context = case(tmp_path); control = System(tmp_path)
    if fault == 'scope': context['plan'].pop(FILES[0])
    elif fault == 'sha': context['policy']['commit'] = 'f' * 40
    elif fault == 'no_policy': context['policy'] = None
    elif fault in ('missing', 'extra'):
        contents = dict.fromkeys(FILES, NEW)
        if fault == 'missing': contents.pop(FILES[0])
        else: contents['website/epg_store.py'] = NEW
        archive(context['archive'], contents)
    elif fault == 'after': context['plan'][FILES[0]]['after'] = '0' * 64
    elif fault == 'before': context['plan'][FILES[0]]['before'] = ['0' * 64]
    elif fault == 'archive': context['policy']['archiveSha256'] = '0' * 64
    elif fault == 'prestate': control.save({'active': 'inactive', 'startFailures': 0})
    elif fault == 'unit': Path(context['unit']).write_bytes(b'changed\n')
    elif fault == 'exec': control.overrides['ExecStart'] = 'another command'
    elif fault == 'dropin': control.overrides['DropInPaths'] = '/unapproved/dropin.conf'
    elif fault == 'trigger': control.overrides['TriggeredBy'] = 'unapproved.timer'
    elif fault == 'reload': control.overrides['NeedDaemonReload'] = 'yes'
    with pytest.raises((ValueError, TypeError)):
        if fault == 'sha':
            backend.SubtitleResourceRelease(SHA, context['policy'], context['plan'], context['roots'])
        elif fault == 'no_policy':
            backend.activate(context['archive'], context['plan'], context['roots'])
        else: runner(tmp_path, context, control).run(context['archive'])
    assert control.mutations == []
    assert_files(context, OLD)


@pytest.mark.parametrize('pre', ['active', 'inactive'])
@pytest.mark.parametrize('phase', ['prepared', 'stopped', 'installed_0', 'installed_1', 'verified', 'resumed'])
def test_exceptions_restore_both_files_and_prestate(tmp_path, pre, phase):
    context = case(tmp_path, pre); control = System(tmp_path); release = runner(tmp_path, control=control)
    def fail(at):
        if at == phase: raise RuntimeError('synthetic interrupt')
    with pytest.raises(RuntimeError, match='synthetic interrupt'):
        release.run(context['archive'], checkpoint=fail)
    assert_files(context, OLD)
    assert control.state()['active'] == pre
    assert release.load()['state'] == 'rolled_back'
    if phase == 'prepared': assert control.mutations == []


@pytest.mark.parametrize('phase', ['prepared', 'stopped', 'installed_0', 'installed_1', 'verified', 'resumed'])
@pytest.mark.parametrize('pre', ['active', 'inactive'])
def test_sigkill_then_independent_process_recovery(tmp_path, pre, phase):
    context = case(tmp_path, pre)
    crash = subprocess.run([sys.executable, __file__, 'kill', str(tmp_path), phase], capture_output=True)
    assert crash.returncode == -signal.SIGKILL, crash.stderr.decode()
    recovered = subprocess.run([sys.executable, __file__, 'recover', str(tmp_path)], capture_output=True)
    assert recovered.returncode == 0, recovered.stderr.decode()
    assert_files(context, OLD)
    assert System(tmp_path).state()['active'] == pre
    assert runner(tmp_path).load()['state'] == 'rolled_back'
    again = subprocess.run([sys.executable, __file__, 'recover', str(tmp_path)], capture_output=True)
    assert again.returncode == 0, again.stderr.decode()


def interrupted(root):
    context = case(root)
    crash = subprocess.run([sys.executable, __file__, 'kill', str(root), 'installed_0'], capture_output=True)
    assert crash.returncode == -signal.SIGKILL
    return context


@pytest.mark.parametrize('fault', ['unknown_live', 'journal_symlink', 'journal_mode', 'old_blob', 'state', 'entry', 'root'])
def test_unknown_recovery_inputs_never_overwrite_live_bytes(tmp_path, fault):
    context = interrupted(tmp_path); control = System(tmp_path); release = runner(tmp_path, control=control)
    if fault == 'unknown_live':
        (Path(context['roots']['tools/live_subtitles']) / Path(FILES[1]).name).write_bytes(b'unknown = True\n')
    elif fault == 'journal_symlink':
        path = release.directory / 'record.json'; saved = tmp_path / 'saved-record'; path.rename(saved); path.symlink_to(saved)
    elif fault == 'journal_mode': (release.directory / 'record.json').chmod(0o644)
    elif fault == 'old_blob': (release.directory / '0.before').write_bytes(b'tampered')
    elif fault in ('state', 'entry'):
        path = release.directory / 'record.json'; record = json.loads(path.read_text())
        if fault == 'state': record['state'] = 'invented'
        else: record['entries'][0]['name'] = '/arbitrary/target'
        path.write_text(json.dumps(record))
    else:
        replacement = tmp_path / 'other-root'; replacement.mkdir()
        for name in FILES: (replacement / Path(name).name).write_bytes(OLD)
        context['roots']['tools/live_subtitles'] = str(replacement)
        control.context = context; release = runner(tmp_path, context, control)
    before = {p: p.read_bytes() for p in Path(context['roots']['tools/live_subtitles']).iterdir()}
    with pytest.raises((ValueError, OSError)): release.run(None, recover=True)
    assert {p: p.read_bytes() for p in before} == before
    assert control.mutations == []


def test_unreconciled_journal_blocks_new_activation_and_locks_are_exclusive(tmp_path):
    context = interrupted(tmp_path); control = System(tmp_path); release = runner(tmp_path, control=control)
    with pytest.raises(ValueError, match='unreconciled'): release.run(context['archive'])
    assert control.mutations == []
    context['policy']['commit'] = 'f' * 40
    with pytest.raises(ValueError, match='unreconciled'): runner(tmp_path, context, control).run(context['archive'])
    with release.locked():
        other = subprocess.run([sys.executable, __file__, 'recover', str(tmp_path)], capture_output=True)
        assert other.returncode != 0
        assert b'BlockingIOError' in other.stderr


def test_service_restart_and_health_failures_restore_old_version(tmp_path):
    context = case(tmp_path); control = System(tmp_path); release = runner(tmp_path, control=control)
    control.save({'active': 'active', 'startFailures': 1})
    with pytest.raises(RuntimeError, match='synthetic start failure'): release.run(context['archive'])
    assert_files(context, OLD); assert control.state()['active'] == 'active'


def test_bad_new_health_restores_old_healthy_service(tmp_path):
    context = case(tmp_path); control = System(tmp_path); control.bad_new_health = True
    release = runner(tmp_path, control=control)
    with pytest.raises(RuntimeError, match='health_not_restored'): release.run(context['archive'])
    assert_files(context, OLD); assert control.state()['active'] == 'active'


def test_failed_rollback_stays_auditable_and_explicit_recovery_completes(tmp_path):
    context = case(tmp_path); control = System(tmp_path); release = runner(tmp_path, control=control)
    control.save({'active': 'active', 'startFailures': 2})
    with pytest.raises(RuntimeError, match='formal_resume'): release.run(context['archive'])
    assert_files(context, OLD); assert control.state()['active'] == 'failed'
    assert release.load()['state'] == 'recovery_required'
    assert release.run(None, recover=True) is True
    assert_files(context, OLD); assert control.state()['active'] == 'active'


def test_prestate_drift_before_stop_is_not_overridden(tmp_path):
    context = case(tmp_path); control = System(tmp_path); release = runner(tmp_path, control=control)
    def change(phase):
        if phase == 'prepared': control.save({'active': 'inactive', 'startFailures': 0})
    with pytest.raises(ValueError, match='prestate_changed'): release.run(context['archive'], checkpoint=change)
    assert control.state()['active'] == 'inactive'
    assert control.mutations == []; assert_files(context, OLD)


def test_file_and_parent_directory_fsyncs_are_executed(tmp_path):
    context = case(tmp_path); synced = []
    original = os.fsync
    def sync(fd):
        import stat
        synced.append(stat.S_ISDIR(os.fstat(fd).st_mode)); original(fd)
    with patch.object(os, 'fsync', sync): runner(tmp_path).run(context['archive'])
    assert synced.count(True) >= 6
    assert synced.count(False) >= 6


@pytest.mark.parametrize('pre', ['active', 'inactive'])
@pytest.mark.parametrize('fault', ['write_0', 'write_1', 'journal_update', 'journal_empty'])
def test_crash_between_live_write_and_durable_state_update(tmp_path, pre, fault):
    context = case(tmp_path, pre)
    crash = subprocess.run([sys.executable, __file__, 'writekill', str(tmp_path), fault], capture_output=True)
    assert crash.returncode == -signal.SIGKILL, crash.stderr.decode()
    recovered = subprocess.run([sys.executable, __file__, 'recover', str(tmp_path)], capture_output=True)
    assert recovered.returncode == 0, recovered.stderr.decode()
    assert_files(context, OLD)
    assert System(tmp_path).state()['active'] == pre


def test_lost_exclusion_blocks_second_write_and_rolls_back_under_a_fresh_stop(tmp_path):
    context = case(tmp_path); control = System(tmp_path); release = runner(tmp_path, control=control)
    def race(phase):
        if phase == 'installed_0': control.save({'active': 'active', 'startFailures': 0})
    with pytest.raises(RuntimeError, match='exclusion_lost'):
        release.run(context['archive'], checkpoint=race)
    assert_files(context, OLD)
    assert control.state()['active'] == 'active'


def test_valid_prior_completed_transaction_allows_next_exact_approved_sha(tmp_path):
    context = case(tmp_path); runner(tmp_path).run(context['archive'])
    # Explicit next approved transaction with its own exact before hashes.
    context['policy']['commit'] = 'b' * 40
    for value in context['plan'].values(): value['before'] = [backend.digest(NEW)]
    release = runner(tmp_path, context)
    assert release.run(context['archive']) is True
    assert_files(context, NEW)


def test_loaded_exec_ignores_runtime_timestamps_but_keeps_command_binding(tmp_path):
    context = case(tmp_path); control = System(tmp_path)
    control.overrides['ExecStart'] = EXEC.replace('start_time=n/a', 'start_time=Thu 2026-12-24 18:00:00 UTC').replace('pid=0', 'pid=1234')
    assert runner(tmp_path, context, control).run(context['archive']) is True
    assert backend.subtitle_exec_digest(EXEC) == backend.subtitle_exec_digest(control.overrides['ExecStart'])
    control.overrides['ExecStart'] = EXEC.replace('--client-only', '--different-mode')
    with pytest.raises(ValueError, match='unit_binding_drift'):
        runner(tmp_path, context, control).run(None, recover=True)


@pytest.mark.parametrize('value', ['', 'python service.py', EXEC + ' ' + EXEC,
    EXEC.replace('path=/usr/bin/python3', 'path=relative'), EXEC.replace(' ; pid=0', ''), 'x' * 16385])
def test_unknown_loaded_exec_format_refuses(value):
    with pytest.raises(ValueError, match='exec_metadata_unknown'):
        backend.subtitle_exec_digest(value)


@pytest.mark.parametrize('pre', ['active', 'inactive'])
def test_approved_existing_dropin_is_preserved(tmp_path, pre):
    context = case(tmp_path, pre); control = System(tmp_path)
    directory = tmp_path / 'subtitle.service.d'; directory.mkdir()
    path = directory / '40-existing.conf'; path.write_bytes(b'[Service]\nTasksMax=128\n')
    context['policy']['dropIns'] = {str(path): backend.digest(path.read_bytes())}
    control.overrides['DropInPaths'] = str(path)
    assert runner(tmp_path, context, control).run(context['archive']) is True
    assert path.read_bytes() == b'[Service]\nTasksMax=128\n'
    assert control.state()['active'] == pre


@pytest.mark.parametrize('fault', ['digest', 'path', 'symlink', 'writable', 'extra_loaded'])
def test_dropin_drift_or_unsafe_approval_refuses(tmp_path, fault):
    context = case(tmp_path); control = System(tmp_path)
    directory = tmp_path / 'subtitle.service.d'; directory.mkdir()
    path = directory / '40-existing.conf'; path.write_bytes(b'[Service]\nTasksMax=128\n')
    context['policy']['dropIns'] = {str(path): backend.digest(path.read_bytes())}
    control.overrides['DropInPaths'] = str(path)
    if fault == 'digest': path.write_bytes(b'changed')
    elif fault == 'path': context['policy']['dropIns'] = {str(tmp_path / 'outside.conf'): '0' * 64}
    elif fault == 'symlink':
        saved = tmp_path / 'outside'; path.rename(saved); path.symlink_to(saved)
    elif fault == 'writable': path.chmod(0o666)
    else: control.overrides['DropInPaths'] += ' /unapproved.conf'
    with pytest.raises(ValueError): runner(tmp_path, context, control).run(context['archive'])
    assert control.mutations == []


@pytest.mark.parametrize('field', ['PropagatesStopTo', 'ExecStopPost', 'RequiredBy'])
def test_unapproved_unit_side_effects_refuse_before_stop(tmp_path, field):
    context = case(tmp_path); control = System(tmp_path)
    control.overrides[field] = 'synthetic external side effect'
    with pytest.raises(ValueError): runner(tmp_path, context, control).run(context['archive'])
    assert control.mutations == []


@pytest.mark.parametrize('fault', ['symlink', 'writable', 'hardlink', 'too_large'])
def test_unsafe_interrupted_journal_temporary_still_refuses(tmp_path, fault):
    context = interrupted(tmp_path); control = System(tmp_path); release = runner(tmp_path, context, control)
    path = release.directory / '.record-synthetic'
    if fault == 'symlink': path.symlink_to(release.directory / 'record.json')
    elif fault == 'hardlink': os.link(release.directory / 'record.json', path)
    else:
        path.write_bytes(b'x' * 65537 if fault == 'too_large' else b'')
        path.chmod(0o666 if fault == 'writable' else 0o600)
    with pytest.raises((ValueError, OSError)): release.run(None, recover=True)
    assert control.mutations == []


if __name__ == '__main__':
    mode, root = sys.argv[1:3]
    context = json.loads((Path(root) / 'context.json').read_text())
    release = runner(root)
    if mode == 'kill':
        phase = sys.argv[3]
        def kill(at):
            if at == phase: os.kill(os.getpid(), signal.SIGKILL)
        release.run(context['archive'], checkpoint=kill)
        raise SystemExit('checkpoint not reached')
    if mode == 'recover': release.run(None, recover=True)
    if mode == 'writekill':
        fault = sys.argv[3]
        original = backend._route_replace
        writes = [0]
        def replace(change, data):
            original(change, data)
            index = writes[0]; writes[0] += 1
            if fault == 'write_' + str(index): os.kill(os.getpid(), signal.SIGKILL)
        backend._route_replace = replace
        original_rename = os.replace
        def rename(source, target):
            if (fault == 'journal_update' and Path(target).parent == release.directory
                    and Path(target).name == 'record.json'):
                os.kill(os.getpid(), signal.SIGKILL)
            original_rename(source, target)
        os.replace = rename
        original_temp = backend.tempfile.mkstemp
        def mkstemp(*args, **kwargs):
            result = original_temp(*args, **kwargs)
            if (fault == 'journal_empty' and kwargs.get('prefix') == '.record-'
                    and Path(kwargs['dir']) == release.directory):
                os.kill(os.getpid(), signal.SIGKILL)
            return result
        backend.tempfile.mkstemp = mkstemp
        release.run(context['archive'])
        raise SystemExit('write checkpoint not reached')


@pytest.mark.parametrize('fault', ['none','missing','changed','uncommitted','archive','wrong_root','unknown'])
def test_pinned_history_never_retargets_recovery(tmp_path,monkeypatch,fault):
    c = case(tmp_path)
    old = runner(tmp_path)
    old.run(c['archive'])
    previous = old.roots['tools/live_subtitles']
    new = tmp_path / 'new'
    new.mkdir()
    for name in FILES:
        (new / Path(name).name).write_bytes(OLD)
    live = runner(tmp_path)
    live.roots['tools/live_subtitles'] = new
    record = old.directory / 'record.json'
    if fault == 'uncommitted':
        j = json.loads(record.read_bytes())
        j['state'] = j['events'][-1] = 'prepared'
        record.write_text(json.dumps(j))
    monkeypatch.setattr(backend, '_PREVIOUS_SUBTITLE_ROOT', previous.resolve())
    monkeypatch.setattr(backend, '_PREVIOUS_SUBTITLE_BINDING', old.binding())
    monkeypatch.setattr(backend, '_CURRENT_SUBTITLE_BINDING', live.binding())
    monkeypatch.setattr(backend, '_PREVIOUS_SUBTITLE_RECORDS',
                        {SHA: backend.digest(record.read_bytes())})
    monkeypatch.setattr(backend, 'SUBTITLE_JOURNAL_ROOT', old.protected)
    if fault == 'missing': old.directory.rename(tmp_path / 'retained')
    if fault == 'changed': record.write_bytes(record.read_bytes()+b' ')
    if fault == 'archive': (old.directory/'candidate.tar.gz').write_bytes(b'bad')
    if fault == 'wrong_root': previous.rename(tmp_path/'prior'); previous.mkdir()
    if fault == 'unknown': monkeypatch.setattr(backend, '_PREVIOUS_SUBTITLE_RECORDS', {})
    def history():
        with backend.subtitle_history_barrier(c['plan'],live.roots,()):
            pass
    if fault == 'none':
        history()
        assert live.load_history()['state'] == 'committed'
    else:
        with pytest.raises(ValueError): history()
    with pytest.raises((ValueError,FileNotFoundError)): live.load()
    assert all((new / Path(name).name).read_bytes() == OLD for name in FILES)
