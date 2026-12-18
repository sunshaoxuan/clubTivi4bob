import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'website'), str(ROOT / 'production' / 'catalog')]
import accounts as a
import route_lead_review as r
from catalog_inventory import database as inventory

OLD = 'https://dead.example.org/live/index.m3u8'
TOKEN = 'http://reseller.example.net/iptv/RNBUC63FFUYGWE/559/index.m3u8'
BARE = 'http://203.0.113.9:8080/HBO/index.m3u8'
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
    r.seed([{'channelId': 'c', 'name': 'Kino', 'url': TOKEN, 'source': 'lead'},
            {'channelId': 'c', 'name': 'Kino', 'url': BARE, 'source': 'lead'}],
           data, verifier=lambda url: url == TOKEN, framer=lambda url, target: None)
    app = FastAPI()
    app.include_router(a.router)
    return TestClient(app, base_url=a.origin()), sent, data


def login(env, email, method='google'):
    """An email-code login; with a provider, also a session as single sign-on would issue it."""
    c, sent, _ = env
    with a.database() as db:
        user = db.execute('SELECT id FROM users WHERE email=?', (email,)).fetchone()
        if user and method != 'email':
            return {'Authorization': 'Bearer ' + a.issue_session(db, user['id'], method)['token']}
    c.post('/api/v1/account/email/code', json={'email': email})
    value = c.post('/api/v1/account/email/verify', json={'email': email, 'code': sent[-1][1]}).json()
    if method != 'email':
        with a.database() as db:
            value = a.issue_session(db, value['user']['id'], method)
    return {'Authorization': 'Bearer ' + value['token']}


def routes(data):
    with inventory(data) as conn:
        return {row['url']: (row['blocked'], row['channel_id'], row['reason']) for row in
                conn.execute('SELECT r.url,r.blocked,m.channel_id,m.reason FROM routes r JOIN catalog_channel_routes m USING(digest)')}


def test_admin_only_and_nothing_published_by_default(env):
    c, _, data = env
    assert c.get('/api/v1/admin/route-leads').status_code == 401
    assert c.get('/api/v1/admin/route-leads', headers=login(env, 'person@example.com')).status_code == 403
    refused = c.get('/api/v1/admin/route-leads', headers=login(env, 'boss@example.com', 'email'))
    assert refused.status_code == 403 and refused.json()['detail'] == 'sso_required'
    assert c.get('/api/v1/admin/route-leads', headers=login(env, 'boss@example.com', 'microsoft')).status_code == 200
    page = c.get('/admin/route-leads')
    assert page.status_code == 200 and "img-src 'self'" in page.headers['content-security-policy']
    leads = c.get('/api/v1/admin/route-leads', headers=login(env, 'boss@example.com')).json()['leads']
    assert {(l['reason'], l['group'], l['playable'], l['status']) for l in leads} == {
        ('token', 'example.net', 1, 'pending'), ('bare_ip', 'bare IP', 0, 'pending')}
    assert r.apply(data) == {'added': 0, 'withdrawn': 0, 'skipped': 0}
    assert set(routes(data)) == {OLD}


def test_approval_publishes_and_withdrawal_blocks_again(env):
    c, _, data = env
    admin = login(env, 'boss@example.com')
    ids = {l['url']: l['id'] for l in c.get('/api/v1/admin/route-leads', headers=admin).json()['leads']}
    assert c.post('/api/v1/admin/route-leads/decision', headers=admin, json={'ids': [ids[TOKEN]], 'status': 'bogus'}).status_code == 422
    assert c.post('/api/v1/admin/route-leads/decision', headers=admin, json={'ids': [ids[TOKEN]], 'status': 'approved'}).json() == {'changed': 1}
    assert r.apply(data)['added'] == 1
    assert routes(data)[TOKEN] == (0, 'c', 'administrator-approved-lead')
    assert routes(data)[OLD][0] == 0
    c.post('/api/v1/admin/route-leads/decision', headers=admin, json={'ids': [ids[TOKEN]], 'status': 'rejected'})
    assert r.apply(data)['withdrawn'] == 1
    assert routes(data)[TOKEN][0] == 1
    c.post('/api/v1/admin/route-leads/decision', headers=admin, json={'ids': [ids[TOKEN]], 'status': 'approved'})
    assert r.apply(data)['added'] == 1 and routes(data)[TOKEN][0] == 0
    csv = c.get('/api/v1/admin/route-leads.csv', headers=admin)
    assert csv.status_code == 200 and TOKEN in csv.text and 'approved' in csv.text


