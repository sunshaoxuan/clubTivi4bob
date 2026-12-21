"""Coordinate immutable snapshot publishers, downloads and historical cleanup."""
from contextlib import closing, contextmanager
import fcntl
import os
from pathlib import Path
import re
import sqlite3
import time

from fastapi.responses import FileResponse

CLIENT_GRACE_SECONDS = 7 * 86400
DIGEST_FILE = re.compile(r'([a-f0-9]{64})\.json\.gz')


@contextmanager
def publication_lock(directory, *, nonblocking=False):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / 'publish.lock').open('a') as lease:
        fcntl.flock(lease, fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0))
        yield


class SnapshotResponse(FileResponse):
    """Hold a shared lease until ASGI has finished sending the file."""
    def __init__(self, path, **kwargs):
        lease = path.open('rb')
        try:
            fcntl.flock(lease, fcntl.LOCK_SH)
            held = os.fstat(lease.fileno())
            current = path.lstat()
            if path.is_symlink() or (held.st_dev, held.st_ino) != (current.st_dev, current.st_ino):
                raise FileNotFoundError(path)
            # Linux can reopen the leased inode even if a publisher replaces
            # the name with a repaired copy while the response is in flight.
            fd_path = Path('/proc/self/fd') / str(lease.fileno())
            super().__init__(fd_path if fd_path.exists() else path, stat_result=held, **kwargs)
        except BaseException:
            lease.close()
            raise
        self.lease = lease

    async def __call__(self, scope, receive, send):
        try:
            # Keep ownership of the file until its bytes have been sent.
            extensions = {k: v for k, v in scope.get('extensions', {}).items()
                          if k != 'http.response.pathsend'}
            await super().__call__({**scope, 'extensions': extensions}, receive, send)
        finally:
            self.lease.close()


def initialize(db):
    db.execute('CREATE TABLE IF NOT EXISTS inactive (digest TEXT PRIMARY KEY, since INTEGER NOT NULL)')


def mark_activated(directory, digest):
    """Clear any old retirement when a previously seen digest is activated again."""
    path = directory / 'snapshot-retention.sqlite3'
    if path.exists():
        with closing(sqlite3.connect(path)) as db, db:
            initialize(db)
            db.execute('DELETE FROM inactive WHERE digest=?', (digest,))


def collect(directory, active_digest, *, now=None, limit=64, byte_limit=128 * 1024 * 1024):
    directory = Path(directory)
    now = int(time.time() if now is None else now)
    report = {'files': 0, 'bytes': 0, 'reason': 'completed'}
    if not (directory / 'snapshots').is_dir():
        return report
    try:
        with publication_lock(directory, nonblocking=True):
            active = active_digest()
            # A publication may consist of several files, each of them still in use.
            active = {active} if active is None or isinstance(active, str) else set(active)
            with closing(sqlite3.connect(directory / 'snapshot-retention.sqlite3')) as db, db:
                initialize(db)
                db.executemany('DELETE FROM inactive WHERE digest=?', [(digest,) for digest in active])
                for path in sorted((directory / 'snapshots').iterdir()):
                    match = DIGEST_FILE.fullmatch(path.name)
                    if match is None or path.is_symlink() or not path.is_file():
                        continue
                    digest = match[1]
                    if digest not in active:
                        db.execute('INSERT OR IGNORE INTO inactive VALUES (?, ?)', (digest, now))
                budget = db.execute('SELECT digest FROM inactive WHERE since<=? ORDER BY since,digest LIMIT ?',
                                    (now - CLIENT_GRACE_SECONDS, limit)).fetchall()
                for (digest,) in budget:
                    path = directory / 'snapshots' / (digest + '.json.gz')
                    if path.is_file() and not path.is_symlink():
                        with path.open('rb') as lease:
                            try:
                                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            except BlockingIOError:
                                report['reason'] = 'publisher_or_reader_active'
                                continue
                            size = os.fstat(lease.fileno()).st_size
                            if report['bytes'] + size > byte_limit:
                                report['reason'] = 'byte_limit'
                                break
                            path.unlink()
                            report['files'] += 1
                            report['bytes'] += size
                    db.execute('DELETE FROM inactive WHERE digest=?', (digest,))
    except BlockingIOError:
        report['reason'] = 'publisher_or_reader_active'
    return report
