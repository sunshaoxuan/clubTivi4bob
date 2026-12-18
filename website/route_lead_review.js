'use strict';
const $ = id => document.getElementById(id);
const STATUS = {pending: '待核准', approved: '已核准', rejected: '已拒绝'};
const REASON = {token: '带令牌', bare_ip: '裸 IP', unlisted_origin: '来源未列名单'};
const PROVIDERS = {google: '使用 Google 登录', microsoft: '使用 Microsoft 登录', apple: '使用 Apple 登录'};
let firebaseApp = null, firebaseAuth = null;
const ERRORS = {login_required: '请先登录', admin_required: '该账号不是管理员，无法进入。', sso_required: '请通过已配置的单点登录方式进入管理页面。',
  provider_unconfigured: '该登录方式尚未配置', rate_limited: '操作过于频繁，请稍后重试', invalid_firebase_token: '登录凭证无效，请重试',
  admin_identity_link_required: '请先前往管理员关联页，验证现有管理员邮箱并确认关联 Google。',
  firebase_unconfigured: '单点登录尚未配置', firebase_link_required: '请先前往账号页，通过邮箱验证后明确关联 Google。', 'auth/unauthorized-domain': 'Firebase 拒绝登录：本网域尚未获得授权。',
  'auth/popup-blocked': '请允许弹出登录窗口', 'auth/popup-closed-by-user': '登录窗口已关闭', 'auth/cancelled-popup-request': '登录已取消'};
const MISMATCH = /不符|错误|占位|广告|测试图|未授权|试用/;
let leads = [], catalogue = {}, filter = '', generation = 0;
// Where an approved address stands: review database -> route inventory -> catalogue clients download.
const STAGE = {awaiting_apply: ['待入库（每 2 分钟处理）', 'warn'], skipped: ['未能入库', 'bad'], missing: ['库中已不存在', 'bad'],
  blocked: ['已入库，已被停用', 'bad'], in_inventory: ['已入库，等待目录发布', 'warn'], live: ['已上线', 'ok']};

// Messages go to the sign-in card while signed out and to the hero once signed in. A code is the
// one Firebase or the server returned, shown as is so the cause can be looked up.
function status(message, code) {
  const box = document.body.classList.contains('signed-in') ? $('status') : $('signin-note');
  $('status').replaceChildren(); $('signin-note').replaceChildren();
  if (message) box.append(el('span', null, message));
  if (code) { const c = el('span', 'code', '错误码'); c.append(el('code', null, code)); box.append(c); }
  if (code === 'auth/unauthorized-domain') {
    const fix = el('span', 'fix', '处理：在 Firebase 控制台 Authentication → Settings → Authorized domains 添加 ');
    fix.append(el('code', null, location.hostname), ' 后重试。'); box.append(fix);
  }
}
function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; }
function tag(text, cls) { return el('span', 'tag ' + (cls || ''), text); }

async function api(path, method = 'GET', body) {
  const r = await fetch('/api/v1/' + path, {method, credentials: 'same-origin', cache: 'no-store',
    headers: body ? {'Content-Type': 'application/json'} : {}, body: body ? JSON.stringify(body) : undefined});
  const data = await r.json().catch(() => ({}));
  if (!r.ok) { const e = Error(ERRORS[data.detail] || (typeof data.detail === 'string' ? data.detail : '请求失败')); e.code = data.detail; throw e; }
  return data;
}

