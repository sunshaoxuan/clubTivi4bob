'use strict';
// The /admin console: sign-in, navigation, overview and account management. Route review is
// defined by route_lead_review.js (loaded first) and shown here as the "route-leads" panel.
const $ = id => document.getElementById(id);
const PROVIDERS = {google: '使用 Google 登录', microsoft: '使用 Microsoft 登录', apple: '使用 Apple 登录'};
let firebaseApp = null, firebaseAuth = null, generation = 0, me = null;
const ERRORS = {login_required: '请先登录', admin_required: '该账号不是管理员，无法进入。', sso_required: '请通过已配置的单点登录方式进入管理页面。',
  provider_unconfigured: '该登录方式尚未配置', rate_limited: '操作过于频繁，请稍后重试', invalid_firebase_token: '登录凭证无效，请重试',
  admin_identity_link_required: '请先前往管理员关联页，验证现有管理员邮箱并确认关联 Google。',
  firebase_unconfigured: '单点登录尚未配置', firebase_link_required: '请先前往账号页，通过邮箱验证后明确关联 Google。', 'auth/unauthorized-domain': 'Firebase 拒绝登录：本网域尚未获得授权。',
  'auth/popup-blocked': '请允许弹出登录窗口', 'auth/popup-closed-by-user': '登录窗口已关闭', 'auth/cancelled-popup-request': '登录已取消',
  invalid_or_expired_code: '验证码错误或已过期', email_delivery_failed: '验证码邮件暂时发送失败', email_unconfigured: '验证码邮件尚未配置',
  invalid_email: '邮箱格式不正确', email_exists: '该邮箱已有账号', provider_email_immutable: '通过第三方登录的账号，邮箱不能在这里修改',
  cannot_remove_own_admin_access: '不能禁用自己，或撤销自己的管理员身份', cannot_revoke_own_sessions: '不能撤销自己的登录，请使用右上角的退出',
  user_not_found: '找不到该用户', account_disabled: '该账号已被禁用', invalid_query: '查询条件无效'};
const PANELS = {
  overview: ['管理后台', '账号和线路审核的现状，点任一数字进入对应列表。'],
  accounts: ['账号管理', '查看、创建和编辑用户账号，查看登录情况并撤销登录。管理员身份由服务器上的管理员名单决定。'],
  'route-leads': ['线路审核', '带账号令牌、裸 IP 或来源不在公开平台名单里的线路，默认不进公开目录。核准后约 2 分钟入库，下一次目录发布（每 30 分钟）后上线；撤回会重新停用，不删除任何记录。'],
};
const METHODS = {email: '邮箱验证码', google: 'Google', apple: 'Apple', microsoft: 'Microsoft', firebase: 'Google'};
const ACTIONS = {create: '创建账号', update: '修改账号', 'revoke-sessions': '撤销全部登录', 'firebase-login': 'Google 登录', 'firebase-link': '关联 Google'};