def test_unappliable_approval_is_not_retried_or_withdrawn_from_another_channel(env):
    c, _, data = env
    with r.database(data) as conn:
        conn.execute("UPDATE leads SET channel_id='missing' WHERE url=?", (BARE,))
    lead = next(l for l in c.get('/api/v1/admin/route-leads', headers=login(env, 'boss@example.com')).json()['leads'] if l['url'] == BARE)
    r.decide([lead['id']], 'approved', 'boss@example.com', data)
    assert r.apply(data) == {'added': 0, 'withdrawn': 0, 'skipped': 1}
    assert r.apply(data) == {'added': 0, 'withdrawn': 0, 'skipped': 0}
    r.decide([lead['id']], 'rejected', 'boss@example.com', data)
    assert r.apply(data) == {'added': 0, 'withdrawn': 0, 'skipped': 0}
    assert set(routes(data)) == {OLD}



def publish(data, *urls, sha256='a' * 64):
    """A catalogue snapshot as the publisher writes it, carrying the given addresses."""
    root = data / 'channel-catalog'
    (root / 'snapshots').mkdir(parents=True, exist_ok=True)
    import gzip
    with gzip.open(root / 'snapshots' / f'{sha256}.json.gz', 'wt', encoding='utf-8') as handle:
        json.dump({'schemaVersion': 1, 'version': 'v-' + sha256[:4], 'categories': [], 'channels': [
            {'id': 'merged-card', 'routes': [{'id': 'route-' + sha(u)[:24], 'url': u} for u in urls]}]}, handle)
    (root / 'manifest.json').write_text(json.dumps({'version': 'v-' + sha256[:4], 'generatedAt': 'now', 'sha256': sha256,
        'snapshotUrl': f'/api/v1/channel-catalog/snapshots/{sha256}.json.gz'}))


def test_approved_routes_report_inventory_and_live_catalogue(env):
    c, _, data = env
    assert c.get('/api/v1/admin/route-leads/approved').status_code == 401
    assert c.get('/api/v1/admin/route-leads/approved', headers=login(env, 'person@example.com')).status_code == 403
    admin = login(env, 'boss@example.com')
    assert c.get('/api/v1/admin/route-leads/approved?stage=bogus', headers=admin).status_code == 422
    ids = {l['url']: l['id'] for l in c.get('/api/v1/admin/route-leads', headers=admin).json()['leads']}
    c.post('/api/v1/admin/route-leads/decision', headers=admin, json={'ids': [ids[TOKEN]], 'status': 'approved'})
    stage = lambda: {x['url']: x['stage'] for x in c.get('/api/v1/admin/route-leads/approved', headers=admin).json()['routes']}
    assert stage() == {TOKEN: 'awaiting_apply'}
    r.apply(data)
    assert stage() == {TOKEN: 'in_inventory'}
    publish(data, OLD, TOKEN)
    report = c.get('/api/v1/admin/route-leads/approved', headers=admin).json()
    route = report['routes'][0]
    assert (route['stage'], route['inInventory'], route['live'], route['catalogChannelId'], route['routeId']) == (
        'live', True, True, 'merged-card', 'route-' + sha(TOKEN)[:24])
    assert report['counts']['live'] == 1 and report['approved'] == 1 and report['catalogue']['version'] == 'v-aaaa'
    assert c.get('/api/v1/admin/route-leads/approved?stage=in_inventory', headers=admin).json()['routes'] == []
    lead = {l['url']: l for l in c.get('/api/v1/admin/route-leads', headers=admin).json()['leads']}
    assert lead[TOKEN]['stage'] == 'live' and lead[BARE]['stage'] is None and lead[BARE]['live'] is False
    with inventory(data) as conn:
        conn.execute('UPDATE routes SET blocked=1 WHERE digest=?', (sha(TOKEN),)); conn.commit()
    assert stage() == {TOKEN: 'blocked'}
    publish(data, OLD, sha256='b' * 64)
    with inventory(data) as conn:
        conn.execute('UPDATE routes SET blocked=0 WHERE digest=?', (sha(TOKEN),)); conn.commit()
    assert stage() == {TOKEN: 'in_inventory'}
    text = c.get('/api/v1/admin/route-leads.csv', headers=admin).text
    assert '已入库' in text and '已上线' in text