async function showSignin(message, code) {
  document.body.classList.remove('signed-in');
  $('review').hidden = true; $('stats').hidden = true; $('session').hidden = true; $('signin').hidden = false; status(message, code);
  const config = await api('account/config').catch(() => ({}));
  let fb = null, firebaseState = 'unknown';
  try {
    fb = await api('account/firebase/config');
    firebaseState = fb ? 'configured' : 'unknown';
  } catch (e) {
    // Only an explicit server-disabled response restores the existing native
    // Google choice. SDK/config transport failures must not silently switch it.
    if (e.code === 'firebase_unconfigured') firebaseState = 'disabled';
    else if (!message) status('Google 登录配置暂时无法读取，可使用其他已配置的单点登录方式。');
  }
  $('providers').replaceChildren();
  const nativeProviders = firebaseState === 'disabled' ? ['google', 'microsoft', 'apple'] : ['microsoft', 'apple'];
  for (const p of nativeProviders) {
    if (!config[p]) continue;
    const b = el('button', 'button primary', PROVIDERS[p]); b.type = 'button';
    b.onclick = () => providerLogin(p).catch(e => status(e.message));
    $('providers').append(b);
  }
  if (fb) {
    try {
      if (fb.projectId !== 'bobtv-8c79f') throw Object.assign(Error(), {code: 'firebase_project_mismatch'});
      if (!window.firebase) throw Object.assign(Error(), {code: 'firebase_sdk_unavailable'});
      if (!firebaseAuth) {
        if (!firebaseApp) firebaseApp = firebase.initializeApp(fb, 'bobtv-admin-review');
        const client = firebaseApp.auth();
        await client.setPersistence(firebase.auth.Auth.Persistence.NONE);
        firebaseAuth = client;
      }
      const b = el('button', 'button primary'); b.type = 'button';
      b.append(el('span', 'g', 'G'), '使用 Google 登录'); b.firstChild.setAttribute('aria-hidden', 'true');
      b.onclick = () => firebaseLogin(b).catch(e => { status(ERRORS[e.code] || 'Google 登录暂时不可用，请使用其他已配置的单点登录方式或稍后重试。', e.code); });
      $('providers').prepend(b);
    } catch (e) {
      if (!message) status(e.code === 'firebase_project_mismatch' ? 'Google 项目配置不符，已停止该入口。请使用其他已配置的单点登录方式。' : 'Google 登录组件暂时不可用，请使用其他已配置的单点登录方式或稍后重试。');
    }
  }
  $('provider-hint').hidden = $('providers').children.length > 0;
  if (!$('provider-hint').hidden) $('provider-hint').textContent = '当前没有可用的单点登录入口，请稍后重试或联系管理员。';
}

async function firebaseLogin(button) {
  if (button.disabled) return;
  button.disabled = true; status('');
  try {
    const provider = new firebase.auth.GoogleAuthProvider();
    provider.setCustomParameters({prompt: 'select_account'});
    const result = await firebaseAuth.signInWithPopup(provider);
    const idToken = await result.user.getIdToken();
    // Capture the proof, then clear the SDK identity before server/network or
    // business-page work can block. The final cleanup also covers every failure.
    await firebaseAuth.signOut();
    await api('account/firebase/login', 'POST', {idToken});
    status(''); await enter();
  } finally {
    try { await firebaseAuth.signOut(); } catch {}
    button.disabled = false;
  }
}

async function providerLogin(provider) {
  // A client-held proof binds the one-time login ticket to this browser.
  const b64 = bytes => btoa(String.fromCharCode(...bytes)).replaceAll('+', '-').replaceAll('/', '_').replaceAll('=', '');
  const proof = b64(crypto.getRandomValues(new Uint8Array(32)));
  const challenge = b64(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(proof))));
  const win = window.open('about:blank', '_blank'); if (!win) throw Error('请允许弹出登录窗口');
  let start;
  try { start = await api('account/oauth/start', 'POST', {provider, proof: challenge}); win.location = start.url; } catch (e) { win.close(); throw e; }
  status('请在新窗口完成登录…');
  const run = ++generation;
  for (let i = 0; i < 100 && run === generation; i++) {
    await new Promise(r => setTimeout(r, 3000));
    const result = await api('account/oauth/poll', 'POST', {ticket: start.ticket, proof});
    if (!result.pending) { win.close(); status(''); await enter(); return; }
  }
  throw Error('登录已过期，请重试');
}

let loadedAt = null, refreshing = false;
async function load() { const r = await api('admin/route-leads'); leads = r.leads; catalogue = r.catalogue || {}; loadedAt = new Date(); }

// Approved addresses still on their way to the catalogue: refresh until they are live.
const inFlight = () => leads.some(l => l.stage === 'awaiting_apply' || l.stage === 'in_inventory');
async function refresh(manual) {
  if (refreshing || $('review').hidden) return;
  refreshing = true; if (manual) $('refresh').disabled = true;
  try { await load(); render(); if (manual) status('已刷新'); }
  catch (e) { if (e.code === 'login_required' || e.code === 'sso_required') await showSignin(e.message, e.code); else if (manual) status(e.message, e.code); }
  finally { refreshing = false; if ($('refresh')) $('refresh').disabled = false; }
}
setInterval(() => { if (document.visibilityState === 'visible' && inFlight()) refresh(false); }, 60000);
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') refresh(false); });

async function enter() {
  try {
    const me = await api('account/me');
    await load();
    $('who').textContent = me.email || ''; $('who').title = me.email || ''; $('session').hidden = false;
    document.body.classList.add('signed-in'); status('');
    $('signin').hidden = true; $('review').hidden = false; $('stats').hidden = false; render();
  } catch (e) {
    if (e.code === 'sso_required' || e.code === 'admin_required') await api('account/logout', 'POST').catch(() => {});
    await showSignin(e.code === 'login_required' ? '' : e.message, e.code === 'login_required' ? '' : e.code);
  }
}

