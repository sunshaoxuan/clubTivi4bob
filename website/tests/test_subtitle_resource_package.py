"""Pure synthetic packager, receiver and workflow gates; no Git writes or network."""
import ast
import hashlib
import io
import json
from pathlib import Path
import re
import runpy
import sys
import tarfile
from unittest.mock import patch
import pytest
sys.path.insert(0,str(Path(__file__).parents[1]/'deploy'))
import package_subtitle_resources as pack
import receive_resource_lifecycle as receiver
import activate_approved_backend as backend

SHA='a'*40
SOURCE={n:('SYNTHETIC '+n+'\n').encode() for n in pack.FILES}
OLD=b'synthetic previous bytes\n'
def tar(items):
    out=io.BytesIO()
    with tarfile.open(fileobj=out,mode='w:gz') as archive:
        for name,raw,kind in items:
            member=tarfile.TarInfo(name);member.size=len(raw);member.type=kind
            archive.addfile(member,io.BytesIO(raw))
    return out.getvalue()
def fake_git(*args,**kwargs):
    args=tuple(args[0][1:]) if len(args)==1 and isinstance(args[0],list) else tuple(args)
    if args==('rev-parse','HEAD'):return (SHA+'\n').encode()
    if args[0]=='show':
        assert args[1].startswith(SHA+':')
        return SOURCE[args[1][41:]]
    assert args==('archive','--format=tar.gz',SHA,'--',*pack.FILES)
    return tar([(n,SOURCE[n],tarfile.REGTYPE) for n in pack.FILES])
@pytest.fixture
def data(monkeypatch):
    monkeypatch.setattr(pack,'git',fake_git)
    before={n:hashlib.sha256(OLD).hexdigest() for n in pack.FILES}
    approval=dict(schemaVersion=1,purpose='offline-review',scope=pack.SCOPE,sourceCommit=SHA,
        expiresUtc=4102444800,files={n:dict(before=[before[n]],after=hashlib.sha256(SOURCE[n]).hexdigest())
                                   for n in pack.FILES})
    return before,approval
def build(tmp_path,data):
    return pack.package(SHA,tmp_path/'out',*data,scope=pack.SCOPE)
def outer(out,marker=False):
    import gzip
    names=list(receiver.ENVELOPE)+( ['REVIEW-ONLY.json'] if marker else [])
    return io.BytesIO(gzip.decompress(tar([(n,(out/n).read_bytes(),tarfile.REGTYPE) for n in names])))

def test_exact_four_source_bytes_envelope_hashes_and_review_marker(tmp_path,data):
    hashes=build(tmp_path,data);out=tmp_path/'out'
    assert set(hashes)==set(pack.FILES)
    with tarfile.open(out/'backend.tar.gz') as archive:
        assert sorted(archive.getnames())==sorted(pack.FILES)
        for m in archive:assert archive.extractfile(m).read()==SOURCE[m.name]
    for name,digest in receiver.checksums(out/'SHA256SUMS',receiver.ENVELOPE-{'SHA256SUMS'}).items():
        assert receiver.sha256(out/name)==digest
    assert json.loads((out/'PRODUCTION-BASELINE.json').read_text())==data[0]
    assert (out/'source-commit').read_text()==SHA+'\n'
    marker=json.loads((out/'REVIEW-ONLY.json').read_text())
    assert not marker['stageEnabled'] and not marker['activationEnabled'] and not marker['productionApproved']

@pytest.mark.parametrize('fault',['missing','extra','old_pair','bad_baseline','drift','wrong_commit',
    'expired','scope','unknown_scope','bad_after','missing_approval','missing_source'])
def test_bad_inputs_refuse_before_output(tmp_path,data,monkeypatch,fault):
    before,approval=data;commit=SHA;scope=pack.SCOPE
    if fault=='missing':before.pop(pack.FILES[-1])
    elif fault=='extra':before['website/epg_store.py']='1'*64
    elif fault=='old_pair':
        approval['files']={n:v for n,v in approval['files'].items() if n in backend.SUBTITLE_RESOURCE_FILES}
    elif fault=='bad_baseline':before[pack.FILES[0]]=None
    elif fault=='drift':before[pack.FILES[0]]='b'*64
    elif fault=='wrong_commit':commit='b'*40
    elif fault=='expired':approval['expiresUtc']=1
    elif fault=='scope':approval['scope']='all'
    elif fault=='unknown_scope':scope='unknown'
    elif fault=='bad_after':approval['files'][pack.FILES[0]]['after']='0'*64
    elif fault=='missing_approval':approval={}
    else:
        def missing(*args):
            if args[0]=='show':raise ValueError('missing synthetic source')
            return fake_git(*args)
        monkeypatch.setattr(pack,'git',missing)
    with pytest.raises((ValueError,AssertionError)):
        pack.package(commit,tmp_path/'out',before,approval,scope=scope)
    assert not (tmp_path/'out').exists()

