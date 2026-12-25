"""Offline/review-only four-module envelope. Never activates or grants authority."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile
import time

ROOT = Path(__file__).resolve().parents[2]
SCOPE = 'subtitle_resources'
FILES = tuple('tools/live_subtitles/' + name for name in
              ('client_clock.py','multi_client_clock.py','service.py','subtitle_cache.py'))
DIGEST = re.compile(r'[0-9a-f]{64}')

def git(*args):
    return subprocess.check_output(['git',*args],cwd=ROOT)

def exact_source(commit):
    if (not isinstance(commit,str) or not re.fullmatch(r'[0-9a-f]{40}',commit)
            or git('rev-parse','HEAD').decode().strip()!=commit):
        raise ValueError('exact_checkout_commit_required')
    return {name:git('show',commit+':'+name) for name in FILES}

def ci_inputs(commit):
    source=exact_source(commit)
    baseline={name:hashlib.sha256(('SYNTHETIC-CI-BASELINE:'+name).encode()).hexdigest() for name in FILES}
    approval=dict(schemaVersion=1,purpose='offline-review',scope=SCOPE,sourceCommit=commit,
        expiresUtc=int(time.time())+3600,files={name:dict(before=[baseline[name]],
            after=hashlib.sha256(raw).hexdigest()) for name,raw in source.items()})
    return baseline,approval

def package(commit,output,baseline,approval,*,scope):
    if scope!=SCOPE:raise ValueError('unknown_subtitle_package_scope')
    source=exact_source(commit)
    if (not isinstance(baseline,dict) or set(baseline)!=set(FILES)
            or any(not isinstance(v,str) or not DIGEST.fullmatch(v) for v in baseline.values())):
        raise ValueError('exact_fourfile_baseline_required')
    keys={'schemaVersion','purpose','scope','sourceCommit','expiresUtc','files'}
    if (not isinstance(approval,dict) or set(approval)!=keys or type(approval['schemaVersion']) is not int
            or approval['schemaVersion']!=1 or approval['purpose']!='offline-review'
            or approval['scope']!=scope or approval['sourceCommit']!=commit
            or type(approval['expiresUtc']) is not int or approval['expiresUtc']<=time.time()
            or not isinstance(approval['files'],dict) or set(approval['files'])!=set(FILES)):
        raise ValueError('exact_review_approval_required')
    for name,raw in source.items():
        row=approval['files'][name]
        if (not isinstance(row,dict) or set(row)!={'before','after'}
                or row['before']!=[baseline[name]] or row['after']!=hashlib.sha256(raw).hexdigest()):
            raise ValueError('subtitle_approval_source_or_baseline_mismatch')
    data=git('archive','--format=tar.gz',commit,'--',*FILES)
    with tarfile.open(fileobj=io.BytesIO(data),mode='r:gz') as archive:
        members=list(archive)
        files=[m for m in members if not m.isdir()]
        if (len(files)!=4 or {m.name for m in files}!=set(FILES)
                or any(m.isdir() and m.name not in ('tools','tools/live_subtitles') for m in members)):
            raise ValueError('exact_fourfile_archive_required')
        for member in files:
            if (not member.isfile() or member.size>2*1024*1024
                    or archive.extractfile(member).read()!=source[member.name]):
                raise ValueError('subtitle_archive_source_mismatch')
    if approval['expiresUtc']<=time.time():raise ValueError('review_approval_expired')
    output=Path(output);output.mkdir()
    (output/'backend.tar.gz').write_bytes(data)
    (output/'source-commit').write_text(commit+'\n')
    (output/'PRODUCTION-BASELINE.json').write_text(json.dumps(baseline,sort_keys=True,indent=2)+'\n')
    names=('backend.tar.gz','source-commit','PRODUCTION-BASELINE.json')
    (output/'SHA256SUMS').write_text(''.join(hashlib.sha256((output/n).read_bytes()).hexdigest()+'  '+n+'\n' for n in names))
    # Deliberately outside the receiver's exact four-member envelope contract.
    # Do not strip this marker or treat the synthetic baseline as production.
    (output/'REVIEW-ONLY.json').write_text(json.dumps(dict(sourceCommit=commit,scope=scope,
        productionApproved=False,stageEnabled=False,activationEnabled=False,
        baselineKind='unverified-review-input',approval=approval),indent=2)+'\n')
    return {name:hashlib.sha256(raw).hexdigest() for name,raw in source.items()}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('commit');p.add_argument('output',type=Path)
    p.add_argument('--scope',required=True,choices=[SCOPE])
    p.add_argument('--baseline',type=Path);p.add_argument('--approval',type=Path)
    p.add_argument('--ci-fixture',action='store_true')
    a=p.parse_args()
    if a.ci_fixture:
        if a.baseline or a.approval:p.error('CI fixtures cannot consume production inputs')
        baseline,approval=ci_inputs(a.commit)
    else:
        if not a.baseline or not a.approval:p.error('exact review baseline and approval required')
        baseline=json.loads(a.baseline.read_text());approval=json.loads(a.approval.read_text())
    package(a.commit,a.output,baseline,approval,scope=a.scope)

if __name__=='__main__':main()
