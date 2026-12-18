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
  python route_lead_review.py sample            # take requested samples (path unit)
  python route_lead_review.py status            # where each approved address stands

Each approved address moves through three places: this review database, the
route inventory (written by ``apply``) and the catalogue snapshot clients
download (written by the catalogue timer). ``route_states`` reports all three.
"""
import csv
import gzip
import hashlib
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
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
        # An empty channel_id proposes a new channel, which needs its group and guide id.
        columns = {row[1] for row in conn.execute('PRAGMA table_info(leads)')}
        for name, kind in (('channel_group', 'TEXT'), ('epg_id', 'TEXT'), ('sample_state', 'TEXT'), ('sample_requested', 'INTEGER'),
                           ('sampled_at', 'INTEGER'), ('sample', 'TEXT'), ('sample_frames', 'INTEGER'), ('sample_clip', 'INTEGER')):
            if name not in columns:
                conn.execute(f'ALTER TABLE leads ADD COLUMN {name} {kind}')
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
                        '-threads', '1', '-i', url, '-frames:v', '1', '-vf', "scale='min(960,iw)':-2", '-q:v', '4', str(target)],
                       timeout=45, check=True, capture_output=True)
        return target.name if target.stat().st_size else None
    except (OSError, subprocess.SubprocessError):
        return None


def seed(items, directory=None, *, verifier=None, framer=capture_frame, now=None, workers=6):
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

    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(check, items))
    with database(directory) as conn:
        for item, (ok, frame) in zip(items, results):
            conn.execute('INSERT OR IGNORE INTO leads(grp,reason,channel_id,channel_name,url,source,channel_group,epg_id) VALUES(?,?,?,?,?,?,?,?)',
                         (group_of(item['url']), reason_of(item['url']), item['channelId'], item.get('name') or item['channelId'],
                          item['url'], item['source'], item.get('group'), item.get('epgId')))
            conn.execute('UPDATE leads SET playable=?,checked_at=?,frame=? WHERE url=?', (int(ok), now, frame, item['url']))
    return {'checked': len(items), 'playable': sum(ok for ok, _ in results), 'frames': sum(bool(f) for _, f in results)}


SAMPLE_SECONDS = 15
SAMPLE_FRAMES = 6
SAMPLE_QUEUE = 40
SAMPLE_EXPIRES = 1800   # a request nobody finished by then may be made again


def capture_sample(url, folder, name):
    """(pictures, clip) from about fifteen seconds of the stream. Run with private addresses denied."""
    folder.mkdir(parents=True, exist_ok=True)
    clip = folder / f'{name}.mp4'
    try:
        # Without -map ffmpeg takes the sharpest picture a multi-quality playlist offers.
        done = subprocess.run(
            ['ffmpeg', '-nostdin', '-loglevel', 'error', '-y', '-rw_timeout', '15000000',
             '-protocol_whitelist', 'http,https,tcp,tls,crypto,hls', '-user_agent', 'BobTV-Catalog/1.0',
             '-threads', '1', '-t', str(SAMPLE_SECONDS), '-i', url,
             '-sn', '-dn', '-vf', "scale='min(960,iw)':-2,fps=15,format=yuv420p", '-c:v', 'libx264', '-preset', 'veryfast',
             '-crf', '27', '-threads', '1', '-c:a', 'aac', '-ac', '2', '-b:a', '96k', '-movflags', '+faststart', str(clip),
             '-an', '-sn', '-dn', '-vf', f"fps={SAMPLE_FRAMES}/{SAMPLE_SECONDS},scale='min(1280,iw)':-2", '-frames:v', str(SAMPLE_FRAMES),
             '-q:v', '3', str(folder / f'{name}-%d.jpg')], timeout=100, capture_output=True).returncode == 0
    except (OSError, subprocess.SubprocessError):
        done = False
    if not done or not clip.is_file() or clip.stat().st_size < 2000:
        clip.unlink(missing_ok=True)
    pictures = 0
    while (picture := folder / f'{name}-{pictures + 1}.jpg').is_file() and picture.stat().st_size:
        pictures += 1
    return pictures, clip.is_file()


def _sample_active(row, now):
    return row['sample_state'] in ('queued', 'running') and now - (row['sample_requested'] or 0) < SAMPLE_EXPIRES


def request_sample(lead_id, directory=None, now=None):
    """Queue one address; the file wakes bobtv-route-sample.path. The web service never opens streams."""
    directory = Path(directory or data_dir())
    now = int(time.time()) if now is None else now
    with database(directory) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT * FROM leads WHERE id=?', (lead_id,)).fetchone()
        if not row:
            raise LookupError('not_found')
        if not _sample_active(row, now):
            waiting = conn.execute("SELECT count(*) FROM leads WHERE sample_state IN ('queued','running') AND sample_requested>?",
                                   (now - SAMPLE_EXPIRES,)).fetchone()[0]
            if waiting >= SAMPLE_QUEUE:
                raise OverflowError('sample_queue_full')
            conn.execute("UPDATE leads SET sample_state='queued',sample_requested=? WHERE id=?", (now, lead_id))
    wake = directory / 'maintenance' / 'sample-requested'
    wake.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
    wake.touch()


def take_samples(directory=None, *, sampler=capture_sample, verifier=None):
    """Work through the queue. Only one instance runs; a failed sample keeps the earlier pictures."""
    if verifier is None:
        from add_route_leads import plays as verifier
    directory = Path(directory or data_dir())
    folder = directory / 'route-lead-frames'
    # Removed first: a request made from here on recreates it and starts another run.
    (directory / 'maintenance' / 'sample-requested').unlink(missing_ok=True)
    with database(directory) as conn:
        conn.execute("UPDATE leads SET sample_state='failed' WHERE sample_state='running'")
    done = {'sampled': 0, 'failed': 0}

    def work():
        while True:
            with database(directory) as conn:
                conn.execute('BEGIN IMMEDIATE')
                row = conn.execute("SELECT * FROM leads WHERE sample_state='queued' ORDER BY sample_requested,id LIMIT 1").fetchone()
                if not row:
                    return
                conn.execute("UPDATE leads SET sample_state='running' WHERE id=?", (row['id'],))
            now = int(time.time())
            name = f"{hashlib.sha256(row['url'].encode()).hexdigest()[:32]}-{now}"
            pictures, clip = sampler(row['url'], folder, name)
            good = bool(pictures or clip)
            playable = 1 if good else int(bool(verifier(row['url'])))
            with database(directory) as conn:
                if good:
                    conn.execute("UPDATE leads SET sample_state='ok',sampled_at=?,sample=?,sample_frames=?,sample_clip=?,playable=1,checked_at=? WHERE id=?",
                                 (now, name, pictures, int(clip), now, row['id']))
                else:
                    conn.execute("UPDATE leads SET sample_state='failed',playable=?,checked_at=? WHERE id=?", (playable, now, row['id']))
            if good and row['sample'] and row['sample'] != name:
                for old in folder.glob(row['sample'] + '*'):
                    old.unlink(missing_ok=True)
            with lock:
                done['sampled' if good else 'failed'] += 1

    lock = threading.Lock()
    with ThreadPoolExecutor(2) as pool:
        for job in [pool.submit(work) for _ in range(2)]:
            job.result()
    return done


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
                    outcome = add(conn, {'channelId': row['channel_id'], 'url': row['url'], 'source': row['source'],
                                         'name': row['channel_name'], 'group': row['channel_group'] or '其他', 'epgId': row['epg_id']}, now,
                                  reason='administrator-approved-lead', check_origin=False)
                    if outcome == 'already_known':
                        # An earlier approval may have been withdrawn: unblock only a route of this channel.
                        owner = conn.execute('SELECT channel_id FROM catalog_channel_routes WHERE digest=?', (digest,)).fetchone()
                        if owner and owner[0] == row['channel_id'] or not row['channel_id'] and row['outcome'] == 'withdrawn':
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


# Where an approved address stands, from earliest to latest step.
STAGES = ('awaiting_apply', 'skipped', 'missing', 'blocked', 'in_inventory', 'live')
_published = {'sha256': None, 'routes': {}, 'version': None, 'generatedAt': None}
_published_lock = threading.Lock()


def published_routes(directory=None):
    """URL -> (catalogue channel id, route id) in the snapshot clients currently download."""
    root = Path(directory or data_dir()) / 'channel-catalog'
    try:
        manifest = json.loads((root / 'manifest.json').read_text(encoding='utf-8'))
        name = str(manifest['snapshotUrl']).rsplit('/', 1)[-1]
    except (OSError, ValueError, KeyError, TypeError):
        return {'version': None, 'generatedAt': None, 'routes': {}}
    with _published_lock:
        if _published['sha256'] != manifest.get('sha256') or not manifest.get('sha256'):
            try:
                with gzip.open(root / 'snapshots' / name) as handle:
                    snapshot = json.load(handle)
            except (OSError, ValueError):
                return {'version': None, 'generatedAt': None, 'routes': {}}
            _published.update(sha256=manifest.get('sha256'), version=manifest.get('version'),
                              generatedAt=manifest.get('generatedAt'),
                              routes={route.get('url'): (channel.get('id'), route.get('id'))
                                      for channel in snapshot.get('channels') or [] for route in channel.get('routes') or []})
        return {'version': _published['version'], 'generatedAt': _published['generatedAt'], 'routes': _published['routes']}


def route_states(rows, directory=None):
    """Lead id -> where that approved address stands in the inventory and the live catalogue."""
    directory = Path(directory or data_dir())
    approved = [row for row in rows if row['status'] == 'approved']
    states, live = {}, published_routes(directory)
    inventory = {}
    path = directory / 'channel_inventory.sqlite3'
    if approved and path.is_file():
        conn = sqlite3.connect(f'file:{path.as_posix()}?mode=ro', uri=True, timeout=30)
        try:
            for row in approved:
                digest = hashlib.sha256(row['url'].encode()).hexdigest()
                found = conn.execute('SELECT r.blocked,r.deleted,m.channel_id,m.state FROM routes r '
                                     'LEFT JOIN catalog_channel_routes m USING(digest) WHERE r.digest=?', (digest,)).fetchone()
                if found:
                    inventory[row['id']] = found
        finally:
            conn.close()
    for row in approved:
        found = inventory.get(row['id'])
        # A later channel merge may move the route to another card; it is still this approved address.
        in_inventory = bool(found and not found[1] and found[3] == 'assigned')
        catalogue = live['routes'].get(row['url'])
        if (row['outcome'] or '').startswith('skip:'):
            stage = 'skipped'
        elif row['applied_at'] is None:
            stage = 'awaiting_apply'
        elif not in_inventory:
            stage = 'missing'
        elif found[0]:
            stage = 'blocked'
        else:
            stage = 'live' if catalogue else 'in_inventory'
        states[row['id']] = {'stage': stage, 'inInventory': in_inventory, 'live': stage == 'live',
                             'catalogChannelId': catalogue[0] if catalogue and stage == 'live' else None,
                             'routeId': catalogue[1] if catalogue and stage == 'live' else None}
    return states, {'version': live['version'], 'generatedAt': live['generatedAt']}


def approved_report(directory=None, stage=None):
    with database(directory) as conn:
        rows = conn.execute("SELECT * FROM leads WHERE status='approved' ORDER BY decided_at, id").fetchall()
    states, catalogue = route_states(rows, directory)
    routes = [{'id': row['id'], 'channelId': row['channel_id'], 'channel': row['channel_name'], 'url': row['url'],
               'source': row['source'], 'group': row['grp'], 'decidedBy': row['decided_by'], 'decidedAt': row['decided_at'],
               'appliedAt': row['applied_at'], 'outcome': row['outcome'], **states[row['id']]} for row in rows]
    counts = {name: sum(route['stage'] == name for route in routes) for name in STAGES}
    if stage:
        routes = [route for route in routes if route['stage'] == stage]
    return {'catalogue': catalogue, 'approved': len(rows), 'counts': counts, 'routes': routes}


def _admin(request):
    from accounts import current
    # Only the listed administrators, and only in a session opened through single sign-on.
    return current(request, admin=True, sso=True)


def _public(row):
    return {'id': row['id'], 'group': row['grp'], 'reason': row['reason'], 'channelId': row['channel_id'],
            'channel': row['channel_name'], 'url': row['url'], 'source': row['source'], 'playable': row['playable'],
            'checkedAt': row['checked_at'], 'frame': bool(row['frame']), 'content': row['content'], 'status': row['status'],
            'decidedBy': row['decided_by'], 'decidedAt': row['decided_at'], 'published': row['applied_at'] is not None,
            'sample': {'state': row['sample_state'] if row['sample_state'] not in ('queued', 'running')
                       or _sample_active(row, time.time()) else 'failed',
                       'frames': row['sample_frames'] or 0, 'clip': bool(row['sample_clip']),
                       # Before the first sample, the picture is the one taken with the playback check.
                       'at': row['sampled_at'] or (row['checked_at'] if row['frame'] else None)},
            'outcome': row['outcome'], 'stage': None, 'inInventory': False, 'live': False}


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
            "media-src 'self'; img-src 'self' data: https://*.googleusercontent.com; "
            "connect-src 'self' https://identitytoolkit.googleapis.com https://securetoken.googleapis.com https://www.googleapis.com;"
            f"{frame} base-uri 'none'; frame-ancestors 'none'; form-action 'self'")


@router.get('/admin/route-leads')
def page():
    # Route review is a section of the /admin console now; old links and bookmarks land there.
    return RedirectResponse('/admin#route-leads', status_code=302, headers=_HEADERS)


@router.get('/admin/route-leads.js')
def script():
    return FileResponse(BASE / 'route_lead_review.js', media_type='text/javascript', headers={'Cache-Control': 'no-store'})


@router.get('/admin/route-leads.css')
def style():
    return FileResponse(BASE / 'route_lead_review.css', media_type='text/css', headers={'Cache-Control': 'no-cache'})


@router.get('/api/v1/admin/route-leads')
def list_leads(request: Request, response: Response):
    _admin(request)
    response.headers['Cache-Control'] = 'no-store'
    with database() as conn:
        rows = conn.execute('SELECT * FROM leads ORDER BY grp, channel_name, id').fetchall()
    states, catalogue = route_states(rows)
    return {'leads': [{**_public(row), **states.get(row['id'], {})} for row in rows], 'catalogue': catalogue}


@router.get('/api/v1/admin/route-leads/approved')
def list_approved(request: Request, response: Response, stage: str | None = None):
    """Every approved address with whether it is in the route inventory and in the live catalogue."""
    _admin(request)
    if stage is not None and stage not in STAGES:
        raise HTTPException(422, 'invalid_stage')
    response.headers['Cache-Control'] = 'no-store'
    return approved_report(stage=stage)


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


@router.post('/api/v1/admin/route-leads/{lead_id}/sample', status_code=202)
def post_sample(lead_id: int, request: Request):
    _admin(request)
    try:
        request_sample(lead_id)
    except LookupError:
        raise HTTPException(404) from None
    except OverflowError:
        raise HTTPException(429, 'sample_queue_full') from None
    return get_sample(lead_id, request, Response())


@router.get('/api/v1/admin/route-leads/{lead_id}/sample')
def get_sample(lead_id: int, request: Request, response: Response):
    _admin(request)
    response.headers['Cache-Control'] = 'no-store'
    with database() as conn:
        row = conn.execute('SELECT * FROM leads WHERE id=?', (lead_id,)).fetchone()
    if not row:
        raise HTTPException(404)
    return {'playable': row['playable'], 'checkedAt': row['checked_at'], 'sample': _public(row)['sample']}


@router.get('/api/v1/admin/route-leads/{lead_id}/sample/{part}')
def sample_file(lead_id: int, part: str, request: Request):
    """One picture (1 to 6) or the clip of the latest sample."""
    _admin(request)
    with database() as conn:
        row = conn.execute('SELECT sample,sample_frames,sample_clip FROM leads WHERE id=?', (lead_id,)).fetchone()
    clip = part == 'clip'
    if not row or not row['sample'] or not (row['sample_clip'] if clip else re.fullmatch('[1-9]', part) and int(part) <= row['sample_frames']):
        raise HTTPException(404)
    path = data_dir() / 'route-lead-frames' / (row['sample'] + ('.mp4' if clip else f'-{part}.jpg'))
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type='video/mp4' if clip else 'image/jpeg', headers=_HEADERS)


@router.get('/api/v1/admin/route-leads.csv')
def export(request: Request):
    _admin(request)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(['分组', '原因', '频道', '频道ID', '地址', '来源', '复测能播', '画面', '状态', '已入库', '已上线', '核准人', '结果'])
    with database() as conn:
        rows = conn.execute('SELECT * FROM leads ORDER BY grp, channel_name, id').fetchall()
    states, _ = route_states(rows)
    for row in rows:
        state = states.get(row['id'], {})
        writer.writerow([row['grp'], row['reason'], row['channel_name'], row['channel_id'], row['url'], row['source'],
                         {1: '是', 0: '否'}.get(row['playable'], ''), row['content'], row['status'],
                         '是' if state.get('inInventory') else '否', '是' if state.get('live') else '否',
                         row['decided_by'] or '', row['outcome']])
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
    elif command == 'sample':
        print(json.dumps(take_samples()))
    elif command == 'status':
        print(json.dumps(approved_report(), ensure_ascii=False, indent=2))
    else:
        sys.exit(__doc__)