@pytest.mark.parametrize('fault',['missing','extra','duplicate','wrong_bytes','link'])
def test_archive_members_and_source_refuse(tmp_path,data,monkeypatch,fault):
    entries=[(n,SOURCE[n],tarfile.REGTYPE) for n in pack.FILES]
    if fault=='missing':entries.pop()
    elif fault=='extra':entries.append(('website/epg_store.py',b'X',tarfile.REGTYPE))
    elif fault=='duplicate':entries.append(entries[0])
    elif fault=='wrong_bytes':entries[0]=(entries[0][0],b'WRONG',tarfile.REGTYPE)
    else:entries[0]=(entries[0][0],b'',tarfile.SYMTYPE)
    def git(*args):return tar(entries) if args[0]=='archive' else fake_git(*args)
    monkeypatch.setattr(pack,'git',git)
    with pytest.raises(ValueError):build(tmp_path,data)
    assert not (tmp_path/'out').exists()

def test_actual_cli_with_synthetic_git_fixture(tmp_path):
    argv=[str(Path(pack.__file__)),SHA,str(tmp_path/'cli'),'--scope',pack.SCOPE,'--ci-fixture']
    with patch.object(sys,'argv',argv),patch.object(pack.subprocess,'check_output',side_effect=fake_git):
        runpy.run_path(str(Path(pack.__file__)),run_name='__main__')
    marker=json.loads((tmp_path/'cli/REVIEW-ONLY.json').read_text())
    assert marker['baselineKind']=='unverified-review-input'
    assert marker['approval']['sourceCommit']==SHA
    assert set(marker['approval']['files'])==set(pack.FILES)

def test_file_input_cli_uses_exact_review_inputs(tmp_path,data):
    before,approval=data
    (tmp_path/'baseline.json').write_text(json.dumps(before))
    (tmp_path/'approval.json').write_text(json.dumps(approval))
    argv=[pack.__file__,SHA,str(tmp_path/'manual'),'--scope',pack.SCOPE,
          '--baseline',str(tmp_path/'baseline.json'),'--approval',str(tmp_path/'approval.json')]
    with patch.object(sys,'argv',argv),patch.object(pack.subprocess,'check_output',side_effect=fake_git):
        runpy.run_path(pack.__file__,run_name='__main__')
    assert (tmp_path/'manual/backend.tar.gz').exists()
    assert not json.loads((tmp_path/'manual/REVIEW-ONLY.json').read_text())['activationEnabled']

@pytest.mark.parametrize('kind',['route','epg'])
def test_existing_special_packagers_keep_their_exact_synthetic_sets(tmp_path,kind):
    import package_route_recovery as route
    import package_epg_followup as epg
    module=route if kind=='route' else epg
    files=sorted(backend.ROUTE_RECOVERY_FILES if kind=='route' else backend.EPG_FOLLOWUP_FILES)
    blobs={n:('synthetic existing '+n).encode() for n in files}
    def git(*args):
        if args==('rev-parse','HEAD'):return (SHA+'\n').encode()
        if args[0]=='show':return blobs[args[1][41:]]
        assert args==('archive','--format=tar.gz',SHA,'--',*files)
        return tar([(n,blobs[n],tarfile.REGTYPE) for n in files])
    with patch.object(module,'git',side_effect=git):
        hashes=module.package(SHA,tmp_path/'old-scope',{n:'1'*64 for n in files})
    assert set(hashes)==set(files)
    assert backend.SUBTITLE_RESOURCE_FILES==frozenset({
        'tools/live_subtitles/client_clock.py','tools/live_subtitles/subtitle_cache.py'})

@pytest.mark.parametrize('args',[[],['--scope','unknown'],['--scope',pack.SCOPE],
    ['--scope',pack.SCOPE,'--ci-fixture','--baseline','untrusted']])
def test_cli_implicit_or_unknown_scope_and_mixed_inputs_refuse(tmp_path,args):
    with patch.object(sys,'argv',[pack.__file__,SHA,str(tmp_path/'out'),*args]),pytest.raises(SystemExit):
        pack.main()
    assert not (tmp_path/'out').exists()

