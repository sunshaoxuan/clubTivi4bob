"""Queue hints for existing public routes. Requests never perform discovery."""
from contextlib import closing
from functools import lru_cache
import json
from pathlib import Path
import re
import sqlite3
import time

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from catalog_inventory import DATA
from epg_channel_research_worker import load_targets
from epg_ingest import EpgError
import epg_channel_research as queue

router = APIRouter()
TTL = 86400
ID = re.compile(r'[A-Za-z0-9_-]{1,128}')


@lru_cache(maxsize=2)
def known_routes(data_dir, version):
    manifest, channels, paths = load_targets(data_dir)
    if manifest['version'] != version:
        raise ValueError('catalog_changed')
    return {(c['id'], r['id']): queue.target_hash(c, paths[c['id']])
            for c in channels for r in c.get('routes', [])}


def record(directory, channel_id, identity, now):
    with closing(sqlite3.connect(directory / 'playback-demand.sqlite3', timeout=1)) as conn, conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS demand (
            channel_id TEXT PRIMARY KEY, identity_hash TEXT NOT NULL, requested_at INTEGER NOT NULL,
            consumed INTEGER NOT NULL DEFAULT 0)''')
        conn.execute('DELETE FROM demand WHERE requested_at<=?', (now - TTL,))
        conn.execute('''INSERT INTO demand(channel_id,identity_hash,requested_at) VALUES(?,?,?)
            ON CONFLICT(channel_id) DO UPDATE SET identity_hash=excluded.identity_hash,
            requested_at=excluded.requested_at,consumed=0 WHERE demand.identity_hash<>excluded.identity_hash''',
            (channel_id, identity, now))


def select(directory, conn, manifest, channels, paths, protected, handled, now):
    if directory is None or not (directory / 'playback-demand.sqlite3').is_file():
        return None
    path = directory / 'playback-demand.sqlite3'
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as hints:
            rows = hints.execute('SELECT channel_id,identity_hash FROM demand WHERE consumed=0 '
                                 'AND requested_at>? ORDER BY requested_at,channel_id', (now - TTL,)).fetchall()
    except sqlite3.Error:
        return None
    for cid, identity in rows:
        channel = channels.get(cid)
        if channel is None or cid in protected or cid in handled or queue.target_hash(channel, paths[cid]) != identity:
            continue
        row = conn.execute('SELECT * FROM epg_channel_research_jobs WHERE channel_id=?', (cid,)).fetchone()
        if row is None:
            queue.enqueue(conn, channel, manifest['version'], paths[cid], now)
            row = conn.execute('SELECT * FROM epg_channel_research_jobs WHERE channel_id=?', (cid,)).fetchone()
        if row and row['identity_hash'] == identity and row['active'] and row['next_retry'] <= now and row['lease_until'] <= now:
            return row
    return None


def consume(directory, row):
    try:
        with closing(sqlite3.connect(directory / 'playback-demand.sqlite3', timeout=1)) as conn, conn:
            conn.execute('UPDATE demand SET consumed=1 WHERE channel_id=? AND identity_hash=?',
                         (row['channel_id'], row['identity_hash']))
    except sqlite3.Error:
        pass  # The regular channel retry floor still applies.


@router.post('/api/v1/epg-demand', status_code=202)
async def enqueue(request: Request):
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > 384:
            raise HTTPException(413)
    try:
        payload = json.loads(raw)
        if set(payload) != {'channelId', 'routeId'} or not all(
                isinstance(v, str) and ID.fullmatch(v) for v in payload.values()):
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(422, 'invalid_epg_demand') from None

    def accept():
        data_dir = Path(DATA)
        try:
            with (data_dir / 'channel-catalog/manifest.json').open('rb') as file:
                manifest = json.loads(file.read(32769))
            identity = known_routes(data_dir, manifest['version']).get(
                (payload['channelId'], payload['routeId']))
            if identity is not None:
                record(data_dir / 'epg', payload['channelId'], identity, int(time.time()))
        except (OSError, EpgError, sqlite3.Error, ValueError, KeyError):
            raise HTTPException(503, 'epg_demand_unavailable') from None

    await run_in_threadpool(accept)
    return Response(status_code=202, headers={'Cache-Control': 'no-store'})
