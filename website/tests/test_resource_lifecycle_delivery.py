from io import BytesIO
import json
from pathlib import Path
import sys
import tarfile

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / 'deploy'))
import receive_resource_lifecycle as receiver


def test_receiver_rejects_drift_and_cleans_staging_after_activation(tmp_path, monkeypatch):
    commit = 'a' * 40
    roots = {'website': tmp_path / 'site', 'tools/live_subtitles': tmp_path / 'subtitles'}
    for path in roots.values():
        path.mkdir()
    existing = roots['website'] / 'epg_store.py'
    existing.write_bytes(b'reviewed')
    baseline = {'website/epg_store.py': receiver.sha256(existing),
                'tools/live_subtitles/discovery_worker.py': None}
    input_dir = tmp_path / 'input'
    scratch = tmp_path / 'scratch'
    input_dir.mkdir()
    scratch.mkdir()
    with tarfile.open(input_dir / 'backend.tar.gz', 'w:gz') as output:
        for filename in baseline:
            info = tarfile.TarInfo(filename)
            info.size = 7
            output.addfile(info, BytesIO(b'fixture'))
    (input_dir / 'source-commit').write_text(commit)
    (input_dir / 'PRODUCTION-BASELINE.json').write_text(json.dumps(baseline))
    (input_dir / 'SHA256SUMS').write_text(''.join(
        f'{receiver.sha256(path)}  {path.name}\n' for path in sorted(input_dir.iterdir())))
    packet = BytesIO()
    with tarfile.open(fileobj=packet, mode='w') as archive:
        for path in input_dir.iterdir():
            archive.add(path, arcname=path.name)
    launches = []

    def activate(command, **kwargs):
        launches.append(command[:2])
        assert Path(command[2]).read_bytes() == (input_dir / 'backend.tar.gz').read_bytes()

    monkeypatch.setattr(receiver.subprocess, 'run', activate)
    args = (commit, roots, tmp_path/'activation.lock', tmp_path/'activator')
    receiver.receive(BytesIO(packet.getvalue()), *args, scratch=scratch)
    assert len(launches) == 1
    assert list(scratch.iterdir()) == []
    with pytest.raises(ValueError, match='release_commit_mismatch'):
        receiver.receive(BytesIO(packet.getvalue()), 'b' * 40, *args[1:], scratch=scratch)
    assert len(launches) == 1
    existing.write_text('unreviewed drift')
    with pytest.raises(ValueError, match='production_baseline_mismatch: website/epg_store.py'):
        receiver.receive(BytesIO(packet.getvalue()), *args, scratch=scratch)
    assert len(launches) == 1
    assert list(scratch.iterdir()) == []