async function decide(ids, next, focusAfter) {
  if (!ids.length) { status('这一组没有待核准的线路。已拒绝的线路不会被整组操作，请在卡片上单独恢复。'); return; }
  if (next === 'approved' && ids.length > 1 && !confirm(`确认核准 ${ids.length} 条待核准线路进入公开目录？已拒绝的不包含在内。`)) return;
  if (next === 'rejected' && ids.length > 1 && !confirm(`确认拒绝 ${ids.length} 条待核准线路？`)) return;
  if (next === 'approved' && ids.length === 1 && leads.find(l => l.id === ids[0])?.status === 'rejected' &&
      !confirm('这条线路已被拒绝，确认改为核准并进入公开目录？')) return;
  try {
    const r = await api('admin/route-leads/decision', 'POST', {ids, status: next});
    status(next === 'approved' ? `已核准 ${r.changed} 条：约 2 分钟内入库，下一次目录发布（每 30 分钟）后上线。` : `已更新 ${r.changed} 条。`);
    await load(); render(); moveFocus(focusAfter);
  } catch (e) { if (e.code === 'login_required' || e.code === 'sso_required') await showSignin(e.message, e.code); else status(e.message, e.code); }
}

// After a decision the cards re-render: move focus to the next card still waiting, never to a bulk button.
function moveFocus(after) {
  const cards = [...document.querySelectorAll('article.card')];
  const start = Math.max(0, cards.findIndex(c => c.dataset.id === String(after)));
  const next = cards.slice(start).concat(cards.slice(0, start)).find(c => c.classList.contains('pending') && c.dataset.id !== String(after));
  // The card itself, not one of its buttons: pressing Enter again must not decide another address.
  if (next) { next.tabIndex = -1; next.focus({preventScroll: true}); } else $('search').focus({preventScroll: true});
}

function matches(l) { return l.playable === 1 && l.content.includes('相符') && !MISMATCH.test(l.content); }

function card(l) {
  const c = el('article', 'card ' + l.status); c.dataset.id = l.id;
  const f = el('div', 'frame');
  if (l.frame) {
    const a = el('a'); a.href = `/api/v1/admin/route-leads/${l.id}/frame`; a.target = '_blank'; a.rel = 'noopener';
    const img = el('img'); img.loading = 'lazy'; img.alt = l.channel + ' 截图'; img.src = a.href; a.append(img); f.append(a);
  } else f.append(el('span', null, l.playable === 1 ? '未截到画面' : '无法播放'));
  f.append(tag(STATUS[l.status], 'state' + (l.status === 'approved' ? ' lilac' : '')));
  c.append(f);
  const b = el('div', 'body');
  b.append(el('h3', null, l.channel));
  const t = el('div', 'tags');
  t.append(tag(STATUS[l.status], 'status-' + l.status));
  t.append(tag(l.playable === 1 ? '复测能播' : l.playable === 0 ? '复测不能播' : '未复测', l.playable === 1 ? 'ok' : 'bad'));
  if (l.content) t.append(tag(l.content, MISMATCH.test(l.content) ? 'bad' : l.content.includes('相符') ? 'ok' : 'warn'));
  t.append(tag(REASON[l.reason] || l.reason, 'warn'));
  if (l.stage) {
    const [label, kind] = STAGE[l.stage] || [l.stage, 'warn'];
    const s = tag(l.stage === 'skipped' ? `${label}：${l.outcome.slice(5)}` : label, kind);
    if (l.routeId) s.title = `线上目录 ${catalogue.version || ''} · ${l.catalogChannelId} · ${l.routeId}`;
    t.append(s);
  }
  b.append(t);
  const u = el('div', 'url', l.url); u.title = l.url; b.append(u);
  if (l.decidedBy) b.append(el('div', 'decided', `${STATUS[l.status]} · ${l.decidedBy} · ${new Date(l.decidedAt * 1000).toLocaleString()}`));
  const a = el('div', 'actions');
  // A rejected card offers restoring to pending first; approving it again is a plain, confirmed button.
  const choices = l.status === 'rejected' ? [['pending', '恢复为待定'], ['approved', '改为核准']]
    : [['approved', '核准'], ['rejected', '拒绝'], ['pending', '待定']].filter(([s]) => s !== l.status);
  for (const [s, label] of choices) {
    const btn = el('button', s === 'approved' && l.status !== 'rejected' ? 'approve' : '', label); btn.type = 'button';
    btn.onclick = () => decide([l.id], s, l.id); a.append(btn);
  }
  b.append(a); c.append(b);
  return c;
}