@pytest.mark.parametrize('case', ['ok', 'not_admin', 'other_project', 'unverified', 'password', 'microsoft', 'bad_signature'])
def test_firebase_google_bound_identity_preserves_administrator_authorization(env, monkeypatch, case):
    import time
    from cryptography.hazmat.primitives.asymmetric import rsa
    c, _, data = env
    path = Path(a.os.environ['BOBTV_ACCOUNTS_CONFIG'])
    values = json.loads(path.read_text()); values.update(firebase_google_web_enabled=True, firebase_api_key='test', firebase_auth_domain='legacy-project.firebaseapp.com', firebase_project_id='legacy-project', firebase_app_id='test')
    path.write_text(json.dumps(values))
    assert c.get('/api/v1/account/firebase/config').json()['projectId'] == a.FIREBASE_WEB['projectId']
    assert 'frame-src https://bobtv-8c79f.firebaseapp.com' in c.get('/admin/route-leads').headers['content-security-policy']
    email = 'person@example.com' if case == 'not_admin' else 'boss@example.com'
    login(env, email, 'email')
    with a.database() as db:
        uid = db.execute('SELECT id FROM users WHERE email=?', (email,)).fetchone()[0]
        db.execute('INSERT INTO identities VALUES (?,?,?,NULL)', (a.firebase_provider(), 'uid-1', uid))
        db.execute('DELETE FROM sessions')
    key, other = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))
    monkeypatch.setattr(a, 'firebase_keys', lambda **kw: {'k1': key.public_key()})
    now = int(time.time()); project=a.FIREBASE_WEB['projectId']
    claims = {'iss': 'https://securetoken.google.com/'+project, 'aud': project, 'sub': 'uid-1', 'iat': now,
              'exp': now + 3600, 'auth_time': now, 'email': 'boss@example.com', 'email_verified': True,
              'firebase': {'sign_in_provider': 'google.com'}}
    if case == 'other_project': claims.update(aud='game-project', iss='https://securetoken.google.com/game-project')
    if case == 'unverified': claims['email_verified'] = False
    if case == 'password': claims['firebase'] = {'sign_in_provider': 'password'}
    if case == 'microsoft': claims['firebase'] = {'sign_in_provider': 'microsoft.com'}
    token = a.jwt.encode(claims, other if case == 'bad_signature' else key, algorithm='RS256', headers={'kid': 'k1'})
    assert c.post('/api/v1/account/firebase/login', json={'idToken': token}, headers={'Origin': 'https://evil.example'}).status_code == 403
    result = c.post('/api/v1/account/firebase/login', json={'idToken': token}, headers={'Origin': a.origin()})
    assert result.status_code == (200 if case == 'ok' else 403 if case == 'not_admin' else 401)
    if result.status_code == 200:
        assert 'token' not in result.json() and result.json()['user']['email'] == email
        assert c.get('/api/v1/admin/route-leads').status_code == (200 if case=='ok' else 403)
        with a.database() as db:
            assert [tuple(row) for row in db.execute('SELECT method FROM sessions')] == [('firebase',)]
    else:
        assert c.get('/api/v1/admin/route-leads').status_code == 401


