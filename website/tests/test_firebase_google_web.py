import concurrent.futures
import json
import time
from pathlib import Path
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from test_accounts import env, login, a

@pytest.fixture
def google(env,monkeypatch):
    c,sent,path=env
    cfg=json.loads(path.read_text());cfg['firebase_google_web_enabled']=True;path.write_text(json.dumps(cfg))
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    other=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    monkeypatch.setattr(a,'firebase_keys',lambda **kw:{'test':key.public_key()})
    def token(uid='firebase-user',email='member@example.com',signer=None,**override):
        now=int(time.time());project=a.FIREBASE_WEB['projectId']
        claims={'iss':'https://securetoken.google.com/'+project,'aud':project,'sub':uid,'iat':now,'auth_time':now,
                'exp':now+3600,'email_verified':True,'email':email,'firebase':{'sign_in_provider':'google.com'}}
        claims.update(override)
        return a.jwt.encode(claims,signer or key,algorithm='RS256',headers={'kid':'test'})
    return env,token,key,other

def headers(h=None):return {**(h or {}),'Origin':a.origin()}
def bind(c,h,token):
    ticket=c.post('/api/v1/account/google-web/link/start',headers=headers(h),json={})
    assert ticket.status_code==200,ticket.text
    return c.post('/api/v1/account/google-web/link/confirm',headers=headers(h),json={'ticket':ticket.json()['ticket'],'idToken':token,'confirm':True})

def test_first_and_repeated_login_requires_explicit_binding_and_logout(google):
    env,token,_,_=google;c,_,_=env;t=token()
    assert c.post('/api/v1/account/google-web/login',headers=headers(),json={'idToken':t}).status_code==409
    with a.database() as db:assert db.execute('SELECT count(*) FROM users').fetchone()[0]==0
    user,h=login(env,'member@example.com')
    assert c.post('/api/v1/account/google-web/login',headers=headers(),json={'idToken':t}).status_code==409
    assert bind(c,h,t).status_code==200
    for _ in range(2):
        r=c.post('/api/v1/account/google-web/login',headers=headers(),json={'idToken':t});assert r.status_code==200
        assert r.json()['user']['id']==user['user']['id'] and not r.json()['user']['admin'] and 'token' not in r.json()
        assert all(s in r.headers['set-cookie'] for s in ['Secure','HttpOnly','SameSite=lax'])
    assert c.get('/api/v1/account/me').status_code==200
    assert c.post('/api/v1/account/logout',headers=headers(),json={}).status_code==200
    assert c.get('/api/v1/account/me').status_code==401
    with a.database() as db:
        assert db.execute('SELECT count(*) FROM users').fetchone()[0]==1
        assert db.execute('SELECT count(*) FROM identities').fetchone()[0]==1

def test_claim_email_cannot_select_or_elevate_account(google):
    env,token,_,_=google;c,_,_=env
    boss,bh=login(env,'sunsx@outlook.com');member,h=login(env,'member@example.com')
    t=token(email='sunsx@outlook.com')
    assert bind(c,h,t).status_code==200
    r=c.post('/api/v1/account/google-web/login',headers=headers(),json={'idToken':t})
    assert r.json()['user']['id']==member['user']['id'] and not r.json()['user']['admin']
    assert c.get('/api/v1/admin/users').status_code==403
    assert c.get('/api/v1/account/me',headers=bh).json()['id']==boss['user']['id']

@pytest.mark.parametrize('change',[
    {'aud':'wrong-project'},{'iss':'https://securetoken.google.com/wrong-project'},
    {'exp':1},{'iat':int(time.time())+600},{'auth_time':int(time.time())+600},
    {'auth_time':True},{'sub':''},{'sub':'x'*129},{'sub':7},{'aud':[a.FIREBASE_WEB['projectId'],'other']},
    {'email_verified':False},{'email_verified':'true'},{'firebase':{'sign_in_provider':'password'}},
    {'firebase':{'sign_in_provider':'microsoft.com'}},{'firebase':['google.com']},
])
def test_wrong_or_expired_signed_claims_are_rejected(google,change):
    env,token,_,_=google;c,_,_=env
    r=c.post('/api/v1/account/google-web/login',headers=headers(),json={'idToken':token(**change)})
    assert r.status_code==401 and r.json()=={'detail':'invalid_firebase_token'}
    with a.database() as db:assert db.execute('select count(*) from users').fetchone()[0]==0

