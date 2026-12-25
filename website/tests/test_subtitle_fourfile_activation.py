"""Four-file candidate only. All units and files are temporary synthetic fixtures."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from unittest.mock import patch
import pytest
import test_subtitle_resource_activation as old

backend = old.backend
FILES = sorted(backend.SUBTITLE_LOCAL_RESOURCE_FILES)
PHASES = ['prepared','stopped',*[f'installed_{i}' for i in range(4)],'verified','resumed']
HISTORICAL = Path(__file__).parents[2]/'historical/website/tests/test_subtitle_resource_activation.py'

def case(root, pre='active', context=None):
    context = context or old.case(root, pre)
    for name in FILES:
        path=Path(context['roots']['tools/live_subtitles'])/Path(name).name
        if not path.exists():path.write_bytes(old.OLD)
    old.archive(context['archive'],dict.fromkeys(FILES,old.NEW))
    context['plan']={name:dict(before=[backend.digest(old.OLD)],after=backend.digest(old.NEW)) for name in FILES}
    context['policy'].update(group='subtitle-local-resources-v1',expiresUtc=int(time.time())+600,
        workflowRunId=12345,archiveSha256=backend.digest(Path(context['archive']).read_bytes()))
    (Path(root)/'context.json').write_text(json.dumps(context))
    return context

def assert_files(context, data):
    for name in FILES:
        p=Path(context['roots']['tools/live_subtitles'])/Path(name).name
        assert p.read_bytes()==data
        assert p.stat().st_mode & 0o777 == 0o644
        assert p.stat().st_uid==os.geteuid()

@pytest.mark.parametrize('pre',['active','inactive'])
def test_dispatch_exact_four_group_and_idempotent_recovery(tmp_path,pre):
    c=case(tmp_path,pre); control=old.System(tmp_path)
    def native(archive,plan,roots,commit,policy,**kw):
        assert commit==c['policy']['commit'] and policy==c['policy']
        return old.runner(tmp_path,c,control).run(archive,**kw)
    with patch.object(backend,'activate_subtitle_resources',side_effect=native):
        assert backend.activate(c['archive'],c['plan'],c['roots'],
            release_sha=c['policy']['commit'],subtitle_policy=c['policy'])
    assert_files(c,old.NEW);assert control.state()['active']==pre
    assert old.runner(tmp_path,c,control).load()['schema']==2
    assert old.runner(tmp_path,c,control).run(None,recover=True) is False

@pytest.mark.parametrize('fault',['plan_missing','plan_extra','archive_missing','archive_extra','before','after',
    'archive_hash','sha','old_approval','unknown_group','expired','workflow','unit','exec','dropin','trigger','prestate','no_policy'])
def test_invalid_batch_refuses_without_control_mutations(tmp_path,fault):
    c=case(tmp_path);control=old.System(tmp_path)
    if fault=='plan_missing':c['plan'].pop(FILES[-1])
    elif fault=='plan_extra':c['plan']['website/epg_store.py']=next(iter(c['plan'].values()))
    elif fault in ('archive_missing','archive_extra'):
        content=dict.fromkeys(FILES,old.NEW)
        if fault=='archive_missing':content.pop(FILES[-1])
        else:content['website/epg_store.py']=old.NEW
        old.archive(c['archive'],content)
        c['policy']['archiveSha256']=backend.digest(Path(c['archive']).read_bytes())
    elif fault in ('before','after'):
        c['plan'][FILES[0]][fault]=['0'*64] if fault=='before' else '0'*64
    elif fault=='archive_hash':c['policy']['archiveSha256']='0'*64
    elif fault=='sha':c['policy']['commit']='f'*40
    elif fault=='old_approval':
        for k in ('group','expiresUtc','workflowRunId'):c['policy'].pop(k)
    elif fault=='unknown_group':c['policy']['group']='all'
    elif fault=='expired':c['policy']['expiresUtc']=1
    elif fault=='workflow':c['policy']['workflowRunId']=0
    elif fault=='unit':Path(c['unit']).write_bytes(b'changed')
    elif fault=='exec':control.overrides['ExecStart']='unknown'
    elif fault=='dropin':control.overrides['DropInPaths']='/unapproved.conf'
    elif fault=='trigger':control.overrides['TriggeredBy']='unapproved.timer'
    elif fault=='prestate':control.save(dict(active='inactive',startFailures=0))
    with pytest.raises((ValueError,TypeError)):
        if fault=='no_policy':
            backend.activate(c['archive'],c['plan'],c['roots'],release_sha=old.SHA)
        elif fault=='sha':
            backend.SubtitleResourceRelease(old.SHA,c['policy'],c['plan'],c['roots'])
        else:old.runner(tmp_path,c,control).run(c['archive'])
    assert control.mutations==[];assert_files(c,old.OLD)

@pytest.mark.parametrize('pre',['active','inactive'])
@pytest.mark.parametrize('phase',PHASES)
def test_each_exception_rolls_back_four_files_and_prestate(tmp_path,pre,phase):
    c=case(tmp_path,pre);control=old.System(tmp_path);release=old.runner(tmp_path,c,control)
    def fail(at):
        if at==phase:raise RuntimeError('synthetic interrupt')
    with pytest.raises(RuntimeError,match='synthetic interrupt'):release.run(c['archive'],checkpoint=fail)
    assert_files(c,old.OLD);assert control.state()['active']==pre
    assert release.load()['state']=='rolled_back'

@pytest.mark.parametrize('pre',['active','inactive'])
@pytest.mark.parametrize('phase',PHASES)
def test_sigkill_new_process_recovers_each_four_file_checkpoint(tmp_path,pre,phase):
    c=case(tmp_path,pre)
    killed=subprocess.run([sys.executable,old.__file__,'kill',str(tmp_path),phase],capture_output=True)
    assert killed.returncode==-signal.SIGKILL,killed.stderr.decode()
    for _ in range(2):
        recovered=subprocess.run([sys.executable,old.__file__,'recover',str(tmp_path)],capture_output=True)
        assert recovered.returncode==0,recovered.stderr.decode()
    assert_files(c,old.OLD);assert old.System(tmp_path).state()['active']==pre

@pytest.mark.parametrize('fault',['write_0','write_1','write_2','write_3','journal_update','journal_empty'])
def test_kill_before_journal_update_and_new_process_recovery(tmp_path,fault):
    c=case(tmp_path)
    killed=subprocess.run([sys.executable,old.__file__,'writekill',str(tmp_path),fault],capture_output=True)
    assert killed.returncode==-signal.SIGKILL,killed.stderr.decode()
    recovered=subprocess.run([sys.executable,old.__file__,'recover',str(tmp_path)],capture_output=True)
    assert recovered.returncode==0,recovered.stderr.decode();assert_files(c,old.OLD)

def test_actual_old_validator_journal_remains_readable_before_new_group(tmp_path):
    c=old.case(tmp_path)
    killed=subprocess.run([sys.executable,str(HISTORICAL),'kill',str(tmp_path),'installed_0'],capture_output=True)
    assert killed.returncode==-signal.SIGKILL,killed.stderr.decode()
    release=old.runner(tmp_path,c);assert release.load()['schema']==1
    assert release.run(None,recover=True);old.assert_files(c,old.OLD)
    old_record=(release.directory/'record.json').read_bytes()
    c['policy']['commit']='b'*40;c=case(tmp_path,context=c)
    assert old.runner(tmp_path,c).run(c['archive'])
    assert (release.directory/'record.json').read_bytes()==old_record
    assert_files(c,old.NEW)

@pytest.mark.parametrize('expire_at',['prepared','installed_0','verified','resumed'])
def test_expiry_after_first_write_restores_and_expired_forward_cannot_resume(tmp_path,expire_at):
    c=case(tmp_path);release=old.runner(tmp_path,c);control=release.control
    now=[c['policy']['expiresUtc']-1]
    def expire(phase):
        if phase==expire_at:now[0]+=2
    with patch.object(backend.time,'time',side_effect=lambda:now[0]):
        with pytest.raises(ValueError,match='approval_expired'):release.run(c['archive'],checkpoint=expire)
        assert release.run(None,recover=True) is False
    assert_files(c,old.OLD);assert control.state()['active']=='active'

def test_new_validator_two_file_journal_can_recover_with_actual_old_reader(tmp_path):
    c=old.case(tmp_path)
    killed=subprocess.run([sys.executable,old.__file__,'kill',str(tmp_path),'installed_0'],capture_output=True)
    assert killed.returncode==-signal.SIGKILL
    recovered=subprocess.run([sys.executable,str(HISTORICAL),'recover',str(tmp_path)],capture_output=True)
    assert recovered.returncode==0,recovered.stderr.decode()
    old.assert_files(c,old.OLD)

def test_actual_old_reader_refuses_new_four_group_without_overwriting(tmp_path):
    c=case(tmp_path)
    killed=subprocess.run([sys.executable,old.__file__,'kill',str(tmp_path),'installed_2'],capture_output=True)
    assert killed.returncode==-signal.SIGKILL
    root=Path(c['roots']['tools/live_subtitles'])
    before={name:(root/Path(name).name).read_bytes() for name in FILES}
    refused=subprocess.run([sys.executable,str(HISTORICAL),'recover',str(tmp_path)],capture_output=True)
    assert refused.returncode!=0
    assert b'exact_subtitle_policy_required' in refused.stderr
    assert {name:(root/Path(name).name).read_bytes() for name in FILES}==before
    assert old.runner(tmp_path,c).run(None,recover=True)
    assert_files(c,old.OLD)

def test_bad_health_rolls_back_and_unknown_journal_blocks_new_sha(tmp_path):
    c=case(tmp_path);control=old.System(tmp_path);control.bad_new_health=True
    release=old.runner(tmp_path,c,control)
    with pytest.raises(RuntimeError,match='health_not_restored'):release.run(c['archive'])
    assert_files(c,old.OLD)
    record=json.loads((release.directory/'record.json').read_text());record['state']='unknown'
    (release.directory/'record.json').write_text(json.dumps(record))
    c['policy']['commit']='c'*40
    with pytest.raises(ValueError):old.runner(tmp_path,c,control).run(c['archive'])

def test_unfinished_four_file_journal_blocks_legacy_two_file_forward(tmp_path):
    c=case(tmp_path)
    killed=subprocess.run([sys.executable,old.__file__,'kill',str(tmp_path),'installed_1'],capture_output=True)
    assert killed.returncode==-signal.SIGKILL
    control=old.System(tmp_path);root=Path(c['roots']['tools/live_subtitles'])
    before={name:(root/Path(name).name).read_bytes() for name in FILES}
    legacy={**c,'plan':{name:c['plan'][name] for name in old.FILES},
            'policy':{k:v for k,v in c['policy'].items() if k not in ('group','expiresUtc','workflowRunId')}}
    legacy['policy']['commit']='d'*40
    with pytest.raises(ValueError,match='unreconciled'):
        old.runner(tmp_path,legacy,control).run(c['archive'])
    assert control.mutations==[]
    assert {name:(root/Path(name).name).read_bytes() for name in FILES}==before
    assert old.runner(tmp_path,c).run(None,recover=True)
    assert_files(c,old.OLD)
