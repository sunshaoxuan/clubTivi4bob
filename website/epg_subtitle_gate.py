"""Keep the guide jobs that need much memory away from viewers using subtitles.

The server has too little memory for both. These jobs start through this wrapper:

  python epg_subtitle_gate.py JOB -- python job.py --options

While subtitles are in use a job does not start, and one already running is stopped:
every job commits its work in steps and carries on from there next time. Of the jobs
in one lane only one runs at a time. All six in one lane would need more than a day
for a day's work. A job that has to stay away ends with DEFERRED and its timer tries
again.

No job can stay away for ever. Clients refuse the whole guide once one channel in it
has run out, and the publisher leaves only 90 minutes for that. A job kept away for
longer than its HOLD_SECONDS therefore runs once, even during subtitles.
"""
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

DEFERRED = 75
STOP_SECONDS = 20
# A viewer may watch one film to its end before the sources are read again.
HOLD_SECONDS = 3 * 3600
# The publisher works at most every 30 minutes. With this it still has a second
# attempt before the guide that is public now runs out.
HOLDS = {'epg-publisher': 20 * 60, 'epg-schedules': 3600}
# Peak memory measured on 2026-12-21, in MB: source-discovery 367, discovery 354,
# publisher 312, schedules 250, runtime-health 214, provider-discovery 184.
LANES = {'epg-source-discovery': 'search', 'epg-discovery': 'search', 'epg-provider-discovery': 'search',
         'epg-publisher': 'guide', 'epg-schedules': 'guide', 'epg-runtime-health': 'guide'}
# Seconds a job waits for the one running in its lane, within the time its unit allows.
# A search leaves at once and comes back a minute later.
TURNS = {'epg-publisher': 90, 'epg-schedules': 90, 'epg-runtime-health': 30}


def data_dir():
    return Path(os.environ.get('BOBTV_DATA_DIR', '/var/lib/bobtv'))


def in_use(mark):
    """The subtitle service keeps this file locked while someone needs subtitles."""
    try:
        with mark.open('rb') as file:
            fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except FileNotFoundError:
        pass
    return False


def take_turn(turn, wait):
    deadline = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(turn, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(min(0.5, max(0.01, wait / 10)))


def stop(child):
    # The whole group: the job itself may run below maintenance_log.py.
    for number, wait in ((signal.SIGTERM, STOP_SECONDS), (signal.SIGKILL, None)):
        try:
            os.killpg(child.pid, number)
        except ProcessLookupError:
            pass
        try:
            child.wait(wait)
            return
        except subprocess.TimeoutExpired:
            continue


def deferred(job, reason, held=None):
    since = {} if held is None else {'heldSeconds': int(time.time() - held.stat().st_mtime)}
    print(json.dumps({'job': job, 'state': 'deferred', 'reason': reason, **since}), flush=True)
    return DEFERRED


def run(job, command, directory=None, poll=1.0):
    lane = LANES[job]
    root = Path(directory or data_dir())
    mark = root / 'client-subtitles' / 'in-use.lock'
    folder = root / 'epg' / 'subtitle-gate'
    folder.mkdir(mode=0o700, exist_ok=True)
    held = folder / f'{job}.held'

    def must_wait():
        if not in_use(mark):
            return False
        if not held.exists():
            held.touch()
        return 0 <= time.time() - held.stat().st_mtime < HOLDS.get(job, HOLD_SECONDS)

    if must_wait():
        return deferred(job, 'subtitles_in_use', held)
    with (folder / f'{lane}.lock').open('a') as turn:
        if not take_turn(turn, TURNS.get(job, 0)):
            return deferred(job, 'other_guide_job_running')
        if must_wait():
            return deferred(job, 'subtitles_in_use', held)
        # A job that may run although subtitles are in use also runs to its end.
        overdue = in_use(mark)
        child = subprocess.Popen(command, start_new_session=True)
        while True:
            try:
                code = child.wait(poll)
                break
            except subprocess.TimeoutExpired:
                if not overdue and must_wait():
                    stop(child)
                    return deferred(job, 'stopped_for_subtitles', held)
            except BaseException:
                stop(child)
                raise
    held.unlink(missing_ok=True)
    return code if code >= 0 else 128 - code


if __name__ == '__main__':
    if len(sys.argv) < 4 or sys.argv[2] != '--':
        sys.exit(__doc__)
    sys.exit(run(sys.argv[1], sys.argv[3:]))
