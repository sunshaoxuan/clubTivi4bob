"""Exact guide pair, synthetic units and real isolated subprocess recovery."""
import json
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch
import pytest
import test_subtitle_resource_activation as old
backend = old.backend
FILES = sorted(backend.SUBTITLE_GUIDE_FILES)
PHASES = ['prepared', 'stopped', 'installed_0', 'installed_1', 'verified', 'resumed']

def case(root, pre='active'):
    c = old.case(root, pre)
    for name in FILES:
        (Path(c['roots']['tools/live_subtitles']) / Path(name).name).write_bytes(old.OLD)
    old.archive(c['archive'], dict.fromkeys(FILES, old.NEW))
    c['plan'] = {n:dict(before=[backend.digest(old.OLD)], after=backend.digest(old.NEW)) for n in FILES}
    c['policy'].update(group='subtitle-guide-v1', expiresUtc=int(time.time())+600,
        workflowRunId=12345, archiveSha256=backend.digest(Path(c['archive']).read_bytes()))
    (root/'context.json').write_text(json.dumps(c))
    return c

def assert_old(c):
    for name in FILES:
        p=Path(c['roots']['tools/live_subtitles'])/Path(name).name
        assert p.read_bytes()==old.OLD
        assert p.stat().st_mode & 0o777 == 0o644

@pytest.mark.parametrize('pre',['active','inactive'])
def test_exact_pair_dispatch_and_idempotence(tmp_path,pre):
    c=case(tmp_path,pre); control=old.System(tmp_path)
    def native(archive,plan,roots,commit,policy,**kw):
        assert commit==old.SHA and policy==c['policy']
        return old.runner(tmp_path,c,control).run(archive,**kw)
    with patch.object(backend,'activate_subtitle_resources',side_effect=native):
        assert backend.activate(c['archive'],c['plan'],c['roots'],release_sha=old.SHA,subtitle_policy=c['policy'])
    for name in FILES:
        assert (Path(c['roots']['tools/live_subtitles'])/Path(name).name).read_bytes()==old.NEW
    assert control.state()['active']==pre
    assert old.runner(tmp_path,c,control).load()['schema']==2
    assert old.runner(tmp_path,c,control).run(None,recover=True) is False

@pytest.mark.parametrize('fault',['missing','extra','wrong_before','wrong_after','old_policy','four_policy','expired','workflow','wrong_sha','archive_extra','unit','prestate'])
def test_refuse_before_service_changes(tmp_path,fault):
    c=case(tmp_path);control=old.System(tmp_path)
    if fault=='missing': c['plan'].pop(FILES[-1])
    elif fault=='extra': c['plan']['tools/live_subtitles/client_clock.py']=c['plan'][FILES[0]]
    elif fault=='wrong_before': c['plan'][FILES[0]]['before']=['0'*64]
    elif fault=='wrong_after': c['plan'][FILES[0]]['after']='0'*64
    elif fault=='old_policy':
        for key in ('group','expiresUtc','workflowRunId'): c['policy'].pop(key)
    elif fault=='four_policy': c['policy']['group']='subtitle-local-resources-v1'
    elif fault=='expired': c['policy']['expiresUtc']=1
    elif fault=='workflow': c['policy']['workflowRunId']=0
    elif fault=='wrong_sha': c['policy']['commit']='f'*40
    elif fault=='archive_extra':
        old.archive(c['archive'],{**dict.fromkeys(FILES,old.NEW),'tools/live_subtitles/client_clock.py':old.NEW})
        c['policy']['archiveSha256']=backend.digest(Path(c['archive']).read_bytes())
    elif fault=='unit': Path(c['unit']).write_bytes(b'changed')
    elif fault=='prestate': control.save(dict(active='inactive',startFailures=0))
    with pytest.raises(ValueError):
        if fault=='wrong_sha':
            backend.SubtitleResourceRelease(old.SHA,c['policy'],c['plan'],c['roots'])
        else:
            old.runner(tmp_path,c,control).run(c['archive'])
    assert control.mutations==[]
    assert_old(c)

@pytest.mark.parametrize('pre',['active','inactive'])
@pytest.mark.parametrize('phase',PHASES)
def test_exception_restores_exact_pair_and_state(tmp_path,pre,phase):
    c=case(tmp_path,pre);control=old.System(tmp_path)
    def fail(at):
        if at==phase: raise RuntimeError('synthetic interrupt')
    with pytest.raises(RuntimeError): old.runner(tmp_path,c,control).run(c['archive'],checkpoint=fail)
    assert_old(c);assert control.state()['active']==pre
    assert old.runner(tmp_path,c,control).load()['state']=='rolled_back'

@pytest.mark.parametrize('pre',['active','inactive'])
@pytest.mark.parametrize('phase',PHASES)
def test_sigkill_new_process_recovery(tmp_path,pre,phase):
    c=case(tmp_path,pre)
    result=subprocess.run([sys.executable,old.__file__,'kill',str(tmp_path),phase],capture_output=True)
    assert result.returncode==-signal.SIGKILL,result.stderr.decode()
    for _ in range(2):
        result=subprocess.run([sys.executable,old.__file__,'recover',str(tmp_path)],capture_output=True)
        assert result.returncode==0,result.stderr.decode()
    assert_old(c);assert old.System(tmp_path).state()['active']==pre