def test_signature_and_algorithm_are_verified(google):
    env,token,_,other=google;c,_,_=env
    assert c.post('/api/v1/account/google-web/login',headers=headers(),json={'idToken':token(signer=other)}).status_code==401
    wrong=a.jwt.encode({'sub':'fake'},'synthetic-hmac-key-with-at-least-thirty-two-characters',algorithm='HS256',headers={'kid':'test'})
    assert c.post('/api/v1/account/google-web/login',headers=headers(),json={'idToken':wrong}).status_code==401

def test_link_requires_fresh_email_reauth_and_explicit_confirmation(google):
    env,token,_,_=google;c,_,_=env
    user,h=login(env)
    start=c.post('/api/v1/account/google-web/link/start',headers=headers(h),json={});ticket=start.json()['ticket']
    body={'ticket':ticket,'idToken':token(),'confirm':False}
    assert c.post('/api/v1/account/google-web/link/confirm',headers=headers(h),json=body).status_code==400
    assert c.post('/api/v1/account/google-web/link/confirm',headers={'Origin':'https://evil.example',**h},json={**body,'confirm':True}).status_code==403
    with a.database() as db:db.execute('UPDATE sessions SET created=?',(int(time.time())-301,))
    assert c.post('/api/v1/account/google-web/link/start',headers=headers(h),json={}).status_code==403
    assert c.post('/api/v1/account/google-web/link/confirm',headers=headers(h),json={**body,'confirm':True}).status_code==403

def test_expired_google_auth_cannot_link_even_with_fresh_id_token(google):
    env,token,_,_=google;c,_,_=env;_,h=login(env)
    r=bind(c,h,token(auth_time=int(time.time())-1000))
    assert r.status_code==403 and r.json()['detail']=='google_reauthentication_required'

def test_binding_ticket_is_one_use_and_bound_to_session_and_user(google):
    env,token,_,_=google;c,_,_=env;_,h=login(env);_,other=login(env,'other@example.com')
    ticket=c.post('/api/v1/account/google-web/link/start',headers=headers(h),json={}).json()['ticket']
    body={'ticket':ticket,'idToken':token(),'confirm':True}
    assert c.post('/api/v1/account/google-web/link/confirm',headers=headers(other),json=body).status_code==409
    assert c.post('/api/v1/account/google-web/link/confirm',headers=headers(h),json=body).status_code==200
    assert c.post('/api/v1/account/google-web/link/confirm',headers=headers(h),json=body).status_code==409
    assert bind(c,other,token()).status_code==409
    assert bind(c,h,token()).status_code==200
    assert bind(c,h,token(uid='another-google')).status_code==409
    with a.database() as db:assert db.execute('select count(*) from identities').fetchone()[0]==1

def test_concurrent_linking_is_atomic(google):
    env,token,_,_=google;c,_,_=env;u1,h1=login(env,'one@example.com');u2,h2=login(env,'two@example.com');t=token()
    tickets=[c.post('/api/v1/account/google-web/link/start',headers=headers(h),json={}).json()['ticket'] for h in [h1,h2]]
    def finish(i):
        with TestClient(c.app,base_url=a.origin()) as client:
            return client.post('/api/v1/account/google-web/link/confirm',headers=headers([h1,h2][i]),json={'ticket':tickets[i],'idToken':t,'confirm':True}).status_code
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:assert sorted(pool.map(finish,[0,1]))==[200,409]
    with a.database() as db:assert db.execute('select count(*) from identities').fetchone()[0]==1

def test_feature_disable_and_reenable_preserves_email_accounts_and_binding(google):
    env,token,_,_=google;c,_,path=env;_,h=login(env);assert bind(c,h,token()).status_code==200
    cfg=json.loads(path.read_text());cfg['firebase_google_web_enabled']=False;path.write_text(json.dumps(cfg))
    assert c.get('/api/v1/account/google-web/config').status_code==503
    assert c.post('/api/v1/account/google-web/login',headers=headers(),json={'idToken':token()}).status_code==503
    assert c.get('/api/v1/account/me',headers=h).status_code==200
    assert login(env,'still-email@example.com')[0]['user']['verified']
    cfg['firebase_google_web_enabled']=True;path.write_text(json.dumps(cfg))
    assert c.post('/api/v1/account/google-web/login',headers=headers(),json={'idToken':token()}).status_code==200

