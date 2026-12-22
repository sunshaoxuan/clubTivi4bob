from test_route_recovery_identity_cycle import obsolete, publish
from test_channel_route_recovery import target, recovery, database, server_jobs, OLD
import sqlite3, copy
from concurrent.futures import ThreadPoolExecutor

def test_failure_recheck_does_not_hold_task_write_lock(tmp_path,target,monkeypatch):
    obsolete(tmp_path,target)
    with server_jobs.database(tmp_path) as c:
        path=c.execute("PRAGMA database_list").fetchone()[2]
    real=recovery.current_failure_evidence
    def checked(*args):
        def writer():
            with sqlite3.connect(path,timeout=.05) as c:c.execute('BEGIN IMMEDIATE')
        with ThreadPoolExecutor(1) as pool:pool.submit(writer).result()
        return real(*args)
    monkeypatch.setattr(recovery,'current_failure_evidence',checked)
    assert len(recovery.seed(tmp_path,1002))==1

def test_competing_revival_does_not_consume_seed_limit(tmp_path,target,monkeypatch):
    obsolete(tmp_path,target)
    _,p=recovery.catalog(tmp_path)
    other=copy.deepcopy(p['channels'][0]);other['id']='second-test-channel';other['name']='Second'
    p['channels'].append(other);publish(tmp_path,p)
    real=recovery.enqueue
    raced=False
    def wrapped(*args,**kw):
        nonlocal raced
        if not raced:
            raced=True
            competitor=dict(kw);competitor.pop('_seed_receipt',None)
            real(*args,**competitor)
        return real(*args,**kw)
    monkeypatch.setattr(recovery,'enqueue',wrapped)
    rows=recovery.seed(tmp_path,1002,limit=1)
    assert len(rows)==1
    import json
    assert json.loads(rows[0]['payload'])['channelId']=='second-test-channel'

def test_identity_change_after_revival_stops_search(tmp_path,target):
    obsolete(tmp_path,target)
    assert recovery.seed(tmp_path,1002)
    _,p=recovery.catalog(tmp_path);p['channels']=[]
    publish(tmp_path,p)
    calls=[]
    out=recovery.run(tmp_path,now=1003,search=lambda *a:calls.append(a),limit=5)
    assert not calls and all(j['state']=='identity_changed' for j in out['jobs'])

def test_health_after_revival_retains_existing_search_semantics(tmp_path,target):
    obsolete(tmp_path,target);assert recovery.seed(tmp_path,1002)
    with database(tmp_path) as c:c.execute('UPDATE routes SET failures=0')
    calls=[]
    def search(*a):
        calls.append(a);return {'queries':[],'sources':[],'candidates':[]}
    recovery.run(tmp_path,now=1003,search=search,decoder=lambda *_:False,limit=5)
    assert len(calls)==1

def test_unrelated_terminal_history_results_not_loaded(tmp_path,target,monkeypatch):
    with database(tmp_path) as c:c.execute('UPDATE routes SET failures=2,checked_at=1000')
    with server_jobs.database(tmp_path) as c:
        c.execute("INSERT INTO jobs(id,kind,payload,state,result,created,updated) VALUES('unrelated','recover','{}','done',?,0,0)",('x'*131072,))
    real=recovery.identity_change_finished
    def inspect(job):
        assert job['id']!='unrelated', 'Do not load unrelated terminal history results'
        return real(job)
    monkeypatch.setattr(recovery,'identity_change_finished',inspect)
    assert len(recovery.seed(tmp_path,1000))==1
