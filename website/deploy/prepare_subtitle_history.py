"""Prepare exactly two pinned public source fixtures using local Git objects."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

PIN='585670b07f5e03729e17a6a7d59d4dd7eebde7b1'
FILES={
 'website/deploy/activate_approved_backend.py':'9612435d609701f5c12555c82f090b4927e2372334826501318cbd1126818f86',
 'website/tests/test_subtitle_resource_activation.py':'24bb973b75c892ec202f32d2f7d6d772b779b3b003df37a3998d8589a9639fd7',
}
ROOT=Path(__file__).resolve().parents[2]

def read_verified(repository):
    def git(*args):
        try:
            return subprocess.check_output(['git','--no-replace-objects',*args],
                cwd=repository,stderr=subprocess.PIPE)
        except (OSError,subprocess.CalledProcessError):
            raise ValueError('pinned_subtitle_git_object_unavailable') from None
    if git('rev-parse','--verify',PIN+'^{commit}').decode('ascii').strip()!=PIN:
        raise ValueError('pinned_subtitle_commit_mismatch')
    result={}
    for name,expected in FILES.items():
        raw=git('show',PIN+':'+name)
        if len(raw)>2*1024*1024 or hashlib.sha256(raw).hexdigest()!=expected:
            raise ValueError('pinned_subtitle_fixture_digest_mismatch')
        result[name]=raw
    return result

def prepare(repository,output):
    output=Path(output)
    data=read_verified(Path(repository))
    if output.is_symlink():raise ValueError('unsafe_subtitle_fixture_output')
    if output.exists():
        if not output.is_dir():raise ValueError('unsafe_subtitle_fixture_output')
        found={}
        for path in output.rglob('*'):
            if path.is_symlink():raise ValueError('unsafe_subtitle_fixture_output')
            if not path.is_dir():found[str(path.relative_to(output))]=path.read_bytes()
        if found!=data:raise ValueError('existing_subtitle_fixture_mismatch')
        return dict(commit=PIN,files=FILES,reused=True)
    # Verify every source before publishing either fixture. No fetch/download here.
    stage=Path(tempfile.mkdtemp(prefix='.subtitle-fixture-',dir=output.parent))
    try:
        for name,raw in data.items():
            path=stage/name;path.parent.mkdir(parents=True,exist_ok=True)
            with path.open('xb') as stream:stream.write(raw)
        os.rename(stage,output)
    finally:
        if stage.exists():shutil.rmtree(stage)
    return dict(commit=PIN,files=FILES,reused=False)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--repository',type=Path,default=ROOT)
    p.add_argument('--output',type=Path,default=ROOT/'historical')
    args=p.parse_args()
    print(json.dumps(prepare(args.repository,args.output),sort_keys=True))

if __name__=='__main__':main()
