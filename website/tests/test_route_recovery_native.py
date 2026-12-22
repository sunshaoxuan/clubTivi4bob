import json,os,hashlib,fcntl,contextlib
from pathlib import Path
import pytest
from test_route_recovery_package import a,setup,NAME

class FakeSystem:
    def __init__(self, root, roots, paths, active=True):
        self.file=root/'system.json';self.root=root;self.roots=roots;self.paths=paths;self.calls=[]
        self.file.write_text(json.dumps({'timer':'active' if active else 'inactive','service':'inactive','enabled':'enabled'}))
    def __call__(self,action,*args):
        state=json.loads(self.file.read_text())
        if action=='show':
            field=args[0].split('=',1)[1];unit=args[-1];timer=unit.endswith('.timer')
            return {
                'FragmentPath':str(self.paths['timer' if timer else 'service']),
                'DropInPaths':'','NeedDaemonReload':'no',
                'Triggers':a.NativeRouteMaintenance.service if timer else '',
                'TriggeredBy':a.NativeRouteMaintenance.timer if not timer else '',
                'Type':'oneshot','User':'bobtv','Group':'bobtv',
                'WorkingDirectory':str(self.roots['website']),
                'ExecStart':'{ argv[]=/opt/bobtv/venv/bin/python /opt/bobtv/site/channel_route_recovery.py --limit 1 ; }',
                'ActiveState':state['timer' if timer else 'service'],
                'UnitFileState':state['enabled']
            }[field]
        self.calls.append((action,*args))
        assert args==(a.NativeRouteMaintenance.timer,),'Only the route timer may be controlled'
        assert action in ('start','stop')
        state['timer']='active' if action=='start' else 'inactive'
        self.file.write_text(json.dumps(state))
        return ''

def native_fixture(tmp_path,active=True):
    live,archive,plan,roots,_=setup(tmp_path)
    protected=tmp_path/'protected';protected.mkdir(mode=0o700)
    worker=tmp_path/'worker.lock';worker.write_bytes(b'');worker.chmod(0o600)
    service=tmp_path/'route.service';service.write_bytes(b'unchanged service')
    timer=tmp_path/'route.timer';timer.write_bytes(b'unchanged timer')
    paths=dict(service=service,timer=timer,worker=worker,protected=protected)
    info=worker.stat()
    policy=dict(serviceSha256=a.digest(service.read_bytes()),timerSha256=a.digest(timer.read_bytes()),
                workerUid=info.st_uid,workerGid=info.st_gid,workerMode=0o600,
                workerDevice=info.st_dev,workerInode=info.st_ino)
    control=FakeSystem(tmp_path,roots,paths,active)
    native=a.NativeRouteMaintenance('a'*40,policy,roots,control=control,paths=paths)
    return live,archive,plan,roots,paths,control,native

@pytest.mark.parametrize('active',[True,False])
def test_native_only_pauses_existing_timer_and_restores_prestate(tmp_path,active):
    live,archive,plan,roots,paths,control,native=native_fixture(tmp_path,active)
    old={k:v.read_bytes() for k,v in paths.items() if k in ('service','timer','worker')}
    a.activate_route_recovery(archive,plan,roots,maintenance=native,
                             verify=lambda:native.verify(plan[NAME]['after']))
    state=json.loads(control.file.read_text())
    assert state['timer']==('active' if active else 'inactive') and state['enabled']=='enabled'
    assert all(paths[k].read_bytes()==v for k,v in old.items())
    assert json.loads(native.state_path.read_text())['phase']=='resumed'
    assert live.read_bytes()==b'new = True\n'
    assert control.calls==([('stop',native.timer),('start',native.timer)] if active else [])

def test_wait_for_inflight_oneshot_without_killing_it(tmp_path):
    live,archive,plan,roots,paths,control,native=native_fixture(tmp_path)
    state=json.loads(control.file.read_text());state['service']='active';control.file.write_text(json.dumps(state))
    ticks=[]
    def finish(_):
        ticks.append(True)
        s=json.loads(control.file.read_text());s['service']='inactive';control.file.write_text(json.dumps(s))
    native.sleep=finish
    a.activate_route_recovery(archive,plan,roots,maintenance=native,verify=lambda:native.verify(plan[NAME]['after']))
    assert ticks and all(call[1]==native.timer for call in control.calls)

