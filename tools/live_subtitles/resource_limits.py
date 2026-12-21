"""Admission and cleanup shared by subtitle discovery workers."""
import fcntl
import json
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path


class DiscoveryDeferred(RuntimeError):
    pass


class BoundedExecutor:
    def __init__(self, workers, queued, name):
        self.executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix=name)
        self.slots = threading.BoundedSemaphore(workers + queued)

    def submit(self, function, *args, **kwargs):
        if not self.slots.acquire(blocking=False):
            raise DiscoveryDeferred('subtitle_queue_full')
        try:
            future = self.executor.submit(function, *args, **kwargs)
        except BaseException:
            self.slots.release()
            raise
        future.add_done_callback(lambda _: self.slots.release())
        return future


DISCOVERY = BoundedExecutor(4, 8, 'subtitle-discovery')
WORKSPACE_BYTES = 64 * 1024 * 1024
WORKSPACE_FILES = 512
_workspace_writes = {}
_workspace_lock = threading.Lock()


# Address space, not resident memory: a film with many editions needs about 101 MiB.
PROVIDER_MEMORY_LIMIT = 160 * 1024 * 1024
SERVICE_MEMORY_LIMIT = 512 * 1024 * 1024
SERVICE_MEMORY_RESERVE = 64 * 1024 * 1024


def ensure_discovery_headroom(cgroup_mount=Path('/sys/fs/cgroup'), membership=Path('/proc/self/cgroup')):
    """Use the current service's accounting, which includes children and page cache."""
    try:
        group = next(line[3:] for line in membership.read_text().splitlines() if line.startswith('0::'))
    except (OSError, StopIteration):
        if Path('/run/systemd/system').is_dir():
            raise DiscoveryDeferred('subtitle_memory_accounting_unavailable') from None
        return
    directory = cgroup_mount / group.lstrip('/')
    try:
        current = int((directory / 'memory.current').read_text())
        configured = (directory / 'memory.max').read_text().strip()
    except (OSError, ValueError):
        if Path('/run/systemd/system').is_dir():
            raise DiscoveryDeferred('subtitle_memory_accounting_unavailable') from None
        return
    ceiling = min(SERVICE_MEMORY_LIMIT, int(configured)) if configured.isdecimal() else SERVICE_MEMORY_LIMIT
    if current + PROVIDER_MEMORY_LIMIT + SERVICE_MEMORY_RESERVE > ceiling:
        raise DiscoveryDeferred('subtitle_service_memory_pressure')


class InUse:
    """Tell the guide jobs that someone is using subtitles, so that they stay away.

    The mark is a lock on a file. It cannot outlive this process, however it ends.
    website/epg_subtitle_gate.py reads it.
    """
    LINGER_SECONDS = 60

    def __init__(self, path):
        self.path, self.lock = path, threading.Lock()
        self.file, self.used = None, 0

    def touch(self):
        with self.lock:
            self.used = time.monotonic()
            if self.file is None:
                file = self.path.open('a')
                try:
                    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    # A job is reading the mark at this moment. The next second will do.
                    file.close()
                else:
                    self.file = file

    def expire(self):
        with self.lock:
            if self.file and time.monotonic() - self.used > self.LINGER_SECONDS:
                self.file.close()
                self.file = None


def write_workspace(path, data, writer=None):
    """Charge writes before they touch disk, including temporary atomic copies."""
    write = writer or (lambda target, body: target.write_bytes(body))
    with _workspace_lock:
        usage = _workspace_writes.get(path.parent)
        if usage is not None:
            if usage[0] + len(data) > WORKSPACE_BYTES or usage[1] >= WORKSPACE_FILES:
                raise DiscoveryDeferred('subtitle_workspace_budget')
            usage[0] += len(data)
            usage[1] += 1
    write(path, data)


def write_workspace_text(path, text):
    write_workspace(path, text.encode('utf-8'))


def audit_legacy_workspaces(root, *, scan_limit=4096):
    """Inventory old layouts. Unleased directories require a drained service for removal."""
    from itertools import chain
    report = dict(legacyWorkspaces=0, entriesScanned=0, legacyScanLimited=False)
    folders = chain((root,), (entry for entry in root.iterdir() if entry.is_dir() and not entry.is_symlink()))
    for folder in folders:
        if report['entriesScanned'] >= scan_limit:
            report['legacyScanLimited'] = True
            break
        report['entriesScanned'] += 1
        discovery = folder / 'discovery'
        if not discovery.is_dir() or discovery.is_symlink():
            continue
        for entry in discovery.iterdir():
            if report['entriesScanned'] >= scan_limit:
                report['legacyScanLimited'] = True
                return report
            report['entriesScanned'] += 1
            if re.fullmatch(r'[0-9a-f]{32}', entry.name) and entry.is_dir() and not entry.is_symlink():
                report['legacyWorkspaces'] += 1
    return report


def collect_workspaces(root, slots=4):
    """Reclaim only directories whose process-owned slot lock is available."""
    if not root.is_dir():
        return 0
    removed = 0
    for index in range(slots):
        with (root / f'slot-{index}.lock').open('a') as lease:
            try:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            directory = root / f'slot-{index}'
            if directory.is_dir() and not directory.is_symlink():
                shutil.rmtree(directory)
                removed += 1
    return removed


@contextmanager
def workspace(root, slots=4):
    """Use a process-owned lease per slot. A crashed owner releases its lock."""
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    for index in range(slots):
        with (root / f'slot-{index}.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            directory = root / f'slot-{index}'
            if directory.exists():
                shutil.rmtree(directory)
            directory.mkdir(mode=0o700)
            with _workspace_lock:
                _workspace_writes[directory] = [0, 0]
            try:
                yield directory
            finally:
                with _workspace_lock:
                    del _workspace_writes[directory]
                shutil.rmtree(directory)
            return
    raise DiscoveryDeferred('subtitle_workspaces_busy')


def clock_event(root, kind, facts, *, max_bytes=4 * 1024 * 1024, max_age=86400, copies=3):
    """Serialize rotation and writes across processes. Session tokens are private."""
    safe = {key: value for key, value in facts.items() if key not in {'session'}}
    line = (json.dumps(dict(event=kind, wall=time.time(), **safe)) + '\n').encode()
    if len(line) > min(max_bytes, 16384):
        return
    path = root / 'client-clock-events.jsonl'
    with path.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists():
            stat = path.stat()
            with path.open('rb') as current:
                try:
                    oldest = float(json.loads(current.readline(16385))['wall'])
                except (ValueError, TypeError, KeyError):
                    oldest = stat.st_mtime
            if stat.st_size + len(line) > max_bytes or time.time() - oldest >= max_age:
                for index in range(copies - 1, 0, -1):
                    previous = path.with_suffix(f'.jsonl.{index}')
                    if previous.exists():
                        previous.replace(path.with_suffix(f'.jsonl.{index + 1}'))
                path.replace(path.with_suffix('.jsonl.1'))
        with path.open('ab') as output:
            output.write(line)
