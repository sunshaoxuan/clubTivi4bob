import sys,io,tarfile,contextlib,fcntl,os
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).parents[1]/'deploy'))
import activate_approved_backend as a
import package_route_recovery as pack
NAME='website/channel_route_recovery.py'
def setup(tmp_path):
 site=tmp_path/'site';site.mkdir();sub=tmp_path/'sub';sub.mkdir()
 old=b'old = True\n';new=b'new = True\n'
 live=site/'channel_route_recovery.py';live.write_bytes(old);live.chmod(0o640)
 archive=tmp_path/'pkg.tar.gz'
 def bundle(items):
  with tarfile.open(archive,'w:gz') as t:
   for n,b in items:
    m=tarfile.TarInfo(n);m.size=len(b);t.addfile(m,io.BytesIO(b))
 bundle([(NAME,new)])
 return live,archive,{NAME:dict(before=[a.digest(old)],after=a.digest(new))},{'website':site,'tools/live_subtitles':sub},bundle
def test_real_source_package_and_invalid_commit(tmp_path):
 commit=pack.git('rev-parse','HEAD').decode().strip()
 baseline={NAME:'1'*64}
 out=tmp_path/'stage'
 hashes=pack.package(commit,out,baseline)
 assert set(hashes)=={NAME}
 assert (out/'source-commit').read_text().strip()==commit
 assert a.read_candidate(out/'backend.tar.gz',{NAME})[NAME]==pack.git('show',commit+':'+NAME)
 with pytest.raises(ValueError):pack.package('0'*40,tmp_path/'wrong',baseline)
 with pytest.raises(ValueError):pack.package(commit,tmp_path/'extra',{**baseline,'other':'1'*64})
 with pytest.raises(ValueError):pack.package(commit,tmp_path/'missing',{})
@pytest.mark.parametrize('bad',['extra','missing','before','after','unapproved','group'])
def test_reject(tmp_path,bad):
 live,archive,plan,roots,bundle=setup(tmp_path)
 if bad=='extra':bundle([(NAME,b'new = True\n'),('website/epg_store.py',b'X=0')])
 if bad=='missing':bundle([])
 if bad=='before':plan[NAME]['before']=['0'*64]
 if bad=='after':plan[NAME]['after']='0'*64
 if bad=='unapproved':plan={}
 if bad=='group':plan['website/epg_store.py']=dict(before=['0'*64],after='0'*64)
 with pytest.raises(ValueError):a.prepare(archive,plan,roots)
 assert live.read_bytes()==b'old = True\n'
@pytest.mark.parametrize('active',[True,False])
@pytest.mark.parametrize('failure',[False,True])
def test_restore_prestate_and_rollback(tmp_path,active,failure):
 live,archive,plan,roots,_=setup(tmp_path)
 state={'timer':active}
 @contextlib.contextmanager
 def maintenance():
  prior=state['timer'];state['timer']=False
  try:yield
  finally:state['timer']=prior
 if failure:
  with pytest.raises(RuntimeError):a.activate_route_recovery(archive,plan,roots,maintenance=maintenance,verify=lambda:False)
 else:a.activate_route_recovery(archive,plan,roots,maintenance=maintenance,verify=lambda:True)
 assert state['timer']==active and live.stat().st_mode&0o777==0o640
 assert live.read_bytes()==(b'old = True\n' if failure else b'new = True\n')
@pytest.mark.parametrize('blocked',['inflight','locked','unknown'])
def test_isolation_refusal_leaves_bytes(tmp_path,blocked):
 live,archive,plan,roots,_=setup(tmp_path)
 lock=tmp_path/'worker.lock'
 with lock.open('w') as held:
  fcntl.flock(held,fcntl.LOCK_EX)
  @contextlib.contextmanager
  def maintenance():
   if blocked=='inflight':raise RuntimeError('inflight')
   if blocked=='unknown':raise RuntimeError('unknown_prestate')
   with lock.open() as other:
    fcntl.flock(other,fcntl.LOCK_EX|fcntl.LOCK_NB)
    yield
  with pytest.raises((RuntimeError,BlockingIOError)):
   a.activate_route_recovery(archive,plan,roots,maintenance=maintenance,verify=lambda:True)
 assert live.read_bytes()==b'old = True\n'
