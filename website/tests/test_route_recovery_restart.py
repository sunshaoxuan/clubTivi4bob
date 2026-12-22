from test_route_recovery_package import setup,journal_record,NAME,a
import contextlib,os,json,hashlib
import pytest

@contextlib.contextmanager
def guard():yield

def interrupted(tmp_path):
 live,archive,plan,roots,_=setup(tmp_path)
 pid=os.fork()
 if pid==0:
  real=a._route_record
  def record(directory,data,state):
   real(directory,data,state)
   if state=='installed':os._exit(71)
  a._route_record=record
  @contextlib.contextmanager
  def held():
   import fcntl
   with (tmp_path/'same-maintenance.lock').open('a') as lock:
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    yield
  a.activate_route_recovery(archive,plan,roots,maintenance=held,verify=lambda:True)
  os._exit(72)
 _,status=os.waitpid(pid,0);assert os.waitstatus_to_exitcode(status)==71
 return live,archive,plan,roots

def test_unresolved_record_blocks_next_activation(tmp_path):
 live,archive,plan,roots=interrupted(tmp_path)
 with pytest.raises(ValueError,match='unreconciled'):
  a.activate_route_recovery(archive,plan,roots,maintenance=guard,verify=lambda:True)
 assert live.read_bytes()==b'new = True\n'

def test_new_process_recovery_api_exists(tmp_path):
 assert callable(getattr(a,'recover_route_recovery',None))

def test_live_parent_is_synced(tmp_path,monkeypatch):
 live,archive,plan,roots,_=setup(tmp_path)
 parent=live.parent.stat();seen=[]
 original=os.fsync
 def fsync(fd):
  info=os.fstat(fd)
  if (info.st_dev,info.st_ino)==(parent.st_dev,parent.st_ino):seen.append(True)
  original(fd)
 monkeypatch.setattr(os,'fsync',fsync)
 a.activate_route_recovery(archive,plan,roots,maintenance=guard,verify=lambda:True)
 assert seen,'live parent must be fsynced'

def fresh_process(tmp_path,plan,roots):
 import subprocess,sys
 code=r"""
import sys,json,fcntl,contextlib,os
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import activate_approved_backend as a
plan=json.loads(sys.argv[2])
roots={k:Path(v) for k,v in json.loads(sys.argv[3]).items()}
@contextlib.contextmanager
def guard():
 with (roots['website'].parent/'same-maintenance.lock').open('a') as lock:
  fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
  yield
receipt=roots['website'].parent/'last-process.json'
receipt.write_text(json.dumps({'pid':os.getpid(),'stage':'started'}))
result=a.recover_route_recovery(plan,roots,maintenance=guard,verify=lambda:(roots['website']/'channel_route_recovery.py').read_bytes()==b'old = True\n')
receipt.write_text(json.dumps({'pid':os.getpid(),'stage':'complete','recovered':result}))
print(json.dumps({'recovered':result}))
"""
 from pathlib import Path
 result=subprocess.run([sys.executable,'-c',code,str(Path(a.__file__).parent),
                        json.dumps(plan),json.dumps({k:str(v) for k,v in roots.items()})],
                       capture_output=True,text=True,timeout=10)
 saved=json.loads((tmp_path/'last-process.json').read_text())
 saved.update(exit=result.returncode,stdout=result.stdout,stderr=result.stderr)
 (tmp_path/('process-call-'+str(len(list(tmp_path.glob('process-call-*.json'))))+'.json')).write_text(json.dumps(saved))
 assert 'SyntaxError' not in result.stderr,result.stderr
 return result

def test_independent_process_restores_and_replay_is_noop(tmp_path):
 live,archive,plan,roots=interrupted(tmp_path)
 result=fresh_process(tmp_path,plan,roots)
 assert result.returncode==0,result.stderr
 assert json.loads(result.stdout)=={'recovered':True}
 assert live.read_bytes()==b'old = True\n'
 again=fresh_process(tmp_path,plan,roots)
 assert again.returncode==0 and json.loads(again.stdout)=={'recovered':False}

def test_locked_recovery_does_not_write_then_can_retry(tmp_path):
 import fcntl
 live,archive,plan,roots=interrupted(tmp_path)
 with (tmp_path/'same-maintenance.lock').open('a') as lock:
  fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
  assert fresh_process(tmp_path,plan,roots).returncode!=0
  assert live.read_bytes()==b'new = True\n'
 assert fresh_process(tmp_path,plan,roots).returncode==0
 assert live.read_bytes()==b'old = True\n'

@pytest.mark.parametrize('bad',['path','hash','state','mode','symlink','extra','oversize','approval','owner','target'])
def test_bad_recovery_records_never_overwrite(tmp_path,bad):
 live,archive,plan,roots=interrupted(tmp_path)
 data,directory=journal_record(tmp_path)
 if bad=='path':data['entries'][0]['path']=str(tmp_path/'unrelated')
 if bad=='hash':data['entries'][0]['before']='0'*64
 if bad=='state':data['state']='invented';data['events'][-1]='invented'
 if bad=='owner':data['entries'][0]['owner']=[999999,999999]
 record=directory/'record.json'
 record.write_text(json.dumps(data))
 if bad=='mode':record.chmod(0o644)
 if bad=='extra':(directory/'unknown').write_bytes(b'!')
 if bad=='oversize':record.write_bytes(b'x'*65537)
 if bad=='approval':plan[NAME]['after']='0'*64
 if bad=='target':live.write_bytes(b'THIRD PARTY\n')
 if bad=='symlink':
  datafile=directory/'0.before';copy=tmp_path/'other'
  datafile.rename(copy);datafile.symlink_to(copy)
 expected=live.read_bytes()
 assert fresh_process(tmp_path,plan,roots).returncode!=0
 assert live.read_bytes()==expected

def test_untrusted_journal_owner_rejected(tmp_path,monkeypatch):
 live,archive,plan,roots=interrupted(tmp_path)
 uid=os.geteuid()
 monkeypatch.setattr(os,'geteuid',lambda:uid+1)
 with pytest.raises(ValueError,match='unsafe_route_recovery_journal'):
  a.recover_route_recovery(plan,roots,maintenance=guard,verify=lambda:True)
 assert live.read_bytes()==b'new = True\n'
