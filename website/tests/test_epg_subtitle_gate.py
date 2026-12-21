"""Guide jobs stay away from viewers using subtitles, but never for ever."""
from configparser import ConfigParser
import json
import os
from pathlib import Path
import sys
import threading
import time

import pytest

sys.path[:0] = [str(Path(__file__).parents[1]), str(Path(__file__).parents[2] / 'tools' / 'live_subtitles')]
import epg_publish_worker as publisher
import epg_subtitle_gate as gate
from resource_limits import InUse

DEPLOY = Path(__file__).parents[1] / 'deploy'
WRITE = 'import sys,pathlib;pathlib.Path(sys.argv[1]).write_text("done")'


@pytest.fixture
def server(tmp_path):
    (tmp_path / 'epg').mkdir()
    (tmp_path / 'client-subtitles').mkdir()
    return tmp_path


@pytest.fixture
def viewer(server):
    mark = InUse(server / 'client-subtitles' / 'in-use.lock')
    mark.LINGER_SECONDS = -1
    yield mark
    mark.expire()


def job(server, name='epg-schedules', code=WRITE):
    return gate.run(name, [sys.executable, '-c', code, str(server / 'result')], server, poll=0.05)


def reason(capfd):
    return json.loads(capfd.readouterr().out.splitlines()[-1])['reason']


def test_job_runs_when_nobody_uses_subtitles(server):
    # The service has never run here, and later it is idle.
    assert job(server) == 0 and (server / 'result').read_text() == 'done'
    (server / 'client-subtitles' / 'in-use.lock').touch()
    (server / 'result').unlink()
    assert job(server) == 0 and (server / 'result').exists()


def test_failure_of_the_job_is_passed_on(server):
    assert job(server, code='raise SystemExit(7)') == 7


def test_job_stays_away_while_subtitles_are_in_use(server, viewer, capfd):
    viewer.touch()
    assert job(server) == gate.DEFERRED
    assert not (server / 'result').exists() and reason(capfd) == 'subtitles_in_use'
    viewer.expire()
    assert job(server) == 0 and (server / 'result').exists()


def test_running_job_and_its_children_stop_when_subtitles_start(server, viewer, capfd):
    code = '''import subprocess,sys,time,pathlib
child = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(60)'])
pathlib.Path(sys.argv[1]).write_text(str(child.pid))
time.sleep(60)'''
    def arrive():
        while not (server / 'result').exists() or not (server / 'result').read_text():
            time.sleep(0.02)
        viewer.touch()
    threading.Thread(target=arrive, daemon=True).start()
    started = time.monotonic()
    assert job(server, code=code) == gate.DEFERRED
    assert time.monotonic() - started < 15 and reason(capfd) == 'stopped_for_subtitles'
    status = Path('/proc') / (server / 'result').read_text() / 'stat'
    deadline = time.monotonic() + 5
    while status.exists() and status.read_text().split()[2] != 'Z':
        assert time.monotonic() < deadline
        time.sleep(0.05)


def test_job_that_ignores_the_request_is_killed(server, viewer, monkeypatch):
    monkeypatch.setattr(gate, 'STOP_SECONDS', 0.3)
    code = '''import signal,sys,time,pathlib
signal.signal(signal.SIGTERM, signal.SIG_IGN)
pathlib.Path(sys.argv[1]).write_text('x')
time.sleep(60)'''
    def arrive():
        while not (server / 'result').exists():
            time.sleep(0.02)
        viewer.touch()
    threading.Thread(target=arrive, daemon=True).start()
    started = time.monotonic()
    assert job(server, code=code) == gate.DEFERRED and time.monotonic() - started < 15


@pytest.mark.parametrize('name', ['epg-publisher', 'epg-schedules'])
def test_job_kept_away_too_long_runs_once_to_its_end(server, viewer, name):
    viewer.touch()
    assert job(server, name) == gate.DEFERRED
    held = server / 'epg' / 'subtitle-gate' / f'{name}.held'
    limit = gate.HOLDS.get(name, gate.HOLD_SECONDS)
    os.utime(held, (time.time() - limit + 60,) * 2)
    assert job(server, name) == gate.DEFERRED
    os.utime(held, (time.time() - limit - 1,) * 2)
    assert job(server, name, 'import time;time.sleep(0.3);' + WRITE) == 0
    assert (server / 'result').exists()
    # Then it stays away again for as long as before.
    assert job(server, name) == gate.DEFERRED


def test_only_one_job_of_a_lane_runs_at_a_time(server, capfd):
    code = 'import time;time.sleep(1);' + WRITE
    first = threading.Thread(target=job, args=(server, 'epg-discovery', code))
    first.start()
    time.sleep(0.4)
    assert job(server, 'epg-source-discovery') == gate.DEFERRED and reason(capfd) == 'other_guide_job_running'
    # A search does not hold up the guide itself.
    assert job(server, 'epg-publisher') == 0 and first.is_alive()
    first.join()


def test_publisher_waits_for_its_turn(server):
    first = threading.Thread(target=job, args=(server, 'epg-schedules', 'import time;time.sleep(1)'))
    first.start()
    time.sleep(0.4)
    assert job(server, 'epg-publisher') == 0 and (server / 'result').exists()
    first.join()


def test_publisher_is_never_kept_away_until_the_public_guide_runs_out():
    # Published now, kept away from the end of its interval on, and one attempt fails.
    interval = publisher.MINIMUM_INTERVAL
    assert interval + 2 * gate.HOLDS['epg-publisher'] < publisher.RUNWAY_SECONDS


def test_units_run_their_own_job_through_the_gate():
    dropins = sorted(DEPLOY.glob('bobtv-epg-*.service.d/70-subtitle-gate.conf'))
    assert {path.parent.name for path in dropins} == {f'bobtv-{name}.service.d' for name in gate.LANES}
    for path in dropins:
        unit = path.parent.name.removesuffix('.service.d')
        lines = path.read_text().splitlines()
        assert 'ExecStart=' in lines and f'SuccessExitStatus={gate.DEFERRED}' in lines
        command = next(line for line in lines if line.startswith('ExecStart=/')).split()
        assert command[1:4] == ['/opt/bobtv/site/epg_subtitle_gate.py', unit.removeprefix('bobtv-'), '--']
        # The gate changes nothing about the command it wraps.
        before = [DEPLOY / f'{unit}.service', *sorted(path.parent.glob('[0-6]*.conf'))]
        plain = [line for file in before for line in file.read_text().splitlines() if line.startswith('ExecStart=/')][-1]
        assert plain == 'ExecStart=' + ' '.join(command[4:])
        # It comes back soon after it had to stay away.
        timer = ConfigParser(interpolation=None)
        timer.optionxform = str
        timer.read(DEPLOY / f'{unit}.timer')
        assert 'OnUnitInactiveSec' in timer['Timer'] and 'OnCalendar' not in timer['Timer']