def test_a_new_sample_is_queued_taken_outside_the_web_service_and_replaces_the_old_one(env):
    c, _, data = env
    boss = login(env, 'boss@example.com')
    lead = next(l for l in c.get('/api/v1/admin/route-leads', headers=boss).json()['leads'] if l['url'] == BARE)
    path, wake = f"/api/v1/admin/route-leads/{lead['id']}/sample", data / 'maintenance' / 'sample-requested'
    assert lead['sample'] == {'state': None, 'frames': 0, 'clip': False, 'at': None}
    for call in (c.post, c.get):
        assert call(path).status_code in (401, 403)
        assert call(path, headers=login(env, 'person@example.com')).status_code == 403
    assert not wake.exists() and c.post('/api/v1/admin/route-leads/999/sample', headers=boss).status_code == 404
    names = []

    def sampler(url, folder, name):
        assert url == BARE and c.get(path, headers=boss).json()['sample']['state'] == 'running'
        folder.mkdir(exist_ok=True)
        names.append(name)
        (folder / f'{name}-1.jpg').write_bytes(b'picture')
        (folder / f'{name}.mp4').write_bytes(b'clip')
        return 1, True

    for turn in range(2):
        with r.database(data) as conn:
            conn.execute("UPDATE leads SET sample=replace(sample,'-','-old-') WHERE sample IS NOT NULL")
        for old in (data / 'route-lead-frames').glob('*'):
            old.rename(old.with_name(old.name.replace('-', '-old-', 1) if '-old-' not in old.name else old.name))
        # Asking twice is one request.
        assert [c.post(path, headers=boss).json()['sample']['state'] for _ in 'ab'] == ['queued', 'queued'] and wake.exists()
        assert r.take_samples(data, sampler=sampler) == {'sampled': 1, 'failed': 0} and not wake.exists()
    state = c.get(path, headers=boss).json()
    assert state['playable'] == 1 and state['sample']['state'] == 'ok' and state['sample']['at'] > 0
    assert not list((data / 'route-lead-frames').glob('*-old-*'))
    picture, clip = c.get(path + '/1', headers=boss), c.get(path + '/clip', headers={**boss, 'Range': 'bytes=0-1'})
    assert picture.content == b'picture' and picture.headers['content-type'] == 'image/jpeg'
    assert clip.status_code == 206 and clip.content == b'cl' and clip.headers['content-type'] == 'video/mp4'
    assert c.get(path + '/2', headers=boss).status_code == 404 and c.get(path + '/1').status_code == 401
    assert "media-src 'self'" in c.get('/admin').headers['content-security-policy']
    # A failed attempt keeps the pictures, says so, and changes no decision.
    c.post(path, headers=boss)
    assert r.take_samples(data, sampler=lambda *_: (0, False), verifier=lambda url: False) == {'sampled': 0, 'failed': 1}
    state = c.get(path, headers=boss).json()
    assert state['sample'] == {**state['sample'], 'state': 'failed', 'frames': 1, 'clip': True} and state['playable'] == 0
    with r.database(data) as conn:
        assert conn.execute('SELECT status FROM leads WHERE url=?', (BARE,)).fetchone()[0] == 'pending'


def test_sample_queue_is_bounded_and_an_abandoned_request_can_be_repeated(env, monkeypatch):
    _, _, data = env
    monkeypatch.setattr(r, 'SAMPLE_QUEUE', 1)
    r.request_sample(1, data, now=1000)
    with pytest.raises(OverflowError):
        r.request_sample(2, data, now=1001)
    r.request_sample(2, data, now=1000 + r.SAMPLE_EXPIRES)
    with r.database(data) as conn:
        assert r._public(conn.execute('SELECT * FROM leads WHERE id=1').fetchone())['sample']['state'] == 'failed'


@pytest.mark.skipif(not shutil.which('ffmpeg'), reason='ffmpeg not installed')
def test_real_sample_has_six_pictures_and_a_playable_clip(tmp_path, monkeypatch):
    source = tmp_path / 'in.ts'
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc=s=1920x1080:r=25', '-f', 'lavfi', '-i', 'sine', '-t', '16',
                    '-c:v', 'libx264', '-preset', 'ultrafast', '-c:a', 'aac', str(source)], check=True)
    real = subprocess.run
    monkeypatch.setattr(r.subprocess, 'run', lambda args, **o: real([a.replace('http,https', 'file,http,https') for a in args if a not in ('-rw_timeout', '15000000', '-user_agent', 'BobTV-Catalog/1.0')], **o))
    assert r.capture_sample(str(source), tmp_path / 'out', 'x') == (6, True)
    assert (tmp_path / 'out' / 'x.mp4').read_bytes()[4:8] == b'ftyp'