def test_native_activation_remains_closed(tmp_path):
 live,archive,plan,roots,_=setup(tmp_path)
 with pytest.raises(ValueError,match='native_maintenance_adapter'):a.activate(archive,plan,roots)
 with pytest.raises(ValueError,match='explicit_recovery_plan'):a.activate(archive,plan,roots,recover=True)
 assert live.read_bytes()==b'old = True\n'
def test_default_scope_and_legacy_sets_retained():
 assert 'channel_route_recovery.py' not in a.SITE
 assert 'bobtv-route-recovery' not in a.JOBS
 workflow=(Path(__file__).parents[2]/'.github/workflows/resource-lifecycle-backend.yml').read_text()
 assert 'default: all' in workflow and 'environment: bobtv-production' in workflow

def journal_record(tmp_path):
 import json
 records=list((tmp_path/'.route-recovery-release').glob('*/record.json'))
 assert len(records)==1
 return json.loads(records[0].read_text()),records[0].parent

@pytest.mark.parametrize('second',['ok','denied','changed'])
def test_exit_failure_reacquires_before_rollback(tmp_path,second):
 live,archive,plan,roots,_=setup(tmp_path)
 entries=0;held=False
 @contextlib.contextmanager
 def maintenance():
  nonlocal entries,held
  entries+=1
  if entries==2 and second=='denied':raise RuntimeError('new guard denied')
  assert not held;held=True
  if entries==2 and second=='changed':live.write_bytes(b'OTHER=3\n')
  try:yield
  finally:
   held=False
   if entries==1:raise RuntimeError('first exit failed')
 original=a.replace
 def replace_checked(*args):
  assert held,'Never restore bytes after exclusion is lost'
  return original(*args)
 from unittest.mock import patch
 with patch.object(a,'replace',replace_checked):
  with pytest.raises(RuntimeError,match='first exit failed'):
   a.activate_route_recovery(archive,plan,roots,maintenance=maintenance,verify=lambda:True)
 record,directory=journal_record(tmp_path)
 assert record['state']==('rolled_back' if second=='ok' else 'recovery_required')
 assert live.read_bytes()=={'ok':b'old = True\n','denied':b'new = True\n','changed':b'OTHER=3\n'}[second]
 assert (directory/'0.before').read_bytes()==b'old = True\n'
 assert (directory/'0.after').read_bytes()==b'new = True\n'

@pytest.mark.parametrize('phase,expected',[
 ('replace_before_record',b'new = True\n'),
 ('prepared',b'old = True\n'),('installed',b'new = True\n'),
 ('verified',b'new = True\n'),('recovery_needed',b'new = True\n'),
 ('rolled_back_in_guard',b'old = True\n')])
def test_real_child_termination_keeps_durable_recovery_evidence(tmp_path,phase,expected):
 if not hasattr(os,'fork'):pytest.skip('POSIX local crash fixture')
 live,archive,plan,roots,_=setup(tmp_path)
 pid=os.fork()
 if pid==0:
  real=a._route_record
  def record(directory,data,state):
   real(directory,data,state)
   if state==phase:os._exit(71)
  a._route_record=record
  if phase=='replace_before_record':
   replace=a.replace
   def abrupt(*args):
    replace(*args)
    os._exit(71)
   a.replace=abrupt
  @contextlib.contextmanager
  def maintenance():
   with (tmp_path/'fixture.lock').open('a') as lock:
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    try:yield
    finally:
     if phase=='recovery_needed':raise RuntimeError('synthetic exit')
  try:a.activate_route_recovery(archive,plan,roots,maintenance=maintenance,verify=lambda:phase!='rolled_back_in_guard')
  except BaseException:os._exit(72)
  os._exit(73)
 _,status=os.waitpid(pid,0)
 assert os.waitstatus_to_exitcode(status)==71
 data,directory=journal_record(tmp_path)
 assert data['state']==('prepared' if phase=='replace_before_record' else phase)
 assert data['events'][-1]==data['state']
 assert live.read_bytes()==expected
 assert a.digest((directory/'0.before').read_bytes())==data['entries'][0]['before']
 assert a.digest((directory/'0.after').read_bytes())==data['entries'][0]['after']
 with (tmp_path/'fixture.lock').open('a') as lock:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
