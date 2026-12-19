"""The /admin console: one page for accounts and route review, read-mostly account views."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'website'), str(ROOT / 'production' / 'catalog'), str(ROOT / 'tools' / 'accounts')]
import accounts as a
import admin_console_accounts as transform
import route_lead_review as r
from catalog_inventory import database as inventory

OLD = 'https://dead.example.org/live/index.m3u8'
TOKEN = 'http://reseller.example.net/iptv/RNBUC63FFUYGWE/559/index.m3u8'
sha = lambda url: hashlib.sha256(url.encode()).hexdigest()


@pytest.fixture
def env(tmp_path, monkeypatch):
    path = tmp_path / 'config.json'
    path.write_text(json.dumps({'secret': 's' * 64, 'smtp_password': 'test-only'}))
    data = tmp_path / 'data'
    data.mkdir()
    monkeypatch.setenv('BOBTV_ACCOUNTS_CONFIG', str(path))
    monkeypatch.setenv('BOBTV_DATA_DIR', str(data))
    monkeypatch.setattr(a, 'ADMINS', frozenset({'boss@example.com'}))
    sent = []
    monkeypatch.setattr(a, 'send_code', lambda email, code: sent.append((email, code)))
    with inventory(data) as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS catalog_channel_routes (digest TEXT PRIMARY KEY, channel_id TEXT, state TEXT NOT NULL, reason TEXT NOT NULL, signature TEXT NOT NULL)')
        conn.execute("INSERT INTO routes(digest,name,url,group_name,source,received) VALUES(?,'Kino',?,'g','s',1)", (sha(OLD), OLD))
        conn.execute("INSERT INTO catalog_channel_routes VALUES(?,'c','assigned','existing-assignment','sig')", (sha(OLD),))
        conn.commit()
    r.seed([{'channelId': 'c', 'name': 'Kino', 'url': TOKEN, 'source': 'lead'}], data,
           verifier=lambda url: True, framer=lambda url, target: None)
    app = FastAPI()
    app.include_router(a.router)
    return TestClient(app, base_url=a.origin()), sent, data


def test_overview_reports_scheduled_runs(env):
    import maintenance_log as m
    c, _, data = env
    admin, _uid = login(env, 'boss@example.com')
    assert c.get('/api/v1/admin/overview', headers=admin).json()['maintenance'] == {'jobs': [], 'changes': [], 'day': {}, 'guide': None, 'coverage': None}
    line = json.dumps({'checked': 5, 'published': True, 'withheld': 2, 'channelCount': 9, 'routeCount': 12,
                       'changes': {'routesAdded': 3, 'routesRemoved': 1, 'channelsAdded': 1, 'channelsRemoved': 0,
                                   'routesAddedNames': ['Kino']}})
    for _ in range(2):
        assert m.run('catalog', [sys.executable, '-c', f'print("noise"); print({line!r})'], data) == 0
    assert m.run('route-leads', [sys.executable, '-c', 'raise SystemExit(3)'], data) == 3
    value = c.get('/api/v1/admin/overview', headers=admin).json()['maintenance']
    jobs = {j['job']: j for j in value['jobs']}
    assert list(jobs) == [j[0] for j in m.JOBS]
    assert jobs['catalog']['figures']['routesAdded'] == 3 and jobs['catalog']['totals']['routesAdded'] == 6 and not jobs['catalog']['late']
    assert (jobs['route-leads']['state'], jobs['route-leads']['failures']) == ('failed', 1)
    assert jobs['route-supply']['state'] is None and jobs['route-supply']['recent'] == []
    assert [r['state'] for r in jobs['catalog']['recent']] == ['ok', 'ok']
    assert value['guide'] is None
    for count in (650, 700, 690):
        line = json.dumps({'state': 'unchanged', 'published': False, 'lastPublishedChannelCount': count})
        m.run('epg-publisher', [sys.executable, '-c', f'print({line!r})'], data)
    m.run('epg-publisher', [sys.executable, '-c', 'print(\'{"state": "failed", "error": "http_503"}\')'], data)
    assert m.overview(data)['guide'] == {'channels': 690, 'dayHigh': 700, 'dayLow': 650}
    published = json.dumps({'state': 'published', 'published': True, 'coverage': {'CN': [130, 835], 'US': [180, 1558], '': [0, 7]}})
    m.run('epg-publisher', [sys.executable, '-c', f'print({published!r})'], data)
    now = int(__import__('time').time())
    m.record_coverage({'CN': [20, 800]}, data, now - 8 * 86400)
    m.record_coverage({'CN': [1, 800]}, data, now - 40 * 86400)
    coverage = m.overview(data, now)['coverage']
    assert [(d['covered'], d['listed']) for d in coverage['days']] == [(1, 800), (20, 800), (310, 2400)]
    assert coverage['countries'] == [{'country': 'US', 'covered': 180, 'listed': 1558, 'before': 0},
        {'country': 'CN', 'covered': 130, 'listed': 835, 'before': 20}, {'country': '', 'covered': 0, 'listed': 7, 'before': 0}]
    m.record_coverage({'CN': 'broken'}, data)  # never fails the job
    assert value['changes'] == []  # publications are recorded where they happen, whichever job asked
    m.published({'routesAdded': 0, 'routesRemoved': 0}, data)
    m.published({'routesAdded': 86, 'channelsAdded': 13, 'routesAddedNames': ['Kino']}, data)
    value = c.get('/api/v1/admin/overview', headers=admin).json()['maintenance']
    assert len(value['changes']) == 1 and value['changes'][0]['routesAddedNames'] == ['Kino']
    assert value['day'] == {'routesAdded': 86, 'routesRemoved': 0, 'channelsAdded': 13, 'channelsRemoved': 0}
    assert {j['job']: j for j in m.overview(data, now=int(__import__('time').time()) + 86400)['jobs']}['catalog']['late']
    # A run that only met another one leaves the earlier result on show.
    m.run('catalog', [sys.executable, '-c', 'print(\'{"state": "busy"}\')'], data)
    assert {j['job']: j for j in m.overview(data)['jobs']}['catalog']['runs'] == 2


def login(env, email, method='google'):
    """A session of the given method; the first call registers the address through an email code."""
    c, sent, _ = env
    with a.database() as db:
        user = db.execute('SELECT id FROM users WHERE email=?', (email,)).fetchone()
    if not user:
        c.post('/api/v1/account/email/code', json={'email': email})
        uid = c.post('/api/v1/account/email/verify', json={'email': email, 'code': sent[-1][1]}).json()['user']['id']
    else:
        uid = user['id']
    with a.database() as db:
        token = a.issue_session(db, uid, method)['token']
    return {'Authorization': 'Bearer ' + token}, uid


def test_console_page_replaces_both_old_pages(env):
    c, _, _ = env
    page = c.get('/admin')
    csp = page.headers['content-security-policy']
    assert page.status_code == 200 and 'noindex' in page.headers['x-robots-tag'] and 'frame-ancestors' in csp
    assert "img-src 'self'" in csp and 'https://www.gstatic.com' in csp
    assert 'id="panel-accounts"' in page.text and 'id="panel-route-leads"' in page.text and '/admin/console.js' in page.text
    moved = c.get('/admin/route-leads', follow_redirects=False)
    assert moved.status_code == 302 and moved.headers['location'] == '/admin#route-leads'
    for asset in ('/admin/console.js', '/admin/console.css', '/admin/route-leads.js', '/admin/route-leads.css', '/admin/accounts.css'):
        assert c.get(asset).status_code == 200, asset


def test_account_views_require_an_administrator(env):
    c, _, _ = env
    for path in ('/api/v1/admin/overview', '/api/v1/admin/accounts', '/api/v1/admin/audit', '/api/v1/admin/accounts/x'):
        assert c.get(path).status_code == 401, path
    person, _ = login(env, 'person@example.com')
    assert c.get('/api/v1/admin/accounts', headers=person).status_code == 403
    assert c.post('/api/v1/admin/accounts/x/sessions/revoke', headers=person).status_code == 403
    boss, _ = login(env, 'boss@example.com', 'email')
    # An email-code session manages accounts; route review still needs single sign-on.
    assert c.get('/api/v1/admin/accounts', headers=boss).status_code == 200
    assert c.get('/api/v1/admin/route-leads', headers=boss).json()['detail'] == 'sso_required'
    assert c.get('/api/v1/admin/accounts?filter=bogus', headers=boss).status_code == 422
    assert c.get('/api/v1/admin/accounts?sort=bogus', headers=boss).status_code == 422


def test_accounts_filter_sort_detail_and_revoke(env):
    c, _, data = env
    boss, boss_id = login(env, 'boss@example.com')
    person, person_id = login(env, 'person@example.com')
    login(env, 'person@example.com', 'email')
    created = c.post('/api/v1/admin/users', headers=boss, json={'email': 'new@example.com', 'name': 'Neu', 'verified': False, 'disabled': True})
    new_id = created.json()['id']
    listing = lambda **q: c.get('/api/v1/admin/accounts', headers=boss, params=q).json()
    everyone = listing()
    assert everyone['total'] == 3 and everyone['pageSize'] == 50
    assert [u['email'] for u in listing(filter='admin')['users']] == ['boss@example.com']
    assert [u['email'] for u in listing(filter='disabled')['users']] == ['new@example.com']
    assert [u['email'] for u in listing(filter='unverified')['users']] == ['new@example.com']
    assert {u['email'] for u in listing(filter='active')['users']} == {'boss@example.com', 'person@example.com'}
    assert [u['email'] for u in listing(sort='email')['users']] == ['boss@example.com', 'new@example.com', 'person@example.com']
    assert listing(sort='login')['users'][-1]['email'] == 'new@example.com'
    assert [u['email'] for u in listing(q='NEU')['users']] == ['new@example.com']
    person_row = next(u for u in everyone['users'] if u['id'] == person_id)
    assert person_row['sessions'] == 3 and person_row['lastLogin'] and person_row['admin'] is False
    detail = c.get(f'/api/v1/admin/accounts/{new_id}', headers=boss).json()
    assert detail['user']['disabled'] and detail['sessions'] == [] and detail['audit'][0]['actor'] == 'boss@example.com'
    assert 'token_hash' not in json.dumps(c.get(f'/api/v1/admin/accounts/{person_id}', headers=boss).json())
    assert c.post(f'/api/v1/admin/accounts/{boss_id}/sessions/revoke', headers=boss).json()['detail'] == 'cannot_revoke_own_sessions'
    assert c.post('/api/v1/admin/accounts/missing/sessions/revoke', headers=boss).status_code == 404
    assert c.post(f'/api/v1/admin/accounts/{person_id}/sessions/revoke', headers=boss).json() == {'revoked': 3}
    assert c.get('/api/v1/account/me', headers=person).status_code == 401
    assert c.get('/api/v1/account/me', headers=boss).status_code == 200
    log = c.get('/api/v1/admin/audit', headers=boss).json()
    assert [(e['action'], e['actor'], e['target']) for e in log['entries'][:2]] == [
        ('revoke-sessions', 'boss@example.com', 'person@example.com'), ('create', 'boss@example.com', 'new@example.com')]


def test_overview_counts_match_route_review(env):
    c, _, data = env
    boss, _ = login(env, 'boss@example.com')
    leads = c.get('/api/v1/admin/route-leads', headers=boss).json()['leads']
    c.post('/api/v1/admin/route-leads/decision', headers=boss, json={'ids': [leads[0]['id']], 'status': 'approved'})
    r.apply(data)
    o = c.get('/api/v1/admin/overview', headers=boss).json()
    assert o['routeLeads'] == {'pending': 0, 'approved': 1, 'rejected': 0, 'total': 1, 'inInventory': 1, 'live': 0}
    assert o['users']['admins'] == 1 and o['users']['total'] == 1 and o['users']['active'] == 1
    approved = c.get('/api/v1/admin/route-leads/approved', headers=boss).json()
    assert approved['counts']['in_inventory'] == 1 and approved['routes'][0]['url'] == TOKEN


def test_live_accounts_transformation_only_moves_the_page():
    # The deployed accounts.py; BOBTV_LIVE_ACCOUNTS_SOURCE supplies the same bytes where git is unavailable.
    override = os.environ.get('BOBTV_LIVE_ACCOUNTS_SOURCE')
    source = Path(override).read_text(encoding='utf-8') if override else subprocess.check_output(
        ['git', '-C', str(ROOT), 'show', f'{transform.LIVE_SOURCE_COMMIT}:website/accounts.py']).decode()
    result = transform.transform(source)
    assert "@router.get('/admin')" not in result and 'from admin_console import router' in result
    assert "ADMINS = frozenset({'sunsx@outlook.com', 'sunshaoxuan@gmail.com'})" in result
    removed = [line for line in source.splitlines() if line not in result.splitlines()]
    assert all('admin' in line or 'FileResponse' in line or 'X-Content-Type' in line or line.strip() in ('', '"Content-Security-Policy"') or 'Content-Security-Policy' in line
               for line in removed), removed
    with pytest.raises(ValueError):
        transform.transform(result)