function stat(value, label, accent) { const s = el('div', 'stat' + (accent ? ' accent' : '')); s.append(el('b', null, value), el('span', null, label)); return s; }

function render() {
  const count = f => leads.filter(f).length;
  if (!$('refresh')) {
    const btn = el('button', 'button secondary small', '刷新状态'); btn.type = 'button'; btn.id = 'refresh'; btn.onclick = () => refresh(true);
    const when = el('span', 'refreshed'); when.id = 'refreshed'; when.setAttribute('aria-live', 'polite');
    document.querySelector('.toolbar').append(btn, when);
  }
  $('refreshed').textContent = loadedAt ? `更新于 ${loadedAt.toLocaleTimeString()}${inFlight() ? ' · 有线路在上线途中，每分钟自动刷新' : ''}` : '';
  $('stats').replaceChildren(stat(leads.length, '线路总数'), stat(count(l => l.status === 'pending'), '待核准', true),
    stat(count(l => l.status === 'approved'), '已核准'), stat(count(l => l.status === 'rejected'), '已拒绝'), stat(count(l => l.inInventory), '已入库'), stat(count(l => l.live), '已上线'),
    stat(count(l => l.playable === 1), '复测能播'), stat(count(matches), '画面相符'));
  const q = $('search').value.trim().toLowerCase();
  const shown = leads.filter(l => (!filter || l.status === filter) && (!$('playable').checked || l.playable === 1) &&
    (!$('matching').checked || matches(l)) && (!q || [l.channel, l.url, l.source, l.group].join(' ').toLowerCase().includes(q)));
  const groups = new Map();
  for (const l of shown) { if (!groups.has(l.group)) groups.set(l.group, []); groups.get(l.group).push(l); }
  const open = new Set([...document.querySelectorAll('details.group[open]')].map(d => d.dataset.group));
  $('groups').replaceChildren();
  for (const [g, list] of [...groups].sort((a, b) => b[1].length - a[1].length)) {
    const d = el('details', 'group'); d.dataset.group = g; d.open = open.has(g) || groups.size === 1;
    const s = el('summary');
    const all = leads.filter(l => l.group === g), done = all.filter(l => l.status !== 'pending').length;
    s.append(el('h2', null, g), el('span', 'meta', `${list.length} 条 · 能播 ${list.filter(l => l.playable === 1).length} · 画面相符 ${list.filter(matches).length} · 已核准 ${list.filter(l => l.status === 'approved').length} · 已拒绝 ${list.filter(l => l.status === 'rejected').length}`));
    const p = el('span', 'progress'); const i = el('i'); i.style.width = `${Math.round(100 * done / all.length)}%`; p.append(i); p.title = `已处理 ${done}/${all.length}`; s.append(p);
    const bulk = el('span', 'bulk');
    // Bulk actions only touch pending addresses; rejected or approved ones change one card at a time.
    const pending = list.filter(l => l.status === 'pending');
    const bulkButton = (cls, label, ids, next) => {
      const btn = el('button', 'button small ' + cls, `${label}（${ids.length}）`); btn.type = 'button'; btn.disabled = !ids.length;
      btn.title = '只包含待核准的线路，不含已拒绝或已核准的';
      btn.onclick = e => { e.preventDefault(); decide(ids, next); };
      return btn;
    };
    const ok = bulkButton('primary', '核准画面相符的', pending.filter(matches).map(l => l.id), 'approved');
    const every = bulkButton('secondary', '核准待核准且能播的', pending.filter(l => l.playable === 1).map(l => l.id), 'approved');
    const no = bulkButton('secondary', '拒绝全部待核准', pending.map(l => l.id), 'rejected');
    bulk.append(ok, every, no); s.append(bulk); d.append(s);
    const cards = el('div', 'cards'); for (const l of list) cards.append(card(l)); d.append(cards);
    $('groups').append(d);
  }
  $('empty').hidden = shown.length > 0;
}

for (const b of $('status-filter').querySelectorAll('button')) b.onclick = () => {
  filter = b.dataset.status;
  for (const x of $('status-filter').querySelectorAll('button')) x.setAttribute('aria-pressed', String(x === b));
  render();
};
$('search').oninput = render; $('playable').onchange = render; $('matching').onchange = render;
$('logout').onclick = async () => { await api('account/logout', 'POST').catch(() => {}); location.reload(); };
enter();
