"""Exact two-file envelope using synthetic source bytes; no network or production."""
import hashlib
import io
import json
from pathlib import Path
import tarfile
import sys
import pytest
sys.path.insert(0,str(Path(__file__).parents[1]/'deploy'))
import package_subtitle_guide as pack
import receive_resource_lifecycle as receiver
SHA='a'*40
FILES=sorted(pack.SUBTITLE_GUIDE_FILES)
SOURCE={n:('synthetic '+n).encode() for n in FILES}

def archive(entries):
    stream=io.BytesIO()
    with tarfile.open(fileobj=stream,mode='w:gz') as out:
        for name,raw,kind in entries:
            m=tarfile.TarInfo(name);m.size=len(raw);m.type=kind
            out.addfile(m,io.BytesIO(raw))
    return stream.getvalue()

def fake_git(*args):
    if args==('rev-parse','HEAD'):return (SHA+'\n').encode()
    if args[0]=='show':return SOURCE[args[1][41:]]
    assert args==('archive','--format=tar.gz',SHA,'--',*FILES)
    return archive([(n,SOURCE[n],tarfile.REGTYPE) for n in FILES])

@pytest.fixture
def inputs(monkeypatch):
    monkeypatch.setattr(pack,'git',fake_git)
    return {n:hashlib.sha256(b'old').hexdigest() for n in FILES}

def test_exact_source_bytes_baseline_and_checksums(tmp_path,inputs):
    out=tmp_path/'out';result=pack.package(SHA,out,inputs)
    assert set(result)==set(FILES)
    with tarfile.open(out/'backend.tar.gz') as stream:
        assert sorted(stream.getnames())==FILES
        for m in stream: assert stream.extractfile(m).read()==SOURCE[m.name]
    assert {p.name for p in out.iterdir()}==set(receiver.ENVELOPE)
    for name,digest in receiver.checksums(out/'SHA256SUMS',receiver.ENVELOPE-{'SHA256SUMS'}).items():
        assert receiver.sha256(out/name)==digest
    assert json.loads((out/'PRODUCTION-BASELINE.json').read_text())==inputs

@pytest.mark.parametrize('fault',['missing','extra','none','bad_digest','wrong_sha'])
def test_bad_inputs_refuse_before_output(tmp_path,inputs,fault):
    commit=SHA
    if fault=='missing':inputs.pop(FILES[-1])
    elif fault=='extra':inputs['tools/live_subtitles/client_clock.py']='0'*64
    elif fault=='none':inputs=None
    elif fault=='bad_digest':inputs[FILES[0]]='unknown'
    elif fault=='wrong_sha':commit='b'*40
    with pytest.raises(ValueError):pack.package(commit,tmp_path/'out',inputs)
    assert not (tmp_path/'out').exists()

@pytest.mark.parametrize('fault',['missing','extra','duplicate','wrong_bytes','link'])
def test_unsafe_archive_rejected(tmp_path,inputs,monkeypatch,fault):
    entries=[(n,SOURCE[n],tarfile.REGTYPE) for n in FILES]
    if fault=='missing':entries.pop()
    elif fault=='extra':entries.append(('tools/live_subtitles/client_clock.py',b'new',tarfile.REGTYPE))
    elif fault=='duplicate':entries.append(entries[0])
    elif fault=='wrong_bytes':entries[0]=(FILES[0],b'wrong',tarfile.REGTYPE)
    else:entries[0]=(FILES[0],b'',tarfile.SYMTYPE)
    monkeypatch.setattr(pack,'git',lambda *args:archive(entries) if args[0]=='archive' else fake_git(*args))
    with pytest.raises(ValueError):pack.package(SHA,tmp_path/'out',inputs)
    assert not (tmp_path/'out').exists()

def test_workflow_preserves_manual_activation_and_read_only_permissions():
    text=(Path(__file__).parents[2]/'.github/workflows/resource-lifecycle-backend.yml').read_text()
    assert 'BOBTV_BACKEND_SCOPE: ${{ inputs.scope' in text
    assert 'if [[ "$BOBTV_BACKEND_SCOPE" == subtitle_guide ]]' in text
    assert "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main' && inputs.activate" in text
    assert 'contents: read' in text
    assert 'contents: write' not in text
