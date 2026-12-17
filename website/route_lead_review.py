"""Administrator approval of replacement addresses that need a person's decision.

Addresses that carry an account token, use a bare IP address or come from an
origin outside the public-distributor list are never published automatically.
They wait here, grouped by origin, with a playback check and one captured frame.
Only addresses an administrator approves join their channel; withdrawing an
approval blocks the route again. Nothing is deleted.

Usage:
  python route_lead_review.py seed leads.json   # add or re-check candidates
  python route_lead_review.py notes notes.json  # record content observations
  python route_lead_review.py apply             # publish approvals (timer)
"""
import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

router = APIRouter()
BASE = Path(__file__).resolve().parent
STATUSES = ('pending', 'approved', 'rejected')
_TOKEN = re.compile(r'/[A-Za-z0-9_-]{12,}[,/]|[?&](?:token|username|password|user|pass|key|sign|auth)[a-z_]*=', re.I)
_HEADERS = {'Cache-Control': 'no-store', 'X-Robots-Tag': 'noindex, nofollow', 'X-Content-Type-Options': 'nosniff',
            'Referrer-Policy': 'no-referrer'}


def data_dir():
    return Path(os.environ.get('BOBTV_DATA_DIR', '/var/lib/bobtv'))


@contextmanager
def database(directory=None):
    directory = Path(directory or data_dir())
    conn = sqlite3.connect(directory / 'route_lead_review.sqlite3', timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('''CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY, grp TEXT NOT NULL, reason TEXT NOT NULL, channel_id TEXT NOT NULL,
            channel_name TEXT NOT NULL, url TEXT NOT NULL UNIQUE, source TEXT NOT NULL,
            playable INTEGER, checked_at INTEGER, frame TEXT, content TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending', decided_by TEXT, decided_at INTEGER,
            applied_at INTEGER, outcome TEXT NOT NULL DEFAULT '')''')
        with conn:
            yield conn
    finally:
        conn.close()


def group_of(url):
    host = (urlsplit(url).hostname or '').lower()
    if re.fullmatch(r'[\d.]+|[0-9a-f:]+', host):
        return 'bare IP'
    parts = host.split('.')
    return '.'.join(parts[-3:] if len(parts) > 2 and parts[-2] in ('co', 'com', 'net', 'org') else parts[-2:])


def reason_of(url):
    parts = urlsplit(url)
    if re.fullmatch(r'[\d.]+|[0-9a-f:]+', (parts.hostname or '').lower()):
        return 'bare_ip'
    return 'token' if _TOKEN.search(parts.path + '?' + parts.query) else 'unlisted_origin'


def capture_frame(url, target):
    """One frame from the stream, or None. Run with private addresses denied (see seed unit)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(['ffmpeg', '-nostdin', '-loglevel', 'error', '-y', '-rw_timeout', '15000000',
                        '-protocol_whitelist', 'http,https,tcp,tls,crypto,hls', '-user_agent', 'BobTV-Catalog/1.0',
                        '-i', url, '-frames:v', '1', '-vf', 'scale=480:-2', '-q:v', '5', str(target)],
                       timeout=45, check=True, capture_output=True)
        return target.name if target.stat().st_size else None
    except (OSError, subprocess.SubprocessError):
        return None


def seed(items, directory=None, *, verifier=None, framer=capture_frame, now=None):
    """Insert candidates (default pending) and refresh their playback check and frame."""
    if verifier is None:
        from add_route_leads import plays as verifier
    directory = Path(directory or data_dir())
    now = int(time.time()) if now is None else now
    frames = directory / 'route-lead-frames'

    def check(item):
        ok = verifier(item['url'])
        name = hashlib.sha256(item['url'].encode()).hexdigest()[:32] + '.jpg'
        return ok, (framer(item['url'], frames / name) if ok else None)

    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(check, items))
    with database(directory) as conn:
        for item, (ok, frame) in zip(items, results):
            conn.execute('INSERT OR IGNORE INTO leads(grp,reason,channel_id,channel_name,url,source) VALUES(?,?,?,?,?,?)',
                         (group_of(item['url']), reason_of(item['url']), item['channelId'], item.get('name') or item['channelId'],
                          item['url'], item['source']))
            conn.execute('UPDATE leads SET playable=?,checked_at=?,frame=? WHERE url=?', (int(ok), now, frame, item['url']))
    return {'checked': len(items), 'playable': sum(ok for ok, _ in results), 'frames': sum(bool(f) for _, f in results)}


def record_notes(notes, directory=None):
    with database(directory) as conn:
        for url, content in notes.items():
            conn.execute('UPDATE leads SET content=? WHERE url=?', (content[:200], url))
    return len(notes)


def decide(ids, status, actor, directory=None, now=None):
    if status not in STATUSES:
        raise ValueError('invalid_status')
    now = int(time.time()) if now is None else now
    with database(directory) as conn:
        changed = conn.execute(f"UPDATE leads SET status=?,decided_by=?,decided_at=?,outcome=CASE WHEN outcome LIKE 'skip:%' THEN '' ELSE outcome END WHERE status<>? AND id IN ({','.join('?' * len(ids))})",
                               (status, actor, now, status, *ids)).rowcount
    return changed


def apply(directory=None, now=None):
    """Publish approved addresses and block withdrawn ones, under the catalogue lock."""
    from add_route_leads import add
    from catalog_inventory import database as inventory
    from market_review_admin import catalog_lock
    directory = Path(directory or data_dir())
    now = int(time.time()) if now is None else now
    done = {'added': 0, 'withdrawn': 0, 'skipped': 0}
    with database(directory) as review:
        todo = review.execute("SELECT * FROM leads WHERE (status='approved' AND applied_at IS NULL AND outcome NOT LIKE 'skip:%') "
                              "OR (status<>'approved' AND applied_at IS NOT NULL)").fetchall()
        if not todo:
            return done
        with catalog_lock(directory), inventory(directory, timeout=300) as conn:
            conn.execute('BEGIN IMMEDIATE')
            outcomes = []
            for row in todo:
                digest = hashlib.sha256(row['url'].encode()).hexdigest()
                if row['status'] == 'approved':
                    outcome = add(conn, {'channelId': row['channel_id'], 'url': row['url'], 'source': row['source']}, now,
                                  reason='administrator-approved-lead', check_origin=False)
                    if outcome == 'already_known':
                        # An earlier approval may have been withdrawn: unblock only a route of this channel.
                        owner = conn.execute('SELECT channel_id FROM catalog_channel_routes WHERE digest=?', (digest,)).fetchone()
                        if owner and owner[0] == row['channel_id']:
                            conn.execute('UPDATE routes SET blocked=0,revision=revision+1 WHERE digest=? AND deleted=0', (digest,))
                            outcome = 'added'
                    done['added' if outcome == 'added' else 'skipped'] += 1
                    outcomes.append((now, outcome, row['id']) if outcome == 'added' else (None, 'skip:' + outcome, row['id']))
                else:
                    conn.execute('UPDATE routes SET blocked=1,revision=revision+1 WHERE digest=?', (digest,))
                    done['withdrawn'] += 1
                    outcomes.append((None, 'withdrawn', row['id']))
            conn.commit()
        review.executemany('UPDATE leads SET applied_at=?,outcome=? WHERE id=?', outcomes)
    return done


def _admin(request):
    from accounts import current
    # Only the listed administrators, and only in a session opened through single sign-on.
    return current(request, admin=True, sso=True)


def _public(row):
    return {'id': row['id'], 'group': row['grp'], 'reason': row['reason'], 'channelId': row['channel_id'],
            'channel': row['channel_name'], 'url': row['url'], 'source': row['source'], 'playable': row['playable'],
            'checkedAt': row['checked_at'], 'frame': bool(row['frame']), 'content': row['content'], 'status': row['status'],
            'decidedBy': row['decided_by'], 'decidedAt': row['decided_at'], 'published': row['applied_at'] is not None,
            'outcome': row['outcome']}


class Decision(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=1000)
    status: str


def _csp(auth_domain=None):
    # The Firebase web SDK signs in through Google in a popup from the shared project's auth domain.
    from accounts import firebase_web_config
    if auth_domain is None:
        auth_domain = (firebase_web_config() or {}).get('authDomain', '')
    frame = f" frame-src https://{auth_domain};" if re.fullmatch(r'[a-z0-9.-]+', auth_domain) else ''
    return ("default-src 'none'; script-src 'self' https://www.gstatic.com https://apis.google.com; style-src 'self'; "
            "img-src 'self' data: https://*.googleusercontent.com; "
            "connect-src 'self' https://identitytoolkit.googleapis.com https://securetoken.googleapis.com https://www.googleapis.com;"
            f"{frame} base-uri 'none'; frame-ancestors 'none'; form-action 'self'")


@router.get('/admin/route-leads')
def page():
    return FileResponse(BASE / 'route_lead_review.html', headers={**_HEADERS, 'Content-Security-Policy': _csp()})


@router.get('/admin/route-leads.js')
def script():
    return FileResponse(BASE / 'route_lead_review.js', media_type='text/javascript', headers={'Cache-Control': 'no-store'})


@router.get('/admin/route-leads.css')
def style():
    return FileResponse(BASE / 'route_lead_review.css', media_type='text/css')


@router.get('/api/v1/admin/route-leads')
def list_leads(request: Request, response: Response):
    _admin(request)
    response.headers['Cache-Control'] = 'no-store'
    with database() as conn:
        return {'leads': [_public(row) for row in conn.execute('SELECT * FROM leads ORDER BY grp, channel_name, id')]}


@router.post('/api/v1/admin/route-leads/decision')
def post_decision(body: Decision, request: Request):
    actor = _admin(request)
    try:
        return {'changed': decide(body.ids, body.status, actor['email'])}
    except ValueError:
        raise HTTPException(422, 'invalid_status') from None


@router.get('/api/v1/admin/route-leads/{lead_id}/frame')
def frame(lead_id: int, request: Request):
    _admin(request)
    with database() as conn:
        row = conn.execute('SELECT frame FROM leads WHERE id=?', (lead_id,)).fetchone()
    if not row or not row['frame'] or '/' in row['frame']:
        raise HTTPException(404)
    return FileResponse(data_dir() / 'route-lead-frames' / row['frame'], media_type='image/jpeg', headers=_HEADERS)


@router.get('/api/v1/admin/route-leads.csv')
def export(request: Request):
    _admin(request)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(['分组', '原因', '频道', '频道ID', '地址', '来源', '复测能播', '画面', '状态', '已发布', '核准人', '结果'])
    with database() as conn:
        for row in conn.execute('SELECT * FROM leads ORDER BY grp, channel_name, id'):
            writer.writerow([row['grp'], row['reason'], row['channel_name'], row['channel_id'], row['url'], row['source'],
                             {1: '是', 0: '否'}.get(row['playable'], ''), row['content'], row['status'],
                             '是' if row['applied_at'] else '否', row['decided_by'] or '', row['outcome']])
    return Response('﻿' + out.getvalue(), media_type='text/csv; charset=utf-8',
                    headers={**_HEADERS, 'Content-Disposition': 'attachment; filename="route-leads.csv"'})


if __name__ == '__main__':
    command = sys.argv[1] if len(sys.argv) > 1 else ''
    if command == 'seed':
        print(json.dumps(seed(json.loads(Path(sys.argv[2]).read_text(encoding='utf-8')))))
    elif command == 'notes':
        print(record_notes(json.loads(Path(sys.argv[2]).read_text(encoding='utf-8'))))
    elif command == 'apply':
        print(json.dumps(apply()))
    else:
        sys.exit(__doc__)