@pytest.mark.parametrize('bad',['tiny','x'*8193,{'synthetic':'token'}])
def test_invalid_token_input_is_not_echoed(google,bad):
    env,_,_,_=google;c,_,_=env
    r=c.post('/api/v1/account/google-web/login',headers=headers(),json={'idToken':bad})
    assert r.status_code==422 and r.json()=={'detail':'invalid_account_input'}

def test_disabled_and_unverified_bobtv_accounts_cannot_sign_in(google):
    env,token,_,_=google;c,_,_=env;user,h=login(env);assert bind(c,h,token()).status_code==200
    with a.database() as db:db.execute('UPDATE users SET disabled=1')
    assert c.post('/api/v1/account/google-web/login',headers=headers(),json={'idToken':token()}).status_code==403
    with a.database() as db:db.execute('UPDATE users SET disabled=0,verified=0')
    assert c.post('/api/v1/account/google-web/login',headers=headers(),json={'idToken':token()}).status_code==403

def test_web_page_has_safe_headers_no_inline_code_and_no_embedded_keys_or_tokens(google):
    env,_,_,_=google;c,_,_=env;r=c.get('/account')
    assert r.status_code==200 and 'frame-ancestors' in r.headers['content-security-policy']
    assert 'no-store' in r.headers['cache-control'] and 'noindex' in r.headers['x-robots-tag']
    assert 'onload=' not in r.text and 'firebase-app-compat.js' not in r.text
    assert c.get('/account/app.js').status_code==200
    assert set(c.get('/api/v1/account/google-web/config').json())==set(a.FIREBASE_WEB)

@pytest.mark.parametrize('flag',[None,False,'true',1])
def test_google_feature_is_strict_opt_in(env,flag):
    c,_,path=env;cfg=json.loads(path.read_text())
    if flag is not None:cfg['firebase_google_web_enabled']=flag
    path.write_text(json.dumps(cfg))
    assert c.get('/api/v1/account/google-web/config').status_code==503
    assert c.get('/account').status_code==200
    assert c.get('/api/v1/account/config').json()['email']

def test_legacy_admin_uid_does_not_collide_with_public_project_uid(google):
    env,token,_,_=google;c,_,_=env;one,h1=login(env,'one@example.com');two,h2=login(env,'two@example.com')
    with a.database() as db:db.execute('INSERT INTO identities VALUES (?,?,?,NULL)',('firebase','firebase-user',one['user']['id']))
    assert bind(c,h2,token()).status_code==200
    assert bind(c,h1,token()).status_code==409

def test_admin_project_configuration_does_not_disable_public_flow(google):
    env,_,_,_=google;c,_,path=env;cfg=json.loads(path.read_text());cfg['firebase_project_id']='different-project';path.write_text(json.dumps(cfg))
    assert c.get('/api/v1/account/google-web/config').json()['projectId']==a.FIREBASE_WEB['projectId']

def test_expired_binding_ticket_does_not_modify_identity(google):
    env,token,_,_=google;c,_,_=env;_,h=login(env)
    ticket=c.post('/api/v1/account/google-web/link/start',headers=headers(h),json={}).json()['ticket']
    with a.database() as db:db.execute('UPDATE oauth SET expires=0')
    assert c.post('/api/v1/account/google-web/link/confirm',headers=headers(h),json={'ticket':ticket,'idToken':token(),'confirm':True}).status_code==409
    with a.database() as db:assert db.execute('select count(*) from identities').fetchone()[0]==0

def test_original_google_oidc_cannot_auto_merge_matching_email(google,monkeypatch):
    from test_accounts import ticket
    from types import SimpleNamespace
    env,_,key,_=google;c,_,_=env;login(env,'member@gmail.com')
    tid,_,_=ticket(env)
    with a.database() as db:nonce,state=db.execute('select nonce,state from oauth where id=?',(tid,)).fetchone()
    now=int(time.time());encoded=a.jwt.encode({'iss':'https://accounts.google.com','aud':'client','sub':'unlinked-google','iat':now,'exp':now+300,'nonce':nonce,'email':'member@gmail.com','email_verified':True},key,algorithm='RS256')
    monkeypatch.setattr(a,'post_provider',lambda *args:{'id_token':encoded})
    monkeypatch.setattr(a.jwt,'PyJWKClient',lambda *args,**kw:SimpleNamespace(get_signing_key_from_jwt=lambda _:SimpleNamespace(key=key.public_key())))
    assert c.get('/api/v1/account/oauth/google/callback',params={'state':state,'code':'synthetic'}).status_code==400
    with a.database() as db:
        assert db.execute('select count(*) from users').fetchone()[0]==1
        assert db.execute('select count(*) from identities').fetchone()[0]==0

