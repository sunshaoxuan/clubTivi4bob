'use strict';
const googleFlow = window.location.pathname === '/admin/account-link' ? 'firebase' : 'google-web';
const $ = id => document.getElementById(id);
const ERRORS = {
  admin_identity_link_required: '请先验证现有管理员邮箱，再明确关联管理员 Google 身份。',
  admin_required: '仅现有管理员账号可关联该入口。',
  firebase_link_required: '请先通过邮箱验证登录 BobTV，再明确关联 Google。',
  email_reauthentication_required: '请重新输入邮箱验证码，再关联 Google。',
  google_reauthentication_required: '请重新验证 Google 账号后再关联。',
  identity_already_linked: '该身份已有绑定，未修改任何账号。',
  invalid_link_ticket: '关联已过期或已完成，请重新开始。',
  explicit_confirmation_required: '关联需要明确确认。',
  invalid_firebase_token: 'Google 登录凭证无效，请重试。',
  firebase_unconfigured: 'Google 登录尚未启用，请使用邮箱登录。',
  account_disabled: '账号不可用。', login_required: '请先登录。',
  invalid_or_expired_code: '验证码无效或已过期。', rate_limited: '操作过于频繁，请稍后重试。',
  'auth/popup-closed-by-user': '登录窗口已关闭。', 'auth/popup-blocked': '请允许 Google 登录弹窗。',
  'auth/unauthorized-domain': '当前域名尚未获得 Firebase 登录授权。'
};
let me = null, firebaseConfig = null, auth = null, busy = false;
const status = text => { $('status').textContent = text; };
async function api(path, body) {
  const response = await fetch('/api/v1/account/' + path, {
    method: body === undefined ? 'GET' : 'POST', credentials: 'same-origin',
    headers: body === undefined ? {} : {'Content-Type': 'application/json'},
    body: body === undefined ? undefined : JSON.stringify(body), cache: 'no-store'
  });
  const result = await response.json();
  if (!response.ok) { const e = new Error(ERRORS[result.detail] || '操作未完成，请重试。'); e.code = result.detail; throw e; }
  return result;
}
function paint() {
  $('profile').hidden = !me;
  $('identity').textContent = me ? me.email : '';
  $('google').hidden = !firebaseConfig || !auth;
  $('link').hidden = !me || !firebaseConfig || !auth;
  $('binding-help').hidden = !firebaseConfig;
}
async function refresh() { me = await api('me').catch(e => { if (e.code === 'login_required') return null; throw e; }); paint(); }
async function action(fn) {
  if (busy) return;
  busy = true; document.querySelectorAll('button').forEach(b => { b.disabled = true; });
  try { await fn(); } catch (e) { status(ERRORS[e.code] || e.message || '操作未完成，请重试。'); }
  finally { busy = false; document.querySelectorAll('button').forEach(b => { b.disabled = false; }); }
}
async function sdk() {
  if (auth) return auth;
  for (const file of ['firebase-app-compat.js', 'firebase-auth-compat.js']) {
    await new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = 'https://www.gstatic.com/firebasejs/12.1.0/' + file;
      script.onload = resolve; script.onerror = () => reject(new Error('Google 登录组件暂时无法加载。'));
      document.head.append(script);
    });
  }
  const app = firebase.initializeApp(firebaseConfig, 'bobtv-web-google');
  auth = app.auth();
  await auth.setPersistence(firebase.auth.Auth.Persistence.NONE);
  return auth;
}
async function google(link) {
  // Explicit user action and existing BobTV verification precede account linking.
  const client = auth;
  if (!client) throw new Error('Google 登录组件尚未就绪。');
  try {
    const provider = new firebase.auth.GoogleAuthProvider();
    provider.setCustomParameters({prompt: 'select_account'});
    const result = await client.signInWithPopup(provider);
    const ticket = link ? await api(googleFlow + '/link/start', {}) : null;
    if (link) {
      if (!ticket.target || typeof ticket.target.id !== 'string' || typeof ticket.target.email !== 'string') throw new Error('关联目标无法核实，请重新开始。');
      if (!window.confirm('将 Google 账号 ' + (result.user.email || '') + ' 关联到 BobTV 账号 ' + ticket.target.email + '？')) return;
    }
    const idToken = await result.user.getIdToken(true);
    if (link) {
      await api(googleFlow + '/link/confirm', {ticket: ticket.ticket, idToken, confirm: true});
      status('Google 账号已关联。');
    } else { await api(googleFlow + '/login', {idToken}); status('已登录。'); }
    await refresh();
  } finally { await client.signOut().catch(() => {}); }
}
$('send').onclick = () => action(async () => {
  if (!$('email').reportValidity()) return;
  await api('email/code', {email: $('email').value}); status('验证码已发送，十分钟内有效。');
});
$('email-form').onsubmit = e => { e.preventDefault(); action(async () => {
  await api('email/verify', {email: $('email').value, code: $('code').value});
  $('code').value = ''; status('已注册成功，等待数据包同步'); await refresh();
}); };
$('google').onclick = () => action(() => google(false));
$('link').onclick = () => action(() => google(true));
$('logout').onclick = () => action(async () => {
  await api('logout', {}); if (auth) await auth.signOut(); me = null; paint(); status('已退出登录。');
});
(async () => {
  firebaseConfig = await api(googleFlow + '/config').catch(e => { if (e.code === 'firebase_unconfigured') return null; throw e; });
  if (firebaseConfig) {
    try { await sdk(); } catch (e) { status(e.message); }
  }
  await refresh();
})().catch(e => status(e.message));