@pytest.mark.parametrize('bad',['unit','worker','lock','enabled','timeout'])
def test_native_preflight_and_drain_refuse_without_replacement(tmp_path,bad):
    live,archive,plan,roots,paths,control,native=native_fixture(tmp_path)
    held=None
    if bad=='unit':paths['timer'].write_bytes(b'drift')
    if bad=='worker':
        paths['worker'].rename(tmp_path/'retained-original-worker.lock');paths['worker'].write_bytes(b'');paths['worker'].chmod(0o600)
    if bad=='lock':
        held=paths['worker'].open();fcntl.flock(held,fcntl.LOCK_EX|fcntl.LOCK_NB)
    if bad=='enabled':
        s=json.loads(control.file.read_text());s['enabled']='masked';control.file.write_text(json.dumps(s))
    if bad=='timeout':
        s=json.loads(control.file.read_text());s['service']='active';control.file.write_text(json.dumps(s))
        counter=[0]
        native.clock=lambda:counter[0]
        native.sleep=lambda _:counter.__setitem__(0,counter[0]+100)
    try:
        with pytest.raises((ValueError,TimeoutError,BlockingIOError)):
            a.activate_route_recovery(archive,plan,roots,maintenance=native,verify=lambda:True)
        assert live.read_bytes()==b'old = True\n'
    finally:
        if held:held.close()

@pytest.mark.parametrize('active',[True,False])
def test_native_new_process_crash_recovery_keeps_original_timer_state(tmp_path,active):
    live,archive,plan,roots,paths,control,native=native_fixture(tmp_path,active)
    pid=os.fork()
    if pid==0:
        real=a._route_record
        def abrupt(directory,data,state):
            real(directory,data,state)
            if state=='installed':os._exit(71)
        a._route_record=abrupt
        a.activate_route_recovery(archive,plan,roots,maintenance=native,verify=lambda:True)
        os._exit(72)
    _,status=os.waitpid(pid,0);assert os.waitstatus_to_exitcode(status)==71
    assert live.read_bytes()==b'new = True\n'
    assert json.loads(control.file.read_text())['timer']=='inactive'
    # Fresh interpreter, independent maintenance object, same persisted fake system.
    import subprocess,sys
    script=r"""
import sys,json
from pathlib import Path
sys.path[:0]=[sys.argv[1],sys.argv[2]]
from test_route_recovery_native import FakeSystem,a
root=Path(sys.argv[3]);bundle=json.loads((root/'recovery-input.json').read_text())
roots={k:Path(v) for k,v in bundle['roots'].items()}
paths={k:Path(v) for k,v in bundle['paths'].items()}
control=FakeSystem.__new__(FakeSystem)
control.file=root/'system.json';control.root=root;control.roots=roots;control.paths=paths;control.calls=[]
native=a.NativeRouteMaintenance('a'*40,bundle['policy'],roots,control=control,paths=paths)
assert a.recover_route_recovery(bundle['plan'],roots,maintenance=native,
    verify=lambda:native.verify(bundle['plan'][next(iter(bundle['plan']))]['before'][0]))
print(json.dumps({'pid':__import__('os').getpid(),'state':json.loads(control.file.read_text())}))
"""
    data=dict(plan=plan,policy=native.policy,roots={k:str(v) for k,v in roots.items()},paths={k:str(v) for k,v in paths.items()})
    (tmp_path/'recovery-input.json').write_text(json.dumps(data))
    base=Path(__file__).parents[1]
    r=subprocess.run([sys.executable,'-c',script,str(base/'deploy'),str(base/'tests'),str(tmp_path)],capture_output=True,text=True,timeout=15)
    assert r.returncode==0,r.stderr
    assert json.loads(r.stdout)['state']['timer']==('active' if active else 'inactive')
    assert live.read_bytes()==b'old = True\n'
    (tmp_path/'new-process-receipt.json').write_text(r.stdout)

def test_recover_native_pause_before_byte_journal_exists(tmp_path):
    live,archive,plan,roots,paths,control,native=native_fixture(tmp_path)
    pid=os.fork()
    if pid==0:
        real=native.persist
        def abrupt(state,phase):
            real(state,phase)
            if phase=='paused':os._exit(71)
        native.persist=abrupt
        a.activate_route_recovery(archive,plan,roots,maintenance=native,verify=lambda:True)
        os._exit(72)
    _,status=os.waitpid(pid,0);assert os.waitstatus_to_exitcode(status)==71
    assert live.read_bytes()==b'old = True\n'
    assert json.loads(control.file.read_text())['timer']=='inactive'
    assert a.recover_native_route_recovery(plan,roots,native)
    assert json.loads(control.file.read_text())['timer']=='active'
    assert json.loads(native.state_path.read_text())['phase']=='resumed'
    assert not a.recover_native_route_recovery(plan,roots,native)