// Messages go to the sign-in card while signed out and below the page title once signed in. A code is
// the one Firebase or the server returned, shown as is so the cause can be looked up.
function status(message, code) {
  const box = document.body.classList.contains('signed-in') ? $('status') : $('signin-note');
  $('status').replaceChildren(); $('signin-note').replaceChildren();
  if (message) box.append(el('span', null, message));
  if (code) { const c = el('span', 'code', '错误码'); c.append(el('code', null, code)); box.append(c); }
  $('link-hint').hidden = !['firebase_link_required', 'admin_identity_link_required'].includes(code);
  if (code === 'auth/unauthorized-domain') {
    const fix = el('span', 'fix', '处理：在 Firebase 控制台 Authentication → Settings → Authorized domains 添加 ');
    fix.append(el('code', null, location.hostname), ' 后重试。'); box.append(fix);
  }
}
function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; }
function tag(text, cls) { return el('span', 'tag ' + (cls || ''), text); }
const when = ts => ts ? new Date(ts * 1000).toLocaleString('zh-CN', {year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit'}) : '—';
function ago(ts) {
  if (!ts) return '从未';
  const s = Math.max(0, Date.now() / 1000 - ts);
  return s < 60 ? '刚刚' : s < 3600 ? `${Math.floor(s / 60)} 分钟前` : s < 86400 ? `${Math.floor(s / 3600)} 小时前` : s < 30 * 86400 ? `${Math.floor(s / 86400)} 天前` : when(ts);
}

async function api(path, method = 'GET', body) {
  const r = await fetch('/api/v1/' + path, {method, credentials: 'same-origin', cache: 'no-store',
    headers: body ? {'Content-Type': 'application/json'} : {}, body: body ? JSON.stringify(body) : undefined});
  const data = await r.json().catch(() => ({}));
  if (!r.ok) { const e = Error(ERRORS[data.detail] || (typeof data.detail === 'string' ? data.detail : '请求失败')); e.code = data.detail; throw e; }
  return data;
}

// A request that found the session gone or not an administrator's: back to sign-in. True when handled.
async function authFailed(e) {
  if (e.code === 'login_required') { await showSignin('登录已过期，请重新登录。'); return true; }
  if (e.code === 'admin_required') { await api('account/logout', 'POST').catch(() => {}); await showSignin(e.message, e.code); return true; }
  return false;
}

async function showSignin(message, code) {
  me = null;
  document.body.classList.remove('signed-in');
  for (const p of Object.keys(PANELS)) $('panel-' + p).hidden = true;
  if (window.RouteReview) window.RouteReview.hide();
  $('tabs').hidden = true; $('session').hidden = true; $('guest-pill').hidden = false; $('signin').hidden = false;
  $('page-title').textContent = '管理后台'; $('page-lead').textContent = '仅限指定的管理员账号。登录后可以管理用户账号、核准替代线路。';
  status(message, code);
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

async function enter() {
  try {
    const user = await api('account/me');
    if (!user.admin) { await api('account/logout', 'POST').catch(() => {}); await showSignin(ERRORS.admin_required, 'admin_required'); return; }
    me = user;
    $('who').textContent = me.email || ''; $('who').title = me.email || ''; $('session').hidden = false; $('guest-pill').hidden = true;
    document.body.classList.add('signed-in'); status('');
    $('signin').hidden = true; $('tabs').hidden = false;
    await route();
  } catch (e) {
    await showSignin(e.code === 'login_required' ? '' : e.message, e.code === 'login_required' ? '' : e.code);
  }
}

function currentPanel() {
  const name = String(location.hash || '').replace(/^#/, '');
  return Object.prototype.hasOwnProperty.call(PANELS, name) ? name : 'overview';
}

async function route() {
  if (!me) return;
  const name = currentPanel();
  for (const p of Object.keys(PANELS)) $('panel-' + p).hidden = p !== name;
  for (const a of $('tabs').querySelectorAll('a')) { if (a.dataset.panel === name) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current'); }
  const [title, lead] = PANELS[name];
  $('page-title').textContent = title; $('page-lead').textContent = lead; $('page-eyebrow').textContent = name === 'overview' ? 'BobTV 管理后台' : '管理后台 · ' + title;
  document.title = `BobTV | ${title}`; status('');
  if (name !== 'route-leads' && window.RouteReview) window.RouteReview.hide();
  try {
    if (name === 'overview') await loadOverview();
    else if (name === 'accounts') { await loadAccounts(); await loadAudit(true); }
    else if (window.RouteReview) await window.RouteReview.show();
    else status('线路审核组件没有加载，请刷新页面。');
  } catch (e) { if (!await authFailed(e)) status(e.message, e.code); }
}

// ---- Overview -----------------------------------------------------------------------------------

function tile(value, label, onclick, accent) {
  const b = el('button', 'stat tile' + (accent ? ' accent' : '')); b.type = 'button';
  b.append(el('b', null, value), el('span', null, label)); b.onclick = onclick;
  return b;
}

async function loadOverview() {
  const o = await api('admin/overview');
  const toAccounts = filter => () => { setAccountFilter(filter); location.hash = '#accounts'; };
  const toLeads = st => () => { if (window.RouteReview) window.RouteReview.setFilter(st); location.hash = '#route-leads'; };
  const u = o.users, l = o.routeLeads;
  $('ov-users').replaceChildren(tile(u.total, '用户总数', toAccounts('all')), tile(u.admins, '管理员', toAccounts('admin')),
    tile(u.active, '当前有登录', toAccounts('active')), tile(u.recent, '近 7 天新注册', toAccounts('all')),
    tile(u.total - u.verified, '未验证', toAccounts('unverified')), tile(u.disabled, '已禁用', toAccounts('disabled')));
  $('ov-leads').replaceChildren(tile(l.pending, '待核准', toLeads('pending'), l.pending > 0), tile(l.approved, '已核准', toLeads('approved')),
    tile(l.inInventory, '已入库', toLeads('approved')), tile(l.live, '已上线', toLeads('approved')), tile(l.rejected, '已拒绝', toLeads('rejected')));
  $('ov-catalogue').textContent = o.catalogue && o.catalogue.version ? `线上目录版本 ${o.catalogue.version}（${new Date(o.catalogue.generatedAt).toLocaleString('zh-CN')} 发布）` : '';
  $('tab-pending').textContent = l.pending; $('tab-pending').hidden = !l.pending;
  renderMaintenance(o.maintenance);
}

// What each job's figures say, in the order the administrator cares about. f is one run or a day's total.
const FIGURES = {
  'public-sources': f => [`更新 ${f.refreshed || 0} 个来源`, `新线路 ${f.newRoutes || 0}`, f.failed ? `失败 ${f.failed} 个` : ''],
  'route-supply': f => [`测试 ${f.tested || 0}`, `能播 ${f.playing || 0}`, `直接上线 ${f.routesOnline || 0}`, `新频道 ${f.channelsOnline || 0}`, `待核准 ${f.toReview || 0}`],
  'route-leads': f => [`入库 ${f.added || 0}`, `撤回 ${f.withdrawn || 0}`, f.skipped ? `未能入库 ${f.skipped}` : ''],
  'route-liveness': f => [`检测 ${f.checked || 0}`, `正常 ${f.ok || 0}`, `失败 ${f.failing || 0}（含已停用的复测）`, f.denied ? `拒绝访问 ${f.denied}` : ''],
  catalog: f => [`新增线路 ${f.routesAdded || 0}`, `淘汰 ${f.routesRemoved || 0}`, `复核 ${f.checked || 0}`],
  'epg-schedules': f => [`更新 ${f.updated || 0} 个频道`, f.failed ? `失败 ${f.failed}` : ''],
  'epg-publisher': f => [f.published ? `发布 ${f.published} 次` : '无变化'],
  'epg-public-guides': f => [`读取 ${f.guidesRead || 0} 个来源`, `匹配 ${f.matched || 0}`, `新增 ${f.newChannels || 0}`, `更新 ${f.updatedChannels || 0}`, f.failed ? `来源失败 ${f.failed}` : ''],
  'epg-guide-index': f => [`已知来源 ${f.guides || 0}`, `新来源 ${f.newGuides || 0}`, `新台名 ${f.newNames || 0}`],
  'epg-guide-search': f => [`查看 ${f.repositories || 0} 个仓库`, `试读 ${f.filesRead || 0} 份`, `导入 ${f.added || 0}`, f.dropped ? `停用 ${f.dropped}` : ''],
  'epg-site-guides': f => f.pages ? [`读取 ${f.pages} 页`, `频道 ${f.channels || 0}`, `节目 ${f.programmes || 0}`] : ['没有到期的网站'],
  'epg-provider-discovery': f => [`检查 ${f.examined || 0}`, `新匹配 ${f.newMappings || 0}`],
  'epg-source-discovery': f => [`检查 ${f.searched || 0} 个频道`, `读取来源 ${f.sourcesRead || 0}`],
  'epg-runtime-health': f => [f.issues ? `问题 ${f.issues}` : '正常'],
};
const percent = (covered, listed) => listed ? `${(covered * 100 / listed).toFixed(1)}%` : '—';
const countryNames = new Intl.DisplayNames(['zh-CN'], {type: 'region'});
const countryName = code => { try { return code ? countryNames.of(code) : '未标明'; } catch { return code; } };

// How many channels have a schedule, by day and by country.
function renderCoverage(c) {
  const days = c ? c.days : [], rows = c ? c.countries : [], more = $('ov-coverage-more');
  $('ov-coverage-days').textContent = days.length ? '每日覆盖：' + days.slice(-14).map(d =>
    `${d.day.slice(5).replace('-', '/')} ${d.covered} 个（${percent(d.covered, d.listed)}）`).join(' → ') : '';
  $('ov-coverage-since').textContent = c && c.since ? `比 ${c.since.slice(5).replace('-', '/')}` : '变化';
  $('ov-coverage').replaceChildren(...(rows.length ? rows.map((r, i) => {
    const tr = el('tr'), change = r.covered - r.before, cell = el('td');
    tr.hidden = i >= 20;
    cell.append(change < 0 ? tag(`−${-change}`, 'bad') : change ? `+${change}` : '0');
    tr.append(el('td', null, countryName(r.country)), el('td', null, r.covered), el('td', null, r.listed), el('td', null, r.listed - r.covered), el('td', null, percent(r.covered, r.listed)), cell);
    return tr;
  }) : [emptyRow(6, '还没有覆盖记录')]));
  more.hidden = rows.length <= 20;
  more.onclick = () => { for (const tr of $('ov-coverage').children) tr.hidden = false; more.hidden = true; };
}
const RUN_STATE = {failed: '失败', interrupted: '中断'};
const line = (job, f) => (FIGURES[job] || (() => []))(f).filter(Boolean).join(' · ');

function runResult(job, run) {
  const cell = el('td');
  if (RUN_STATE[run.state]) cell.append(tag(RUN_STATE[run.state], 'bad'), ' ');
  cell.append(run.state ? line(job, run.figures) : '—');
  if (run.figures.note) cell.append(' ', tag(run.figures.note, 'warn'));
  return cell;
}

// The latest runs of one job, opened under its row.
function runHistory(j) {
  const tr = el('tr', 'history'), td = el('td'), table = el('table', 'admin-table compact'), body = el('tbody');
  td.colSpan = 4; tr.hidden = true;
  for (const r of j.recent) {
    const row = el('tr');
    row.append(el('td', null, when(r.started)), el('td', null, `用时 ${Math.max(0, r.finished - r.started)} 秒`), runResult(j.job, r)); body.append(row);
  }
  table.append(body); td.append(table); tr.append(td);
  return tr;
}

function renderMaintenance(m) {
  const day = (m && m.day) || {}, jobs = m ? m.jobs : [], of = (job, key) => jobs.find(j => j.job === job)?.totals[key] || 0;
  const figure = (value, label) => { const s = el('div', 'stat'); s.append(el('b', null, value), el('span', null, label)); return s; };
  // What clients download, not what the server holds internally.
  const guide = m && m.guide, today = m && m.coverage && m.coverage.days.at(-1);
  const coverage = figure(guide ? guide.channels : '—', today ? `有节目单的频道，覆盖率 ${percent(today.covered, today.listed)}` : '已发布节目单的频道');
  renderCoverage(m && m.coverage);
  if (guide) coverage.append(guide.channels < guide.dayHigh * 0.9 ? tag(`比 24 小时最高少 ${guide.dayHigh - guide.channels}`, 'bad')
    : el('span', null, `24 小时 ${guide.dayLow} 至 ${guide.dayHigh}`));
  $('ov-day').replaceChildren(figure(day.routesAdded || 0, '24 小时新增线路'), figure(day.channelsAdded || 0, '24 小时新增频道'),
    figure(day.routesRemoved || 0, '24 小时淘汰线路'), figure(of('epg-schedules', 'updated'), '24 小时节目单更新次数'), coverage);
  $('ov-jobs').replaceChildren(...(jobs.length ? jobs.flatMap(j => {
    const tr = el('tr'), name = el('div', 'who-cell'), last = el('div', 'who-cell when-cell'), history = runHistory(j);
    const cell = content => { const td = el('td'); td.append(content); return td; };
    const toggle = el('button', 'history-toggle', j.label); toggle.type = 'button'; toggle.title = '查看最近 20 次运行';
    toggle.disabled = !j.recent.length; toggle.setAttribute('aria-expanded', 'false');
    toggle.onclick = () => { history.hidden = !history.hidden; toggle.setAttribute('aria-expanded', String(!history.hidden)); };
    name.append(toggle, el('span', null, j.schedule));
    last.append(el('strong', null, ago(j.finished)), el('span', null, j.finished ? when(j.finished) : ''));
    if (j.late) last.append(tag('超时未运行', 'bad'));
    tr.append(cell(name), cell(last), runResult(j.job, j), el('td', null, j.runs ? `${j.runs} 次${j.failures ? `（${j.failures} 次未完成）` : ''} · ${line(j.job, j.totals)}` : '—'));
    return [tr, history];
  }) : [emptyRow(4, m ? '还没有运行记录' : '运行记录暂时无法读取')]));
  const names = c => [['上线', c.routesAddedNames], ['下线', c.routesRemovedNames]].filter(([, n]) => n && n.length)
    .map(([label, n]) => `${label}：${n.slice(0, 8).join('、')}${n.length > 8 ? ' 等' : ''}`).join('；');
  $('ov-changes').replaceChildren(...(m && m.changes.length ? m.changes.map(c => {
    const tr = el('tr');
    tr.append(el('td', null, when(c.finished)), el('td', null, `+${c.routesAdded} / −${c.routesRemoved}`),
      el('td', null, `+${c.channelsAdded} / −${c.channelsRemoved}`), el('td', 'names', names(c)));
    return tr;
  }) : [emptyRow(4, '还没有变化记录')]));
}

// ---- Accounts -----------------------------------------------------------------------------------

const acct = {filter: 'all', sort: 'created', offset: 0, total: 0, rows: []};
let editing = null, detailUser = null, auditOffset = 0, searchTimer = null;

function setAccountFilter(filter) {
  acct.filter = filter; acct.offset = 0;
  for (const b of $('acct-filter').querySelectorAll('button')) b.setAttribute('aria-pressed', String(b.dataset.filter === filter));
}

function methodTags(user) {
  const box = el('span', 'tags');
  const names = new Set(user.providers.map(p => METHODS[p.split(':')[0]] || p));
  if (!names.size) names.add('邮箱验证码');
  for (const n of names) box.append(tag(n));
  return box;
}

function stateTags(user) {
  const box = el('span', 'tags');
  if (user.admin) box.append(tag('管理员', 'status-approved'));
  box.append(user.verified ? tag('已验证', 'ok') : tag('未验证', 'warn'));
  if (user.disabled) box.append(tag('已禁用', 'bad'));
  if (user.sessions) box.append(tag(`${user.sessions} 个登录`));
  return box;
}

async function loadAccounts() {
  const q = encodeURIComponent($('acct-search').value.trim());
  const data = await api(`admin/accounts?q=${q}&filter=${acct.filter}&sort=${acct.sort}&offset=${acct.offset}`);
  acct.total = data.total; acct.rows = data.users;
  $('acct-rows').replaceChildren(...data.users.map(u => {
    const tr = el('tr'); if (u.disabled) tr.className = 'muted';
    const who = el('td', 'who-cell'); who.append(el('strong', null, u.email), el('span', null, u.name || '（未填写名称）'));
    const methods = el('td'); methods.append(methodTags(u));
    const state = el('td'); state.append(stateTags(u));
    const last = el('td', null, ago(u.lastLogin)); last.title = when(u.lastLogin);
    const actions = el('td', 'row-actions');
    const view = el('button', 'button secondary small', '详情'); view.type = 'button'; view.onclick = () => openDetail(u.id);
    const edit = el('button', 'button secondary small', '编辑'); edit.type = 'button'; edit.onclick = () => openEditor(u);
    actions.append(view, edit);
    tr.append(who, methods, state, last, el('td', null, when(u.created)), actions);
    return tr;
  }));
  $('acct-empty').hidden = data.users.length > 0;
  $('acct-range').textContent = data.total ? `第 ${acct.offset + 1}–${acct.offset + data.users.length} 位，共 ${data.total} 位` : '共 0 位';
  $('acct-prev').disabled = acct.offset === 0; $('acct-next').disabled = acct.offset + data.users.length >= data.total;
}

async function loadAudit(reset) {
  if (reset) { auditOffset = 0; $('audit-rows').replaceChildren(); }
  const data = await api(`admin/audit?offset=${auditOffset}`);
  for (const a of data.entries) {
    const tr = el('tr');
    tr.append(el('td', null, when(a.created)), el('td', null, a.actor), el('td', null, ACTIONS[a.action] || a.action), el('td', null, a.target));
    $('audit-rows').append(tr);
  }
  auditOffset += data.entries.length;
  $('audit-empty').hidden = auditOffset > 0; $('audit-more').hidden = !data.hasMore;
}

function openEditor(user) {
  editing = user;
  $('edit-title').textContent = user ? '编辑用户' : '创建用户';
  $('edit-email').value = user?.email || ''; $('edit-name').value = user?.name || '';
  $('edit-verified').checked = user ? !!user.verified : true; $('edit-disabled').checked = !!user?.disabled;
  // Provider accounts keep the address their identity provider vouched for.
  $('edit-email').readOnly = !!(user && user.providers.length);
  $('edit-error').textContent = '';
  if ($('detail').open) $('detail').close();
  $('editor').showModal();
}

async function saveEditor(e) {
  e.preventDefault();
  const body = {email: $('edit-email').value.trim(), name: $('edit-name').value.trim(), verified: $('edit-verified').checked, disabled: $('edit-disabled').checked};
  if (!$('edit-email').reportValidity()) return;
  if (body.disabled && !editing?.disabled && !confirm(`禁用 ${body.email}？该用户的所有登录会立即失效。`)) return;
  $('edit-save').disabled = true; $('edit-error').textContent = '';
  try {
    await api('admin/users' + (editing ? '/' + encodeURIComponent(editing.id) : ''), editing ? 'PATCH' : 'POST', body);
    $('editor').close(); status(editing ? `已保存 ${body.email}` : `已创建 ${body.email}`);
    await loadAccounts(); await loadAudit(true);
  } catch (err) { if (!await authFailed(err)) $('edit-error').textContent = err.message; }
  finally { $('edit-save').disabled = false; }
}

async function openDetail(uid) {
  $('detail-error').textContent = '';
  try {
    const d = await api('admin/accounts/' + encodeURIComponent(uid));
    detailUser = d.user;
    const facts = [['邮箱', d.user.email], ['名称', d.user.name || '（未填写）'],
      ['角色', d.user.admin ? '管理员' : '普通用户'], ['状态', `${d.user.verified ? '已验证' : '未验证'}${d.user.disabled ? ' · 已禁用' : ''}`],
      ['登录方式', [...new Set(d.user.providers.map(p => METHODS[p.split(':')[0]] || p))].join('、') || '邮箱验证码'],
      ['注册时间', when(d.user.created)], ['最近修改', when(d.user.updated)], ['最近登录', `${ago(d.user.lastLogin)}（${when(d.user.lastLogin)}）`]];
    $('detail-facts').replaceChildren(...facts.flatMap(([k, v]) => [el('dt', null, k), el('dd', null, v)]));
    $('detail-title').textContent = d.user.email;
    $('detail-sessions').replaceChildren(...(d.sessions.length ? d.sessions.map(s => {
      const tr = el('tr'); tr.append(el('td', null, METHODS[s.method] || s.method), el('td', null, when(s.created)), el('td', null, when(s.expires))); return tr;
    }) : [emptyRow(3, '没有有效的登录')]));
    $('detail-audit').replaceChildren(...(d.audit.length ? d.audit.map(a => {
      const tr = el('tr'); tr.append(el('td', null, when(a.created)), el('td', null, a.actor), el('td', null, ACTIONS[a.action] || a.action)); return tr;
    }) : [emptyRow(3, '没有操作记录')]));
    const self = me && me.id === d.user.id;
    $('detail-revoke').disabled = self || !d.sessions.length;
    $('detail-revoke').title = self ? '不能撤销自己的登录，请使用右上角的退出' : '';
    if (!$('detail').open) $('detail').showModal();
  } catch (e) { if (!await authFailed(e)) status(e.message, e.code); }
}

function emptyRow(span, text) { const tr = el('tr'); const td = el('td', 'empty-cell', text); td.colSpan = span; tr.append(td); return tr; }

async function revokeDetail() {
  if (!detailUser || !confirm(`撤销 ${detailUser.email} 的全部登录？对方需要重新登录。`)) return;
  try {
    const r = await api(`admin/accounts/${encodeURIComponent(detailUser.id)}/sessions/revoke`, 'POST');
    status(`已撤销 ${detailUser.email} 的 ${r.revoked} 个登录`);
    await openDetail(detailUser.id); await loadAccounts(); await loadAudit(true);
  } catch (e) { if (!await authFailed(e)) $('detail-error').textContent = e.message; }
}

// ---- Wiring -------------------------------------------------------------------------------------

function wire() {
  $('logout').onclick = async () => { await api('account/logout', 'POST').catch(() => {}); location.reload(); };
  $('sso-switch').onclick = async () => { await api('account/logout', 'POST').catch(() => {}); await showSignin('请使用单点登录重新登录，以进入线路审核。'); };
  $('send-code').onclick = async () => {
    if (!$('email').reportValidity()) return;
    const b = $('send-code'); b.disabled = true;
    try { await api('account/email/code', 'POST', {email: $('email').value.trim()}); status('验证码已发送，十分钟内有效。'); setTimeout(() => { b.disabled = false; }, 60000); }
    catch (e) { status(e.message, e.code); b.disabled = false; }
  };
  $('email-form').onsubmit = async e => {
    e.preventDefault();
    if (!/^[0-9]{6}$/.test($('code').value)) { status('请输入邮件中的 6 位验证码。'); return; }
    try { await api('account/email/verify', 'POST', {email: $('email').value.trim(), code: $('code').value}); await enter(); }
    catch (err) { status(err.message, err.code); }
  };
  for (const b of $('acct-filter').querySelectorAll('button')) b.onclick = () => { setAccountFilter(b.dataset.filter); loadAccounts().catch(failed); };
  $('acct-search').oninput = () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => { acct.offset = 0; loadAccounts().catch(failed); }, 300); };
  $('acct-sort').onchange = () => { acct.sort = $('acct-sort').value; acct.offset = 0; loadAccounts().catch(failed); };
  $('acct-prev').onclick = () => { acct.offset = Math.max(0, acct.offset - 50); loadAccounts().catch(failed); };
  $('acct-next').onclick = () => { acct.offset += 50; loadAccounts().catch(failed); };
  $('acct-new').onclick = () => openEditor(null);
  $('audit-more').onclick = () => loadAudit(false).catch(failed);
  $('edit-form').onsubmit = saveEditor;
  $('edit-cancel').onclick = () => $('editor').close();
  $('detail-close').onclick = () => $('detail').close();
  $('detail-edit').onclick = () => { if (detailUser) openEditor(detailUser); };
  $('detail-revoke').onclick = revokeDetail;
  window.onhashchange = () => route();
}
async function failed(e) { if (!await authFailed(e)) status(e.message, e.code); }

wire();
enter();
