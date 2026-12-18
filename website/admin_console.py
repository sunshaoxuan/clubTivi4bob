"""BobTV administration console at /admin: account management and route review.

One page, one sign-in and one navigation for the administrator tools. The
account write endpoints (create, edit) stay in accounts.py; route review keeps
its own endpoints in route_lead_review.py. This module serves the page and the
read-mostly account views the console needs. Every API handler checks
administrator access per request through accounts.current.
"""
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse

router = APIRouter()
BASE = Path(__file__).resolve().parent
PAGE_SIZE = 50
FILTERS = ('all', 'admin', 'disabled', 'unverified', 'active')
SORTS = {'created': 'u.created DESC, u.id', 'email': 'u.email, u.id', 'login': 'last_login IS NULL, last_login DESC, u.id'}
_HEADERS = {'Cache-Control': 'no-store', 'X-Robots-Tag': 'noindex, nofollow', 'X-Content-Type-Options': 'nosniff',
            'Referrer-Policy': 'no-referrer'}


def _admin(request):
    from accounts import current
    return current(request, admin=True)


@router.get('/admin')
def console_page():
    # Same policy as the route review page: Firebase Google sign-in, captured frames, nothing else.
    from route_lead_review import _csp
    return FileResponse(BASE / 'admin_console.html', headers={**_HEADERS, 'Content-Security-Policy': _csp()})


@router.get('/admin/console.js')
def console_script():
    return FileResponse(BASE / 'admin_console.js', media_type='text/javascript', headers={'Cache-Control': 'no-store'})


@router.get('/admin/console.css')
def console_style():
    return FileResponse(BASE / 'admin_console.css', media_type='text/css', headers={'Cache-Control': 'no-cache'})


@router.get('/admin/accounts.css')
def legacy_account_style():
    # Still linked by the standalone account pages (/account, /admin/account-link).
    return FileResponse(BASE / 'account_admin.css', media_type='text/css', headers={'Cache-Control': 'no-cache'})


def _admin_emails():
    from accounts import ADMINS
    return sorted(ADMINS)


def _summary(row, admins):
    return {'id': row['id'], 'email': row['email'], 'name': row['name'], 'verified': bool(row['verified']),
            'disabled': bool(row['disabled']), 'admin': row['email'] in admins and bool(row['verified']),
            'created': row['created'], 'updated': row['updated'], 'lastLogin': row['last_login'],
            'sessions': row['sessions'], 'providers': sorted(set(filter(None, (row['providers'] or '').split(','))))}


_USERS = '''SELECT u.*, (SELECT MAX(created) FROM sessions s WHERE s.user_id=u.id) AS last_login,
  (SELECT COUNT(*) FROM sessions s WHERE s.user_id=u.id AND s.expires>:now) AS sessions,
  (SELECT group_concat(provider) FROM identities i WHERE i.user_id=u.id) AS providers
  FROM users u'''


def _maintenance():
    """Scheduled jobs; a problem reading their log must not hide the account figures."""
    import sqlite3
    import maintenance_log
    try:
        return maintenance_log.overview()
    except (OSError, ValueError, sqlite3.Error):
        return None


@router.get('/api/v1/admin/overview')
def overview(request: Request, response: Response):
    """Figures for the console's front page: accounts and the route review queue."""
    _admin(request)
    from accounts import database
    response.headers['Cache-Control'] = 'no-store'
    now, admins = int(time.time()), _admin_emails()
    with database() as db:
        users = db.execute('SELECT COUNT(*) total, SUM(verified) verified, SUM(disabled) disabled, '
                           'SUM(created>?) recent FROM users', (now - 7 * 86400,)).fetchone()
        active = db.execute('SELECT COUNT(DISTINCT user_id) FROM sessions WHERE expires>?', (now,)).fetchone()[0]
        admin_count = db.execute(f"SELECT COUNT(*) FROM users WHERE verified=1 AND email IN ({','.join('?' * len(admins))})",
                                 admins).fetchone()[0] if admins else 0
    import route_lead_review as review
    with review.database() as conn:
        rows = conn.execute('SELECT * FROM leads').fetchall()
    states, catalogue = review.route_states(rows)
    leads = {status: sum(row['status'] == status for row in rows) for status in review.STATUSES}
    leads.update(total=len(rows), inInventory=sum(s['inInventory'] for s in states.values()),
                 live=sum(s['live'] for s in states.values()))
    return {'users': {'total': users['total'], 'verified': users['verified'] or 0, 'disabled': users['disabled'] or 0,
                      'recent': users['recent'] or 0, 'active': active, 'admins': admin_count},
            'routeLeads': leads, 'catalogue': catalogue, 'maintenance': _maintenance()}