def test_public_certificate_cache_and_unknown_key_refresh_are_bounded(env,monkeypatch):
    import datetime
    from cryptography import x509
    from cryptography.x509.oid import NameOID
    from cryptography.hazmat.primitives import hashes,serialization
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,'synthetic-public-cert')])
    now=datetime.datetime.now(datetime.timezone.utc)
    cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
          .serial_number(1).not_valid_before(now-datetime.timedelta(minutes=1)).not_valid_after(now+datetime.timedelta(hours=1))
          .sign(key,hashes.SHA256()))
    raw=json.dumps({'test':cert.public_bytes(serialization.Encoding.PEM).decode()}).encode();calls=[]
    class Response:
        headers={'Cache-Control':'max-age=3600'}
        def __enter__(self):return self
        def __exit__(self,*_):pass
        def read(self,limit):assert limit==256*1024+1;return raw
    def fetch(req,timeout):calls.append(req.full_url);assert timeout==10;return Response()
    monkeypatch.setattr(a,'_firebase_keys',{'keys':{},'expires':0})
    monkeypatch.setattr(a,'urlopen',fetch)
    assert a.firebase_keys()['test']
    assert a.firebase_keys()['test']
    assert a.firebase_keys(refresh=True)['test']
    assert calls==[a.FIREBASE_CERTS]

def test_expired_certificate_cache_is_never_used_after_failure(env,monkeypatch):
    monkeypatch.setattr(a,'_firebase_keys',{'keys':{'stale':object()},'expires':0,'last_attempt':time.time()})
    monkeypatch.setattr(a,'urlopen',lambda *args,**kwargs:pytest.fail('refresh floor should prevent a call'))
    with pytest.raises(ValueError,match='public_keys_temporarily_unavailable'):a.firebase_keys()

def test_certificate_download_size_is_bounded(env,monkeypatch):
    class Response:
        headers={}
        def __enter__(self):return self
        def __exit__(self,*_):pass
        def read(self,limit):return b'x'*limit
    monkeypatch.setattr(a,'_firebase_keys',{'keys':{},'expires':0})
    monkeypatch.setattr(a,'urlopen',lambda *args,**kwargs:Response())
    with pytest.raises(ValueError,match='public_key_body_limit'):a.firebase_keys()

def test_ticket_target_is_authoritative_after_shared_cookie_changes_account(google):
    env,token,_,_=google;c,sent,_=env
    def email_cookie(email):
        assert c.post('/api/v1/account/email/code',json={'email':email}).status_code==200
        r=c.post('/api/v1/account/email/verify',headers=headers(),json={'email':email,'code':sent[-1][1]})
        assert r.status_code==200
        return r.json()['user']
    first=email_cookie('first-tab@example.com')
    cached=c.get('/api/v1/account/me').json()
    second=email_cookie('second-tab@example.com')
    start=c.post('/api/v1/account/google-web/link/start',headers=headers(),json={})
    assert start.status_code==200
    assert start.json()['target']=={'id':second['id'],'email':second['email']}
    assert start.json()['target']['id']!=cached['id']
    result=c.post('/api/v1/account/google-web/link/confirm',headers=headers(),json={'ticket':start.json()['ticket'],'idToken':token(),'confirm':True})
    assert result.status_code==200
    with a.database() as db:
        assert db.execute('select user_id from identities where provider=?',(a.firebase_provider(),)).fetchone()[0]==second['id']
        assert db.execute('select count(*) from identities where user_id=?',(first['id'],)).fetchone()[0]==0


def configure_admin(env):
    c, _, path = env
    cfg = json.loads(path.read_text())
    cfg.update(firebase_api_key='synthetic', firebase_auth_domain='legacy-project.firebaseapp.com',
               firebase_project_id='legacy-project', firebase_app_id='synthetic')
    path.write_text(json.dumps(cfg))


def admin_token(token, **kw):
    return token(email='sunsx@outlook.com', **kw)


