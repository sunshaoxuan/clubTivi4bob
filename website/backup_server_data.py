"""Online SQLite backups and the exact currently published immutable catalog."""
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path


def backup(directory, *, retain=1):
    if type(retain) is not int or not 0 <= retain <= 7:
        raise ValueError('Backup retention must be between 0 and 7')
    directory = Path(directory).resolve()
    destination = directory / 'backups'
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (destination / '.backup.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for path in destination.iterdir():
            if path.is_dir() and not path.is_symlink() and re.fullmatch(r'\.pending-[a-z0-9_]{8}', path.name):
                shutil.rmtree(path)
        prune_history(destination, max(0, retain))
        return verify_backup(directory, destination, retain)


def prune_history(destination, retain):
    history = sorted(
        path for path in destination.iterdir()
        if not path.is_symlink() and path.is_dir()
        and re.fullmatch(r'server-\d{8}T\d{12}Z', path.name)
        and (path / 'verified.json').is_file()
    )
    for path in history[:max(0, len(history) - retain)]:
        shutil.rmtree(path)


def verify_backup(directory, destination, retain):
    temporary = Path(tempfile.mkdtemp(prefix='.pending-', dir=destination))
    report = {'createdAt': datetime.now(timezone.utc).isoformat(), 'databases': [], 'catalog': None}
    try:
        for path in sorted(directory.glob('*.sqlite3')):
            # Account data has separate private backups with bounded retention.
            if path.name == 'accounts.sqlite3': continue
            if path.is_symlink() or not path.is_file(): continue
            target = temporary / path.name
            source = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=30)
            replica = sqlite3.connect(target)
            try:
                source.backup(replica, pages=512, sleep=.05)
                if replica.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                    raise ValueError('Unreadable database backup')
            finally:
                source.close()
                replica.close()
            target.chmod(0o600)
            report['databases'].append(path.name)
        manifest = directory / 'channel-catalog' / 'manifest.json'
        if manifest.is_file():
            raw = manifest.read_bytes()
            value = json.loads(raw)
            digest = value['sha256']
            if not re.fullmatch(r'[a-f0-9]{64}', digest): raise ValueError('Invalid snapshot identity')
            snapshot = manifest.parent / 'snapshots' / (digest + '.json.gz')
            if snapshot.is_symlink(): raise ValueError('Invalid snapshot path')
            if snapshot.stat().st_size != value['compressedBytes']: raise ValueError('Invalid snapshot size')
            data = snapshot.read_bytes()
            if hashlib.sha256(data).hexdigest() != digest: raise ValueError('Invalid snapshot checksum')
            catalog = temporary / 'channel-catalog'
            (catalog / 'snapshots').mkdir(parents=True)
            (catalog / 'manifest.json').write_bytes(raw)
            (catalog / 'snapshots' / snapshot.name).write_bytes(data)
            report['catalog'] = {'version':value['version'], 'sha256':digest}
        if not report['databases']: raise ValueError('No databases to back up')
        (temporary / 'verified.json').write_text(json.dumps(report))
        if retain == 0:
            return {'backup': None, **report}
        name = 'server-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        os.replace(temporary, destination / name)
        prune_history(destination, retain)
        return {'backup':str(destination / name), **report}
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)


if __name__ == '__main__':
    data = Path(os.environ.get('BOBTV_DATA_DIR', Path(__file__).parent / 'data'))
    retention = int(os.environ.get('BOBTV_SERVER_BACKUP_RETENTION', '0'))
    print(json.dumps(backup(data, retain=retention)))
