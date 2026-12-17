"""Offline entrypoint tests for an operator handoff, never a production installer."""
import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import pytest
ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('google_release',ROOT/'tools/accounts/prepare_google_release.py')
r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)

@pytest.fixture
def bundle():
    sha='1'*40
    before={n:('old-'+n).encode() for n in r.FILES[:-1]}
    after={n:('new-'+n).encode() for n in r.FILES}
    archive=r.pack(after);recovery=r.pack(before)
    manifest={'source_commit':sha,'archive_sha256':r.digest(archive),'files':{n:r.digest(v) for n,v in after.items()}}
    baseline={'source_commit':sha,'archive_sha256':r.digest(archive),
        'formal_role_receipt':'synthetic-not-a-real-approval','exclusive_maintenance_receipt':'synthetic',
        'secure_recovery_receipt':'synthetic','safe_login_recovery_receipt':'synthetic',
        'consumers':['bobtv.service'],'website_state':{'active':'active','sub':'running'},
        'unit_sha256':'2'*64,'start_path_unchanged':True,'other_consumers_excluded':True,
        'files':{n:{'exists':n in before,'sha256':r.digest(before[n]) if n in before else None,'uid':501,'gid':20,'mode':0o640} for n in r.FILES},
        'public_flag':{'exists':False,'value':None},'recovery_sha256':r.digest(recovery),
        'config_metadata':{'uid':0,'gid':20,'mode':0o640}}
    return manifest,archive,baseline,recovery,before,after

@pytest.mark.parametrize('active',[True,False])
def test_handoff_restores_exact_original_state_and_old_bytes_without_granting_approval(bundle,active):
    m,a,b,recovery,before,after=bundle
    if not active:b['website_state']={'active':'inactive','sub':'dead'}
    plan=r.preflight(m,a,b,recovery)
    assert plan['service_restore']==b['website_state'] and not plan['production_approved'] and not plan['production_modified']
    # Rehearse an interrupted group using both verified archives in memory.
    old=r.unpack(recovery,set(before));new=r.unpack(a,r.FILES)
    for interrupted_at in range(len(r.FILES)+1):
        state=dict(old)
        for name in r.FILES[:interrupted_at]:state[name]=new[name]
        for name,info in plan['recovery'].items():
            if info['exists']:state[name]=old[name]
            else:state.pop(name,None)
        assert state==before
        assert all(plan['recovery'][n]['mode']==0o640 for n in r.FILES)
    assert plan['public_flag_restore']=={'exists':False,'value':None}

@pytest.mark.parametrize('key',['source_commit','archive_sha256','formal_role_receipt','exclusive_maintenance_receipt',
    'secure_recovery_receipt','safe_login_recovery_receipt','consumers','website_state','unit_sha256',
    'start_path_unchanged','other_consumers_excluded','files','public_flag','recovery_sha256','config_metadata'])
def test_any_missing_prerequisite_refuses(bundle,key):
    m,a,b,recovery,_,_=bundle;b.pop(key)
    with pytest.raises(ValueError):r.preflight(m,a,b,recovery)

@pytest.mark.parametrize('change',['wrong_sha','extra_service','transition','unknown_file','wrong_old_hash','extra_file','wrong_flag','wrong_mode','wrong_recovery'])
def test_conflicting_or_unknown_evidence_refuses(bundle,change):
    m,a,b,recovery,_,_=bundle
    if change=='wrong_sha':b['source_commit']='9'*40
    if change=='extra_service':b['consumers'].append('bobtv-client-subtitles.service')
    if change=='transition':b['website_state']['sub']='start'
    if change=='unknown_file':b['files'][r.FILES[0]]['exists']=None
    if change=='wrong_old_hash':b['files'][r.FILES[0]]['sha256']='0'*64
    if change=='extra_file':b['files']['website/app.py']={}
    if change=='wrong_flag':b['public_flag']={'exists':True,'value':None}
    if change=='wrong_mode':b['files'][r.FILES[0]]['mode']=0o4755
    if change=='wrong_recovery':recovery=r.pack({r.FILES[0]:b'wrong'})
    with pytest.raises(ValueError):r.preflight(m,a,b,recovery)


def test_cli_refuses_missing_evidence_without_paths_or_secret_exception(tmp_path):
    private=tmp_path/'FAKE-CREDENTIAL-secret-value'
    result=subprocess.run([sys.executable,str(ROOT/'tools/accounts/prepare_google_release.py'),'preflight','--directory',str(private)],capture_output=True,text=True)
    assert result.returncode==2 and result.stderr==''
    assert 'secret-value' not in result.stdout and str(tmp_path) not in result.stdout
    assert json.loads(result.stdout)['production_modified'] is False


def test_real_build_cli_binds_exact_git_files_and_does_not_overwrite(tmp_path):
    repo=tmp_path/'repo';repo.mkdir()
    subprocess.run(['git','init','-q',str(repo)],check=True)
    for n in r.FILES:
        p=repo/n;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('synthetic '+n)
    subprocess.run(['git','-C',str(repo),'add','.'],check=True)
    subprocess.run(['git','-C',str(repo),'-c','user.name=QA','-c','user.email=qa@example.invalid','commit','-qm','synthetic'],check=True)
    sha=subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip()
    out=tmp_path/'handoff'
    cmd=[sys.executable,str(ROOT/'tools/accounts/prepare_google_release.py'),'build','--repo',str(repo),'--commit',sha,'--directory',str(out)]
    result=subprocess.run(cmd,capture_output=True,text=True)
    assert result.returncode==0,result.stdout
    manifest=json.loads((out/'manifest.json').read_text())
    files=r.unpack((out/'candidate.tar.gz').read_bytes(),r.FILES)
    assert manifest['source_commit']==sha and set(files)==set(r.FILES)
    assert all(files[n]==(repo/n).read_bytes() for n in r.FILES)
    assert not manifest['production_approved']
    assert subprocess.run(cmd,capture_output=True).returncode==2


@pytest.mark.parametrize('target',['file','flag','config'])
def test_nonwhitelisted_metadata_cannot_be_echoed(bundle,target):
    m,a,b,recovery,_,_=bundle
    data=b['files'][r.FILES[0]] if target=='file' else b['public_flag'] if target=='flag' else b['config_metadata']
    data['FAKE-secret-token']='fake-secret-value'
    with pytest.raises(ValueError):r.preflight(m,a,b,recovery)