@pytest.mark.parametrize('enabled', [False, True])
def test_dedicated_google_toggle_preserves_admin_email_sessions_and_legacy_data(google, enabled):
    env, token, _, _ = google
    c, _, path = env
    configure_admin(env)
    boss, h = login(env, 'sunsx@outlook.com')
    with a.database() as db:
        db.execute('INSERT INTO identities VALUES (?,?,?,NULL)', ('firebase', 'firebase-user', boss['user']['id']))
    cfg = json.loads(path.read_text()); cfg['firebase_google_web_enabled'] = enabled; path.write_text(json.dumps(cfg))
    for flow in ('firebase', 'google-web'):
        r=c.get('/api/v1/account/'+flow+'/config')
        assert r.status_code == (200 if enabled else 503)
        if enabled: assert r.json()['projectId'] == a.FIREBASE_WEB['projectId']
    assert c.post('/api/v1/account/firebase/login', headers=headers(), json={'idToken':admin_token(token)}).status_code == (409 if enabled else 503)
    assert c.get('/api/v1/admin/users', headers=h).status_code == 200
    assert c.get('/api/v1/account/me', headers=h).status_code == 200
    assert login(env, 'other-email@example.com')[0]['user']['verified']
    with a.database() as db:
        assert db.execute("SELECT count(*) FROM identities WHERE provider='firebase'").fetchone()[0] == 1


def test_unbound_admin_requires_existing_email_proof_and_cross_flow_tickets_fail(google):
    env, token, _, _ = google
    c, _, _ = env
    configure_admin(env)
    assert c.post('/api/v1/account/firebase/login', headers=headers(), json={'idToken': admin_token(token)}).json()['detail'] == 'admin_identity_link_required'
    with a.database() as db:
        assert db.execute('SELECT count(*) FROM users').fetchone()[0] == 0
    _, member = login(env, 'member@example.com')
    assert c.post('/api/v1/account/firebase/link/start', headers=headers(member), json={}).status_code == 403
    boss, h = login(env, 'sunsx@outlook.com')
    public = c.post('/api/v1/account/google-web/link/start', headers=headers(h), json={}).json()['ticket']
    body = {'ticket':public, 'idToken':admin_token(token), 'confirm':True}
    assert c.post('/api/v1/account/firebase/link/confirm', headers=headers(h), json=body).status_code == 409
    start = c.post('/api/v1/account/firebase/link/start', headers=headers(h), json={}).json()
    assert start['target']['id'] == boss['user']['id']
    body['ticket'] = start['ticket']
    assert c.post('/api/v1/account/firebase/link/confirm', headers=headers(h), json=body).status_code == 200
    assert c.post('/api/v1/account/firebase/login', headers=headers(), json={'idToken':admin_token(token)}).status_code == 200
    with a.database() as db:
        assert db.execute('SELECT provider FROM identities').fetchone()[0] == 'firebase:bobtv-8c79f'


def test_equal_raw_uid_in_different_projects_does_not_cross_accounts(google):
    env, token, _, _ = google
    c, _, _ = env
    configure_admin(env)
    boss, h = login(env, 'sunsx@outlook.com')
    with a.database() as db:
        db.execute('INSERT INTO identities VALUES (?,?,?,NULL)', ('firebase', 'firebase-user', boss['user']['id']))
    member, mh = login(env, 'member@example.com')
    assert bind(c, mh, token()).status_code == 200
    public = c.post('/api/v1/account/google-web/login', headers=headers(), json={'idToken':token()})
    assert public.json()['user']['id'] == member['user']['id']
    assert not public.json()['user']['admin']
    admin = c.post('/api/v1/account/firebase/login', headers=headers(), json={'idToken':admin_token(token)})
    assert admin.status_code == 403
    assert c.get('/api/v1/admin/users',headers=h).status_code == 200


def test_csp_and_both_pages_use_only_dedicated_project(google):
    env, _, _, _ = google
    c, _, _ = env
    configure_admin(env)
    assert 'frame-src https://bobtv-8c79f.firebaseapp.com;' in c.get('/admin/account-link').headers['content-security-policy']
    assert 'frame-src https://bobtv-8c79f.firebaseapp.com;' in c.get('/account').headers['content-security-policy']
    assert '/admin/account-link' in c.get('/admin/route-leads').text


def test_admin_link_requires_same_verified_admin_email_and_confirmation(google):
    env, token, _, _ = google
    c, _, _ = env
    configure_admin(env)
    _, h = login(env, 'sunsx@outlook.com')
    ticket = c.post('/api/v1/account/firebase/link/start', headers=headers(h), json={}).json()['ticket']
    body = {'ticket':ticket, 'idToken':admin_token(token), 'confirm':False}
    assert c.post('/api/v1/account/firebase/link/confirm', headers=headers(h), json=body).status_code == 400
    body.update(confirm=True, idToken=token(email='different@example.com'))
    assert c.post('/api/v1/account/firebase/link/confirm', headers=headers(h), json=body).status_code == 403
    body['idToken'] = token(aud='legacy-project',iss='https://securetoken.google.com/legacy-project')
    assert c.post('/api/v1/account/firebase/link/confirm', headers=headers(h), json=body).status_code == 401
    with a.database() as db:
        assert db.execute('SELECT count(*) FROM identities').fetchone()[0] == 0