@router.get('/api/v1/admin/accounts')
def list_accounts(request: Request, response: Response, q: str = '', filter: str = 'all', sort: str = 'created', offset: int = 0):
    """Users with their sign-in methods and last login, filtered, sorted and paged."""
    _admin(request)
    if len(q) > 100 or filter not in FILTERS or sort not in SORTS or not 0 <= offset <= 1000000:
        raise HTTPException(422, 'invalid_query')
    from accounts import database
    response.headers['Cache-Control'] = 'no-store'
    admins = _admin_emails()
    where, params = ['(instr(u.email,:q)>0 OR instr(lower(u.name),:q)>0)'], {'q': q.strip().lower(), 'now': int(time.time())}
    marks = ','.join(f':a{i}' for i in range(len(admins))) or "''"
    params.update({f'a{i}': email for i, email in enumerate(admins)})
    where.append({'all': '1', 'admin': f'u.verified=1 AND u.email IN ({marks})', 'disabled': 'u.disabled=1',
                  'unverified': 'u.verified=0', 'active': 'EXISTS (SELECT 1 FROM sessions s WHERE s.user_id=u.id AND s.expires>:now)'}[filter])
    clause = ' WHERE ' + ' AND '.join(where)
    with database() as db:
        total = db.execute('SELECT COUNT(*) FROM users u' + clause, params).fetchone()[0]
        rows = db.execute(f'{_USERS}{clause} ORDER BY {SORTS[sort]} LIMIT {PAGE_SIZE} OFFSET :offset',
                          {**params, 'offset': offset}).fetchall()
    return {'users': [_summary(row, admins) for row in rows], 'total': total, 'offset': offset, 'pageSize': PAGE_SIZE}


@router.get('/api/v1/admin/accounts/{uid}')
def account_detail(uid: str, request: Request, response: Response):
    """One user: sign-in methods, live sessions (no tokens) and the audit entries about them."""
    _admin(request)
    from accounts import database
    response.headers['Cache-Control'] = 'no-store'
    now, admins = int(time.time()), _admin_emails()
    with database() as db:
        row = db.execute(_USERS + ' WHERE u.id=:uid', {'uid': uid, 'now': now}).fetchone()
        if not row:
            raise HTTPException(404, 'user_not_found')
        sessions = db.execute('SELECT created, expires, method FROM sessions WHERE user_id=? AND expires>? ORDER BY created DESC LIMIT 20',
                              (uid, now)).fetchall()
        audit = db.execute('SELECT a.action, a.created, coalesce(u.email, a.actor) AS actor FROM account_audit a '
                           'LEFT JOIN users u ON u.id=a.actor WHERE a.target=? ORDER BY a.id DESC LIMIT 30', (uid,)).fetchall()
    return {'user': _summary(row, admins),
            'sessions': [{'created': s['created'], 'expires': s['expires'], 'method': s['method']} for s in sessions],
            'audit': [dict(a) for a in audit]}


@router.post('/api/v1/admin/accounts/{uid}/sessions/revoke')
def revoke_sessions(uid: str, request: Request):
    """Sign a user out everywhere. Your own sessions are left alone so the console stays usable."""
    actor = _admin(request)
    if uid == actor['id']:
        raise HTTPException(409, 'cannot_revoke_own_sessions')
    from accounts import audit, database
    with database() as db:
        if not db.execute('SELECT 1 FROM users WHERE id=?', (uid,)).fetchone():
            raise HTTPException(404, 'user_not_found')
        revoked = db.execute('DELETE FROM sessions WHERE user_id=?', (uid,)).rowcount
        db.execute('DELETE FROM oauth WHERE user_id=?', (uid,))
        audit(db, actor['id'], 'revoke-sessions', uid)
    return {'revoked': revoked}


@router.get('/api/v1/admin/audit')
def audit_log(request: Request, response: Response, offset: int = 0):
    """Recent administrator actions on accounts, newest first (kept 180 days)."""
    _admin(request)
    if not 0 <= offset <= 1000000:
        raise HTTPException(422, 'invalid_query')
    from accounts import database
    response.headers['Cache-Control'] = 'no-store'
    with database() as db:
        rows = db.execute('SELECT a.id, a.action, a.created, coalesce(actor.email, a.actor) AS actor, '
                          'coalesce(target.email, a.target) AS target FROM account_audit a '
                          'LEFT JOIN users actor ON actor.id=a.actor LEFT JOIN users target ON target.id=a.target '
                          f'ORDER BY a.id DESC LIMIT {PAGE_SIZE + 1} OFFSET ?', (offset,)).fetchall()
    return {'entries': [dict(row) for row in rows[:PAGE_SIZE]], 'hasMore': len(rows) > PAGE_SIZE, 'offset': offset}
