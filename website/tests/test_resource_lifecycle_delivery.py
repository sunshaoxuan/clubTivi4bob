import importlib.util
from io import BytesIO
from pathlib import Path
import tarfile

import pytest

path = Path(__file__).parents[1] / 'deploy' / 'receive_resource_lifecycle.py'
spec = importlib.util.spec_from_file_location('receive_resource_lifecycle', path)
receiver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(receiver)


def test_receiver_rejects_drift_and_cleans_staging_after_activation(tmp_path, monkeypatch):
    commit = 'a' * 40
    live = {name: tmp_path / Path(name).name for name in receiver.BASELINE_PATHS}
    for name, path in live.items():
        path.write_text(name)
    input_dir = tmp_path / 'input'
    scratch = tmp_path / 'scratch'
    input_dir.mkdir()
    scratch.mkdir()
    (input_dir / 'backend.tar.gz').write_bytes(b'release fixture')
    (input_dir / 'source-commit').write_text(commit)
    (input_dir / 'PRODUCTION-BASELINE.sha256').write_text(''.join(
        f'{receiver.sha256(path)}  {name}\n' for name, path in live.items()))
    (input_dir / 'SHA256SUMS').write_text(''.join(
        f'{receiver.sha256(path)}  {path.name}\n' for path in sorted(input_dir.iterdir())))
    packet = BytesIO()
    with tarfile.open(fileobj=packet, mode='w') as archive:
        for path in input_dir.iterdir():
            archive.add(path, arcname=path.name)
    launches = []

    def activate(command, **kwargs):
        launches.append(command[:2])
        assert Path(command[2]).read_bytes() == b'release fixture'

    monkeypatch.setattr(receiver.subprocess, 'run', activate)
    args = (commit, live, tmp_path/'activation.lock', tmp_path/'activator')
    receiver.receive(BytesIO(packet.getvalue()), *args, scratch=scratch)
    assert len(launches) == 1
    assert list(scratch.iterdir()) == []
    live[receiver.BASELINE_PATHS[0]].write_text('unreviewed drift')
    with pytest.raises(ValueError, match='production_baseline_mismatch_epg_store'):
        receiver.receive(BytesIO(packet.getvalue()), *args, scratch=scratch)
    assert len(launches) == 1
    assert list(scratch.iterdir()) == []
