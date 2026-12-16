"""Package exactly the paired EPG follow-up modules through the normal envelope."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tarfile
import io
from activate_approved_backend import DIGEST, EPG_FOLLOWUP_FILES, SITE

ROOT = Path(__file__).resolve().parents[2]

def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)

def package(commit, output, baseline=None):
    if not re.fullmatch('[a-f0-9]{40}', commit) or git('rev-parse','HEAD').decode().strip() != commit:
        raise ValueError('exact_checkout_commit_required')
    files = sorted(EPG_FOLLOWUP_FILES)
    if len(files) != 2 or any(n.removeprefix('website/') not in SITE for n in files):
        raise ValueError('followup_pair_not_deployable')
    baseline = (json.loads((ROOT/'docs/resource-lifecycle-production-source-hashes-20261203.json').read_text())
                if baseline is None else baseline)
    if any(not isinstance(baseline.get(n),str) or not DIGEST.fullmatch(baseline[n]) for n in files):
        raise ValueError('missing_verified_followup_baseline')
    baseline = {n:baseline[n] for n in files}
    data = git('archive','--format=tar.gz',commit,'--',*files)
    expected = {n:git('show',commit+':'+n) for n in files}
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        members=[m for m in archive if not m.isdir()]
        if sorted(m.name for m in members)!=files:
            raise ValueError('incomplete_followup_archive')
        for m in members:
            if not m.isfile() or archive.extractfile(m).read()!=expected[m.name]:
                raise ValueError('followup_archive_source_mismatch')
    output.mkdir()
    (output/'backend.tar.gz').write_bytes(data)
    (output/'source-commit').write_text(commit+'\n')
    (output/'PRODUCTION-BASELINE.json').write_text(json.dumps(baseline,indent=2)+'\n')
    (output/'SHA256SUMS').write_text(''.join(hashlib.sha256((output/n).read_bytes()).hexdigest()+'  '+n+'\n'
        for n in ('backend.tar.gz','source-commit','PRODUCTION-BASELINE.json')))
    return {n:hashlib.sha256(expected[n]).hexdigest() for n in files}

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('commit');p.add_argument('output',type=Path)
    a=p.parse_args();package(a.commit,a.output)