def test_new_interval_after_resumed_captures_manual_stop(tmp_path):
    live,archive,plan,roots,paths,control,native=native_fixture(tmp_path)
    with pytest.raises(RuntimeError):
        a.activate_route_recovery(archive,plan,roots,maintenance=native,verify=lambda:False)
    s=json.loads(control.file.read_text());s['timer']='inactive';control.file.write_text(json.dumps(s))
    a.activate_route_recovery(archive,plan,roots,maintenance=native,verify=lambda:True)
    assert json.loads(control.file.read_text())['timer']=='inactive'
    assert json.loads(native.state_path.read_text())['timerActive'] is False

def test_partial_byte_journal_initialization_does_not_block_native_recovery(tmp_path):
    live,archive,plan,roots,paths,control,native=native_fixture(tmp_path)
    pid=os.fork()
    if pid==0:
        real=a._route_record
        def abrupt(directory,data,state):
            if state=='prepared':os._exit(71)
            real(directory,data,state)
        a._route_record=abrupt
        a.activate_route_recovery(archive,plan,roots,maintenance=native,verify=lambda:True)
        os._exit(72)
    _,status=os.waitpid(pid,0);assert os.waitstatus_to_exitcode(status)==71
    assert live.read_bytes()==b'old = True\n'
    assert json.loads(control.file.read_text())['timer']=='inactive'
    assert a.recover_native_route_recovery(plan,roots,native)
    assert json.loads(control.file.read_text())['timer']=='active'
    a.activate_route_recovery(archive,plan,roots,maintenance=native,verify=lambda:native.verify(plan[NAME]['after']))
    assert live.read_bytes()==b'new = True\n'

def test_lost_native_exclusion_cannot_write_rollback_bytes(tmp_path):
    live,archive,plan,roots,paths,control,native=native_fixture(tmp_path)
    def lose():
        paths['worker'].rename(tmp_path/'retained-old.lock')
        paths['worker'].write_bytes(b'');paths['worker'].chmod(0o600)
        return False
    with pytest.raises((ValueError,RuntimeError)):
        a.activate_route_recovery(archive,plan,roots,maintenance=native,verify=lose)
    # Exclusion is unknown. Do not overwrite even with approved old bytes.
    assert live.read_bytes()==b'new = True\n'
    from test_route_recovery_package import journal_record
    assert journal_record(tmp_path)[0]['state']=='recovery_required'

@pytest.mark.parametrize('point',['snapshot_create','record_update'])
def test_interrupted_snapshot_and_record_update_recover(tmp_path,point):
    live,archive,plan,roots,paths,control,native=native_fixture(tmp_path)
    pid=os.fork()
    if pid==0:
        os.umask(0o022)
        phase=[None]
        original_record=a._route_record
        def record(directory,data,state):
            phase[0]=state
            original_record(directory,data,state)
        a._route_record=record
        original_temp=a.tempfile.mkstemp
        def temp(*args,**kwargs):
            result=original_temp(*args,**kwargs)
            if point=='record_update' and phase[0]=='installed':os._exit(71)
            return result
        a.tempfile.mkstemp=temp
        original_open=Path.open
        def opened(path,*args,**kwargs):
            result=original_open(path,*args,**kwargs)
            if point=='snapshot_create' and path.name=='0.before' and path.parent.name.startswith('.initializing-'):
                os._exit(71)
            return result
        Path.open=opened
        original_os_open=os.open
        def low_open(path,*args,**kwargs):
            fd=original_os_open(path,*args,**kwargs)
            p=Path(path)
            if point=='snapshot_create' and p.name=='0.before' and p.parent.name.startswith('.initializing-'):
                os._exit(71)
            return fd
        os.open=low_open
        a.activate_route_recovery(archive,plan,roots,maintenance=native,verify=lambda:True)
        os._exit(72)
    _,status=os.waitpid(pid,0);assert os.waitstatus_to_exitcode(status)==71
    assert json.loads(control.file.read_text())['timer']=='inactive'
    assert a.recover_native_route_recovery(plan,roots,native)
    assert live.read_bytes()==b'old = True\n'
    assert json.loads(control.file.read_text())['timer']=='active'