def test_public_binding_and_session_survive_administrator_config_removal(google):
    env, token, _, _ = google
    c, _, path = env
    configure_admin(env)
    user, h = login(env, 'member@example.com')
    assert bind(c, h, token()).status_code == 200
    assert c.post('/api/v1/account/google-web/login', headers=headers(), json={'idToken':token()}).status_code == 200
    cfg = json.loads(path.read_text())
    for key in ('firebase_api_key', 'firebase_project_id', 'firebase_app_id', 'firebase_auth_domain'):
        cfg.pop(key)
    path.write_text(json.dumps(cfg))
    assert c.get('/api/v1/account/firebase/config').json()['projectId'] == a.FIREBASE_WEB['projectId']
    assert c.get('/api/v1/account/me').json()['id'] == user['user']['id']
    assert c.post('/api/v1/account/google-web/login', headers=headers(), json={'idToken':token()}).status_code == 200


def test_existing_project_scoped_admin_uid_cannot_be_rebound_to_another_user(google):
    env, token, _, _ = google
    c, _, _ = env
    boss, h = login(env, 'sunsx@outlook.com')
    with a.database() as db:
        db.execute('INSERT INTO identities VALUES (?,?,?,NULL)', ('firebase-admin:bobtv-8c79f', 'firebase-user', boss['user']['id']))
    _, member = login(env, 'member@example.com')
    assert bind(c, member, token()).status_code == 409
    assert bind(c, h, admin_token(token)).status_code == 200
    with a.database() as db:
        assert db.execute('SELECT count(*) FROM identities').fetchone()[0] == 2


def test_one_dedicated_identity_has_one_owner_across_admin_and_public_flows(google,monkeypatch):
    env, token, _, _ = google
    c, _, path = env
    boss, h = login(env, 'sunsx@outlook.com')
    ticket = c.post('/api/v1/account/firebase/link/start', headers=headers(h), json={}).json()['ticket']
    assert c.post('/api/v1/account/firebase/link/confirm', headers=headers(h), json={'ticket':ticket,'idToken':admin_token(token),'confirm':True}).status_code == 200
    for flow in ('firebase','google-web'):
        assert c.post('/api/v1/account/'+flow+'/login', headers=headers(), json={'idToken':admin_token(token)}).json()['user']['id'] == boss['user']['id']
    _, member = login(env,'member@example.com')
    assert bind(c, member, admin_token(token)).status_code == 409
    cfg=json.loads(path.read_text());cfg['firebase_google_web_enabled']=False;path.write_text(json.dumps(cfg))
    assert c.post('/api/v1/account/firebase/login',headers=headers(),json={'idToken':admin_token(token)}).status_code == 503
    assert c.get('/api/v1/admin/users',headers=h).status_code == 200
    now=a.time.time();monkeypatch.setattr(a.time,'time',lambda:now+61)
    assert login(env,'sunsx@outlook.com')[0]['user']['admin']
    with a.database() as db:
        assert db.execute('SELECT count(*) FROM identities').fetchone()[0] == 1


def test_existing_conflicting_dedicated_project_mappings_require_review_not_login(google):
    env, token, _, _ = google
    c, _, _ = env
    boss, bh=login(env,'sunsx@outlook.com');member,mh=login(env,'member@example.com')
    with a.database() as db:
        db.execute('INSERT INTO identities VALUES (?,?,?,NULL)',('firebase-admin:bobtv-8c79f','firebase-user',boss['user']['id']))
        db.execute('INSERT INTO identities VALUES (?,?,?,NULL)',('firebase:bobtv-8c79f','firebase-user',member['user']['id']))
    for flow in ('firebase','google-web'):
        result=c.post('/api/v1/account/'+flow+'/login',headers=headers(),json={'idToken':admin_token(token)})
        assert result.status_code==409 and result.json()['detail']=='identity_already_linked'
    assert c.get('/api/v1/admin/users',headers=bh).status_code==200
    assert c.get('/api/v1/account/me',headers=mh).status_code==200
    with a.database() as db:assert db.execute('SELECT count(*) FROM identities').fetchone()[0]==2
