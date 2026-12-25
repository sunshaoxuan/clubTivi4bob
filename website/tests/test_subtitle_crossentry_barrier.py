"""Separately authorized publication plans must not invalidate pending recovery."""
import json
from pathlib import Path
import signal
import subprocess
import sys
from unittest.mock import patch
import pytest
import test_subtitle_resource_activation as old
import test_subtitle_fourfile_activation as four

backend=old.backend
OTHER=b'identity = "other independently approved synthetic version"\n'

def pending(root):
    c=four.case(root)
    killed=subprocess.run([sys.executable,old.__file__,'kill',str(root),'installed_1'],capture_output=True)
    assert killed.returncode==-signal.SIGKILL,killed.stderr.decode()
    return c

def generic(root,c):
    name='tools/live_subtitles/service.py'
    path=Path(c['roots']['tools/live_subtitles'])/'service.py'
    archive=old.archive(Path(root)/'independent-generic.tar.gz',{name:OTHER})
    plan={name:dict(before=[backend.digest(path.read_bytes())],after=backend.digest(OTHER))}
    return archive,plan,{k:Path(v) for k,v in c['roots'].items()}

def snapshot(c):
    return {n:(Path(c['roots']['tools/live_subtitles'])/Path(n).name).read_bytes() for n in four.FILES}

@pytest.mark.parametrize('recover',[False,True])
def test_sigkill_pending_four_blocks_independently_approved_generic(tmp_path,monkeypatch,recover):
    c=pending(tmp_path)
    monkeypatch.setattr(backend,'SUBTITLE_JOURNAL_ROOT',Path(c['protected']),raising=False)
    control=old.System(tmp_path);before=snapshot(c);journal=old.runner(tmp_path,c).directory/'record.json'
    saved=journal.read_bytes()
    with pytest.raises(ValueError,match='unreconciled'):
        backend.activate(*generic(tmp_path,c),control=control,jobs=(),consumers=(old.SERVICE,),recover=recover)
    assert control.mutations==[] and snapshot(c)==before and journal.read_bytes()==saved
    assert old.runner(tmp_path,c).run(None,recover=True)
    four.assert_files(c,old.OLD)

def test_recovered_four_journal_allows_independent_legacy_plan(tmp_path,monkeypatch):
    c=pending(tmp_path);monkeypatch.setattr(backend,'SUBTITLE_JOURNAL_ROOT',Path(c['protected']))
    assert old.runner(tmp_path,c).run(None,recover=True)
    control=old.System(tmp_path)
    backend.activate(*generic(tmp_path,c),control=control,jobs=(),consumers=(old.SERVICE,))
    assert (Path(c['roots']['tools/live_subtitles'])/'service.py').read_bytes()==OTHER
    assert control.state()['active']=='active'

@pytest.mark.parametrize('history',['none','two_committed','two_rolled_back','four_committed'])
def test_finished_compatible_histories_keep_legacy_result(tmp_path,monkeypatch,history):
    if history.startswith('two'):
        c=old.case(tmp_path);release=old.runner(tmp_path,c)
        if history=='two_committed':release.run(c['archive'])
        else:
            def fail(at):
                if at=='installed_0':raise RuntimeError('fixture')
            with pytest.raises(RuntimeError):release.run(c['archive'],checkpoint=fail)
        # Populate the remaining files without changing the old journal.
        for name in four.FILES:
            path=Path(c['roots']['tools/live_subtitles'])/Path(name).name
            if not path.exists():path.write_bytes(old.OLD)
    else:
        c=four.case(tmp_path)
        if history=='four_committed':old.runner(tmp_path,c).run(c['archive'])
    monkeypatch.setattr(backend,'SUBTITLE_JOURNAL_ROOT',Path(c['protected']))
    control=old.System(tmp_path)
    backend.activate(*generic(tmp_path,c),control=control,jobs=(),consumers=(old.SERVICE,))
    assert (Path(c['roots']['tools/live_subtitles'])/'service.py').read_bytes()==OTHER
    assert control.state()['active']=='active'

