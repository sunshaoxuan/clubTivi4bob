"""Pinned old-tool fixture preparation; no arbitrary source or network accepted."""
from pathlib import Path
import runpy
import subprocess
import sys
from unittest.mock import patch
import pytest
sys.path.insert(0,str(Path(__file__).parents[1]/'deploy'))
import prepare_subtitle_history as history

@pytest.fixture
def source():
    return {name:(history.ROOT/'historical'/name).read_bytes() for name in history.FILES}

def reader(source,fault=None):
    def read(args,**kw):
        assert args[:2]==['git','--no-replace-objects']
        if fault=='missing':raise subprocess.CalledProcessError(128,args,stderr=b'not returned')
        if args[2:] == ['rev-parse','--verify',history.PIN+'^{commit}']:
            return (('0'*40 if fault=='commit' else history.PIN)+'\n').encode()
        assert args[2]=='show' and args[3].startswith(history.PIN+':')
        name=args[3][41:]
        raw=source[name]
        return raw+b'corrupted' if fault==name else raw
    return read

def test_exact_pinned_files_and_idempotent_repeat(tmp_path,source):
    output=tmp_path/'historical'
    with patch.object(history.subprocess,'check_output',side_effect=reader(source)):
        assert not history.prepare(tmp_path,output)['reused']
        assert history.prepare(tmp_path,output)['reused']
    assert {str(p.relative_to(output)):p.read_bytes() for p in output.rglob('*.py')}==source

@pytest.mark.parametrize('fault',['missing','commit',*history.FILES])
def test_missing_object_or_bad_digest_publishes_neither_fixture(tmp_path,source,fault):
    with patch.object(history.subprocess,'check_output',side_effect=reader(source,fault)):
        with pytest.raises(ValueError):history.prepare(tmp_path,tmp_path/'historical')
    assert not (tmp_path/'historical').exists()
    assert not list(tmp_path.glob('.subtitle-fixture-*'))

@pytest.mark.parametrize('fault',['changed','extra','file_symlink','root_symlink'])
def test_existing_untrusted_fixture_is_not_overwritten(tmp_path,source,fault):
    output=tmp_path/'historical'
    with patch.object(history.subprocess,'check_output',side_effect=reader(source)):
        history.prepare(tmp_path,output)
        target=output/next(iter(source))
        if fault=='changed':target.write_bytes(b'keep this')
        elif fault=='extra':(output/'unknown.py').write_bytes(b'extra')
        elif fault=='file_symlink':
            saved=tmp_path/'saved';target.rename(saved);target.symlink_to(saved)
        else:
            saved=tmp_path/'saved';output.rename(saved);output.symlink_to(saved)
        with pytest.raises(ValueError):history.prepare(tmp_path,output)
        if fault=='changed':assert target.read_bytes()==b'keep this'
        elif fault=='extra':assert (output/'unknown.py').read_bytes()==b'extra'

def test_actual_argument_entry_calls_same_verified_preparation(tmp_path,source):
    with patch.object(sys,'argv',[history.__file__,'--repository',str(tmp_path),'--output',str(tmp_path/'out')]), \
         patch.object(history.subprocess,'check_output',side_effect=reader(source)):
        runpy.run_path(history.__file__,run_name='__main__')
    assert all((tmp_path/'out'/name).read_bytes()==raw for name,raw in source.items())

def test_ci_prepares_pin_and_keeps_existing_dependencies():
    workflow=(history.ROOT/'.github/workflows/resource-lifecycle-backend.yml').read_text()
    assert 'run: git fetch --no-tags --depth=1 origin '+history.PIN in workflow
    assert '19f358a2eed4222f03264efd60ea30ec85181b7e ccf92380c82edb083fe820eb6b614b15755c5e63' in workflow
    assert 'python -m pip install -r website/test-requirements.txt pytest httpx numpy' in workflow
    assert 'python website/deploy/prepare_subtitle_history.py --repository "$GITHUB_WORKSPACE" --output "$GITHUB_WORKSPACE/historical"' in workflow
    assert workflow.index('Prepare verified old subtitle recovery fixtures')<workflow.index('Test website, EPG, snapshot delivery and backup retention')
    assert 'git fetch --no-tags --depth=1 origin '+history.PIN+' ||' not in workflow


def test_website_ci_prepares_pinned_history_before_all_website_tests():
    workflow=(history.ROOT/'.github/workflows/website-tests.yml').read_text()
    assert 'run: git fetch --no-tags --depth=1 origin '+history.PIN in workflow
    assert '19f358a2eed4222f03264efd60ea30ec85181b7e ccf92380c82edb083fe820eb6b614b15755c5e63' in workflow
    assert workflow.index('Prepare verified old subtitle recovery fixtures') < workflow.index('Test website and API')
    assert 'python -m pytest website/tests -q' in workflow
    assert 'git fetch --no-tags --depth=1 origin '+history.PIN+' ||' not in workflow


@pytest.mark.parametrize('name',['desktop-release-build.yml','release-final-regression.yml','tests.yml'])
def test_other_full_suite_jobs_prepare_pinned_history(name):
    workflow=(history.ROOT/'.github/workflows'/name).read_text()
    assert history.PIN in workflow
    assert '19f358a2eed4222f03264efd60ea30ec85181b7e ccf92380c82edb083fe820eb6b614b15755c5e63' in workflow
    assert workflow.index('Prepare verified old subtitle recovery fixtures') < workflow.index('python -m pytest website/tests -q')
