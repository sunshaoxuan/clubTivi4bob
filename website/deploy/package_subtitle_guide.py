"""Package exactly the exact subtitle programme/adapter pair through the normal envelope."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tarfile
import io
from activate_approved_backend import DIGEST, SUBTITLE_GUIDE_FILES, SUBTITLES

ROOT = Path(__file__).resolve().parents[2]

def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)

def package(commit, output, baseline=None):
    if not re.fullmatch('[a-f0-9]{40}', commit) or git('rev-parse','HEAD').decode().strip() != commit:
        raise ValueError('exact_checkout_commit_required')
    files = sorted(SUBTITLE_GUIDE_FILES)
    if len(files) != 2 or any(n.removeprefix('tools/live_subtitles/') not in SUBTITLES for n in files):
        raise ValueError('subtitle_guide_pair_not_deployable')
    if not isinstance(baseline, dict) or set(baseline) != set(files):
        raise ValueError('exact_verified_subtitle_guide_baseline_required')
    if any(not isinstance(baseline.get(n),str) or not DIGEST.fullmatch(baseline[n]) for n in files):
        raise ValueError('missing_verified_subtitle_guide_baseline')
    baseline = {n:baseline[n] for n in files}
    data = git('archive','--format=tar.gz',commit,'--',*files)
    expected = {n:git('show',commit+':'+n) for n in files}
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        members=[m for m in archive if not m.isdir()]
        if sorted(m.name for m in members)!=files:
            raise ValueError('incomplete_subtitle_guide_archive')
        for m in members:
            if not m.isfile() or archive.extractfile(m).read()!=expected[m.name]:
                raise ValueError('subtitle_guide_archive_source_mismatch')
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
    p.add_argument('--baseline', required=True, type=Path)
    a=p.parse_args();package(a.commit,a.output,json.loads(a.baseline.read_text()))