def test_receiver_keeps_live_baseline_and_old_activation_gates(tmp_path,data):
    import importlib.util
    import prepare_subtitle_history as history
    old_path=history.ROOT/'historical/website/deploy/activate_approved_backend.py'
    assert hashlib.sha256(old_path.read_bytes()).hexdigest()==history.FILES['website/deploy/activate_approved_backend.py']
    spec=importlib.util.spec_from_file_location('_pinned_old_subtitle_gate',old_path)
    old_backend=importlib.util.module_from_spec(spec)
    sys.modules[spec.name]=old_backend
    spec.loader.exec_module(old_backend)
    build(tmp_path,data);out=tmp_path/'out'
    site=tmp_path/'site';site.mkdir();sub=tmp_path/'sub';sub.mkdir()
    for n in pack.FILES:(sub/Path(n).name).write_bytes(OLD)
    roots={'website':site,'tools/live_subtitles':sub}
    with patch.object(receiver.subprocess,'run') as activate,pytest.raises(ValueError,match='invalid_release_envelope'):
        receiver.receive(outer(out,marker=True),SHA,roots,tmp_path/'lock',Path('/not-executed'))
    activate.assert_not_called()
    (sub/Path(pack.FILES[0]).name).write_bytes(b'DRIFT')
    with patch.object(receiver.subprocess,'run') as activate,pytest.raises(ValueError,match='production_baseline_mismatch'):
        receiver.receive(outer(out),SHA,roots,tmp_path/'lock',Path('/not-executed'))
    activate.assert_not_called()
    (sub/Path(pack.FILES[0]).name).write_bytes(OLD)
    def old_gate(*args,**kwargs):
        plan={n:dict(before=[data[0][n]],after=hashlib.sha256(SOURCE[n]).hexdigest()) for n in pack.FILES}
        old_backend.activate(out/'backend.tar.gz',plan,roots,subtitle_policy={},release_sha=SHA)
    with patch.object(receiver.subprocess,'run',side_effect=old_gate) as activate,pytest.raises(ValueError,match='exact_subtitle_group_required'):
        receiver.receive(outer(out),SHA,roots,tmp_path/'lock',Path('/not-executed'))
    activate.assert_called_once()
    assert all((sub/Path(n).name).read_bytes()==OLD for n in pack.FILES)

WORKFLOW=Path(__file__).parents[2]/'.github/workflows/resource-lifecycle-backend.yml'
def job(name):
    text=WORKFLOW.read_text()
    match=re.search(r'^  '+re.escape(name)+r':\n(.*?)(?=^  [\w-]+:|\Z)',text,re.M|re.S)
    assert match
    return match[1]
def admitted(name,event,scope,activate,ref='refs/heads/main'):
    condition=re.search(r'^    if: (.+)$',job(name),re.M).group(1)
    for name,value in {'github.event_name':event,'github.ref':ref,'inputs.scope':scope,'inputs.activate':activate}.items():
        condition=condition.replace(name,repr(value))
    condition=condition.replace('&&',' and ').replace('||',' or ')
    condition=re.sub(r'!(?!=)',' not ',condition).strip()
    tree=ast.parse(condition,mode='eval')
    allowed=(ast.Expression,ast.BoolOp,ast.And,ast.Or,ast.UnaryOp,ast.Not,ast.Compare,ast.Eq,ast.NotEq,ast.Constant,ast.Load)
    assert all(isinstance(n,allowed) for n in ast.walk(tree))
    return eval(compile(tree,'workflow-condition','eval'),{'__builtins__':{}})

@pytest.mark.parametrize('event',['pull_request','push','workflow_dispatch'])
@pytest.mark.parametrize('activate',[False,True])
def test_new_scope_stage_and_activation_always_disabled(event,activate):
    assert not admitted('stage',event,pack.SCOPE,activate)
    assert not admitted('activate',event,pack.SCOPE,activate)
    assert admitted('subtitle-resource-candidate',event,pack.SCOPE,activate)==(
        event=='pull_request' or event=='workflow_dispatch' and not activate)

@pytest.mark.parametrize('scope',['all','epg_followup','route_recovery'])
@pytest.mark.parametrize('activate',[False,True])
def test_original_manual_stage_and_activate_contract_retained(scope,activate):
    assert admitted('stage','workflow_dispatch',scope,activate)
    assert admitted('activate','workflow_dispatch',scope,activate)==activate
    for event in ('pull_request','push'):
        assert not admitted('stage',event,scope,activate)
        assert not admitted('activate',event,scope,activate)

def test_review_job_has_no_production_role_and_defaults_stay_closed():
    text=WORKFLOW.read_text();candidate=job('subtitle-resource-candidate')
    assert 'default: all' in text and 'default: false' in text
    assert 'permissions:\n  contents: read' in text
    assert 'persist-credentials: false' in candidate
    assert '--ci-fixture' in candidate and '--scope subtitle_resources' in candidate
    for forbidden in ('secrets.','vars.','environment:','ssh ','bobtv-production'):
        assert forbidden not in candidate