@pytest.mark.parametrize('fault',['malformed','missing_record','symlink','mode','entry','archive','root_missing'])
def test_unknown_history_refuses_before_generic_changes(tmp_path,monkeypatch,fault):
    c=pending(tmp_path);root=Path(c['protected'])
    monkeypatch.setattr(backend,'SUBTITLE_JOURNAL_ROOT',root)
    release=old.runner(tmp_path,c);record=release.directory/'record.json'
    if fault=='malformed':record.write_text('not json')
    elif fault=='missing_record':record.unlink()
    elif fault=='symlink':
        moved=tmp_path/'saved';record.rename(moved);record.symlink_to(moved)
    elif fault=='mode':record.chmod(0o644)
    elif fault=='entry':
        r=json.loads(record.read_text());r['entries'][0]['name']='unknown';record.write_text(json.dumps(r))
    elif fault=='archive':(release.directory/'candidate.tar.gz').write_bytes(b'bad')
    else:monkeypatch.setattr(backend,'SUBTITLE_JOURNAL_ROOT',tmp_path/'absent')
    control=old.System(tmp_path);before=snapshot(c)
    with pytest.raises((ValueError,OSError)):
        backend.activate(*generic(tmp_path,c),control=control,jobs=(),consumers=(old.SERVICE,))
    assert control.mutations==[] and snapshot(c)==before

def test_pending_journal_blocks_site_only_plan_that_controls_subtitles(tmp_path,monkeypatch):
    c=pending(tmp_path);monkeypatch.setattr(backend,'SUBTITLE_JOURNAL_ROOT',Path(c['protected']))
    site=Path(c['roots']['website']);(site/'epg_store.py').write_bytes(old.OLD)
    archive=old.archive(tmp_path/'site.tar.gz',{'website/epg_store.py':old.NEW})
    plan={'website/epg_store.py':dict(before=[backend.digest(old.OLD)],after=backend.digest(old.NEW))}
    control=old.System(tmp_path)
    with pytest.raises(ValueError,match='unreconciled'):
        backend.activate(archive,plan,{k:Path(v) for k,v in c['roots'].items()},control=control,jobs=())
    assert control.actions==[] and (site/'epg_store.py').read_bytes()==old.OLD

def test_independent_site_plan_with_no_subtitle_consumer_remains_allowed(tmp_path,monkeypatch):
    c=pending(tmp_path);monkeypatch.setattr(backend,'SUBTITLE_JOURNAL_ROOT',Path(c['protected']))
    site=Path(c['roots']['website']);(site/'epg_store.py').write_bytes(old.OLD)
    archive=old.archive(tmp_path/'site.tar.gz',{'website/epg_store.py':old.NEW})
    plan={'website/epg_store.py':dict(before=[backend.digest(old.OLD)],after=backend.digest(old.NEW))}
    with patch.object(backend,'systemctl',side_effect=AssertionError('no native calls')):
        backend.activate(archive,plan,{k:Path(v) for k,v in c['roots'].items()},
                         control=lambda *args:pytest.fail('no service control'),jobs=(),consumers=())
    assert (site/'epg_store.py').read_bytes()==old.NEW

def test_generic_holds_same_mutex_until_it_finishes(tmp_path,monkeypatch):
    c=four.case(tmp_path);monkeypatch.setattr(backend,'SUBTITLE_JOURNAL_ROOT',Path(c['protected']))
    control=old.System(tmp_path);attempts=[]
    def controlled(action,*args):
        if action=='stop':
            child=subprocess.run([sys.executable,old.__file__,'recover',str(tmp_path)],capture_output=True)
            attempts.append(child)
            assert child.returncode!=0 and b'BlockingIOError' in child.stderr
        return control(action,*args)
    backend.activate(*generic(tmp_path,c),control=controlled,jobs=(),consumers=(old.SERVICE,))
    assert attempts and (Path(c['roots']['tools/live_subtitles'])/'service.py').read_bytes()==OTHER

def test_actual_old_tool_completed_journal_allows_generic(tmp_path,monkeypatch):
    c=old.case(tmp_path)
    for mode,args in [('kill',['installed_0']),('recover',[])]:
        child=subprocess.run([sys.executable,str(four.HISTORICAL),mode,str(tmp_path),*args],capture_output=True)
        assert child.returncode==(-signal.SIGKILL if mode=='kill' else 0),child.stderr.decode()
    monkeypatch.setattr(backend,'SUBTITLE_JOURNAL_ROOT',Path(c['protected']))
    # service.py was outside the historical two-file group.
    (Path(c['roots']['tools/live_subtitles'])/'service.py').write_bytes(old.OLD)
    control=old.System(tmp_path)
    backend.activate(*generic(tmp_path,c),control=control,jobs=(),consumers=(old.SERVICE,))
    assert (Path(c['roots']['tools/live_subtitles'])/'service.py').read_bytes()==OTHER
