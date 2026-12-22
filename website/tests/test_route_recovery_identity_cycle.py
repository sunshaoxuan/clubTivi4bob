from test_channel_route_recovery import target, database, server_jobs, recovery, OLD
import pytest, json, hashlib
import copy
import gzip

def publish(directory, payload):
    raw=gzip.compress(json.dumps(payload).encode(),mtime=0)
    root=directory/'channel-catalog'
    manifest=json.loads((root/'manifest.json').read_text())
    manifest['sha256']=hashlib.sha256(raw).hexdigest()
    manifest['compressedBytes']=len(raw)
    (root/'snapshots'/(manifest['sha256']+'.json.gz')).write_bytes(raw)
    (root/'manifest.json').write_text(json.dumps(manifest))

def obsolete(tmp_path,target):
    with database(tmp_path) as c:
        c.execute('UPDATE routes SET failures=2,checked_at=1000 WHERE url=?',(OLD,))
    first=recovery.seed(tmp_path,1000)[0]
    _, a=recovery.catalog(tmp_path)
    b=copy.deepcopy(a);b['channels'][0]['name']='Corrected test service'
    publish(tmp_path,b)
    calls=[]
    result=recovery.run(tmp_path,now=1001,search=lambda *args:calls.append(args),decoder=lambda *_:False)
    assert result['jobs'][0]['id']==first['id']
    assert result['jobs'][0]['state']=='identity_changed'
    assert not calls
    publish(tmp_path,a)
    return first

def test_returning_public_identity_can_requeue_once(tmp_path,target):
    first=obsolete(tmp_path,target)
    revived=recovery.seed(tmp_path,1002)
    assert len(revived)==1
    assert revived[0]['id']==first['id']
    assert revived[0]['attempts']==1
    assert recovery.seed(tmp_path,1003)==[]
    calls=[]
    def searcher(*args):
        calls.append(args)
        return {'candidates':[],'queries':[],'sources':[]}
    # B's queued stale job may precede A; both are processed without real requests.
    recovery.run(tmp_path,now=1004,search=searcher,decoder=lambda *_:False,limit=5)
    assert len(calls)==1

@pytest.mark.parametrize('state',['running','queued'])
def test_lease_and_retry_not_reset(tmp_path,target,state):
    first=obsolete(tmp_path,target)
    with server_jobs.database(tmp_path) as c:
        c.execute("UPDATE jobs SET state=?,next_attempt=9999,updated=1002 WHERE id=?",(state,first['id']))
    assert recovery.seed(tmp_path,1003)==[]
    with server_jobs.database(tmp_path) as c:
        row=c.execute('SELECT * FROM jobs WHERE id=?',(first['id'],)).fetchone()
        assert row['state']==state and row['next_attempt']==9999

@pytest.mark.parametrize('mutation',['blocked','deleted','healthy','removed'])
def test_invalid_or_unfailed_identity_not_revived(tmp_path,target,mutation):
    first=obsolete(tmp_path,target)
    if mutation=='removed':
        _,p=recovery.catalog(tmp_path);p['channels']=[];publish(tmp_path,p)
    else:
        with database(tmp_path) as c:
            if mutation=='healthy':c.execute('UPDATE routes SET failures=0')
            else:c.execute('UPDATE routes SET '+mutation+'=1')
    assert recovery.seed(tmp_path,1002)==[]
    with server_jobs.database(tmp_path) as c:
        assert c.execute('SELECT state FROM jobs WHERE id=?',(first['id'],)).fetchone()[0]=='done'

@pytest.mark.parametrize('result',[
    [{'state':'added','added':1,'nextRetryAt':None}],
    [{'state':'no_candidates','added':0,'nextRetryAt':None}],
    [{'state':'identity_changed','added':1,'nextRetryAt':None}],
    'bad',None,
])
def test_other_terminal_results_remain_terminal(tmp_path,target,result):
    first=obsolete(tmp_path,target)
    with server_jobs.database(tmp_path) as c:
        c.execute('UPDATE jobs SET result=? WHERE id=?',(json.dumps(result),first['id']))
    assert recovery.seed(tmp_path,1002)==[]

def test_revival_keeps_future_retry_floor(tmp_path,target):
    first=obsolete(tmp_path,target)
    with server_jobs.database(tmp_path) as c:
        c.execute('UPDATE jobs SET next_attempt=9999 WHERE id=?',(first['id'],))
    row,=recovery.seed(tmp_path,1002)
    assert row['next_attempt']==9999 and row['attempts']==1
    assert recovery.seed(tmp_path,1003)==[]

def test_expired_failure_does_not_revive(tmp_path,target):
    first=obsolete(tmp_path,target)
    assert recovery.seed(tmp_path,now=4*86400)==[]

def test_concurrent_reseed_has_one_transition_and_one_job(tmp_path,target):
    from concurrent.futures import ThreadPoolExecutor
    first=obsolete(tmp_path,target)
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: recovery.seed(tmp_path,1002),range(2)))
    with server_jobs.database(tmp_path) as c:
        assert c.execute('SELECT COUNT(*) FROM jobs WHERE id=?',(first['id'],)).fetchone()[0]==1
        assert c.execute("SELECT COUNT(*) FROM route_recovery_audit WHERE job_id=? AND event='identity_returned'",(first['id'],)).fetchone()[0]==1
