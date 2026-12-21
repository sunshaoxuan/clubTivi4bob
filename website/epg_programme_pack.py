"""Programmes of one publication, stored so that single channels can be read.

A client keeps the channel list and asks for the programmes of the channels it is
showing. The complete snapshot stays only for released clients that need it.
"""
from collections import defaultdict
from contextlib import closing
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import zlib

KEY = re.compile(r'[a-f0-9]{32}')
MAX_CHANNELS = 48
KEEP = 2  # a request may still be reading the publication that was just replaced


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()


def channel_key(identity):
    """Catalog IDs may hold any character; requests name a channel by this digest."""
    return hashlib.sha256(identity.encode()).hexdigest()[:32]


def channel_list(payload):
    """Everything but the programmes. Its digest changes only when the channels do."""
    return gzip.compress(encode({'schemaVersion': 1, 'channels': payload['channels'],
                                 'dataAttributions': payload['dataAttributions']}), mtime=0)


def pack_path(directory, digest):
    return Path(directory) / 'programmes' / (digest + '.sqlite3')


def write_pack(directory, digest, payload):
    target = pack_path(directory, digest)
    target.parent.mkdir(parents=True, exist_ok=True)
    rows = defaultdict(list)
    for programme in payload['programmes']:
        rows[programme['channelId']].append(programme)
    descriptor, temporary = tempfile.mkstemp(prefix='.pack-', dir=target.parent)
    os.close(descriptor)
    try:
        with closing(sqlite3.connect(temporary)) as conn, conn:
            conn.execute('PRAGMA journal_mode=OFF')
            conn.execute('CREATE TABLE meta (version TEXT NOT NULL)')
            conn.execute('INSERT INTO meta VALUES(?)', (payload['version'],))
            conn.execute('CREATE TABLE programmes (key TEXT PRIMARY KEY, body BLOB NOT NULL) WITHOUT ROWID')
            conn.executemany('INSERT INTO programmes VALUES(?,?)', (
                (channel_key(identity), zlib.compress(encode(identity) + b':' + encode(items)))
                for identity, items in sorted(rows.items())))
        os.chmod(temporary, 0o644)
        if hasattr(os, 'geteuid') and os.geteuid() == 0:
            owner = target.parent.stat()
            os.chown(temporary, owner.st_uid, owner.st_gid)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def prune_packs(directory, active):
    """The active publication and the one before it are the only ones ever read."""
    folder = Path(directory) / 'programmes'
    if not folder.is_dir():
        return
    others = sorted((p for p in folder.iterdir() if p.name != active + '.sqlite3' and p.is_file()),
                    key=lambda p: p.stat().st_mtime, reverse=True)
    for path in others[KEEP - 1:]:
        path.unlink(missing_ok=True)


def read_programmes(directory, digest, keys):
    """Compressed response for the requested channels; an unknown channel is left out."""
    path = pack_path(directory, digest)
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError(path)
    # A published pack is never changed in place.
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)) as conn:
        version = conn.execute('SELECT version FROM meta').fetchone()[0]
        marks = ','.join('?' * len(keys))
        bodies = [zlib.decompress(body) for (body,) in conn.execute(
            f'SELECT body FROM programmes WHERE key IN ({marks}) ORDER BY key', keys)]
    raw = b'{"programmes":{' + b','.join(bodies) + b'},"schemaVersion":1,"version":' + encode(version) + b'}'
    return gzip.compress(raw, 5, mtime=0)
