'use strict';
// Route review: one section of the /admin console. admin_console.js loads after this file and
// provides $, el, tag, api, status and authFailed; this file only defines the panel, so nothing here
// runs until the console signs in and calls RouteReview.show().
const LEAD_STATUS = {pending: '待核准', approved: '已核准', rejected: '已拒绝'};
const REASON = {token: '带令牌', bare_ip: '裸 IP', unlisted_origin: '来源未列名单'};
const MISMATCH = /不符|错误|占位|广告|测试图|未授权|试用/;
// Where an approved address stands: review database -> route inventory -> catalogue clients download.
const STAGE = {awaiting_apply: ['待入库（每 2 分钟处理）', 'warn'], skipped: ['未能入库', 'bad'], missing: ['库中已不存在', 'bad'],
  blocked: ['已入库，已被停用', 'bad'], in_inventory: ['已入库，等待目录发布', 'warn'], live: ['已上线', 'ok']};
let leads = [], catalogue = {}, leadFilter = '', loadedAt = null, refreshing = false, reviewWired = false, reviewVisible = false;

// The figures a group heading, the top stats and each card all read from the same lead fields.
const approvedCount = list => list.filter(l => l.status === 'approved').length;
const inventoryCount = list => list.filter(l => l.inInventory).length;
const liveCount = list => list.filter(l => l.live).length;
const inFlight = () => leads.some(l => l.stage === 'awaiting_apply' || l.stage === 'in_inventory');

async function loadLeads() { const r = await api('admin/route-leads'); leads = r.leads; catalogue = r.catalogue || {}; loadedAt = new Date(); }

async function refreshLeads(manual) {
  if (refreshing || !reviewVisible) return;
  refreshing = true; if (manual) $('refresh').disabled = true;
  try { await loadLeads(); renderLeads(); if (manual) status('已刷新'); }
  catch (e) { if (!await reviewError(e) && manual) status(e.message, e.code); }
  finally { refreshing = false; $('refresh').disabled = false; }
}

// An email-code session may manage accounts but not review routes: say so instead of signing out.
async function reviewError(e) {
  if (e.code === 'sso_required') { $('sso-required').hidden = false; $('review').hidden = true; return true; }
  return authFailed(e);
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
    await loadLeads(); renderLeads(); moveFocus(focusAfter);
  } catch (e) { if (!await reviewError(e)) status(e.message, e.code); }
}

// After a decision the cards re-render: move focus to the next card still waiting, never to a bulk button.
function moveFocus(after) {
  const cards = [...document.querySelectorAll('#groups article.card')];
  const start = Math.max(0, cards.findIndex(c => c.dataset.id === String(after)));
  const next = cards.slice(start).concat(cards.slice(0, start)).find(c => c.classList.contains('pending') && c.dataset.id !== String(after));
  // The card itself, not one of its buttons: pressing Enter again must not decide another address.
  if (next) { next.tabIndex = -1; next.focus({preventScroll: true}); } else $('search').focus({preventScroll: true});
}

function matches(l) { return l.playable === 1 && l.content.includes('相符') && !MISMATCH.test(l.content); }

const sampling = l => l.sample.state === 'queued' || l.sample.state === 'running';
const sampleUrl = (l, part) => `/api/v1/admin/route-leads/${l.id}/sample/${part}?t=${l.sample.at}`;
const sampleText = l => (l.sample.state === 'failed' ? '最近一次采样未抓到画面' + (l.sample.at ? '，现为 ' : '') : l.sample.at ? '采样于 ' : '尚未采样') +
  (l.sample.at ? new Date(l.sample.at * 1000).toLocaleString() : '') + (l.sample.state === 'failed' && l.sample.at ? ' 的画面' : '');
const watching = new Set();

// Only this card is redrawn, so the list neither jumps nor reloads its pictures.
function redrawCard(l) {
  const old = document.querySelector(`#groups article.card[data-id="${l.id}"]`);
  if (old) { const focused = old.contains(document.activeElement), fresh = card(l); old.replaceWith(fresh); if (focused) (fresh.querySelector('.resample:enabled') || fresh).focus({preventScroll: true}); }
  if ($('sample').open && $('sample').dataset.id === String(l.id)) showSample(l.id);
}

async function resample(id) {
  try {
    const l = leads.find(x => x.id === id);
    Object.assign(l, await api(`admin/route-leads/${id}/sample`, 'POST', {})); redrawCard(l); watchSample(id);
  } catch (e) { if (!await reviewError(e)) status(e.code === 'sample_queue_full' ? '排队采样的线路太多，请稍后再试。' : e.message, e.code); }
}

async function watchSample(id) {
  if (watching.has(id)) return;
  watching.add(id);
  try {
    for (;;) {
      await new Promise(r => setTimeout(r, 3000));
      if (!reviewVisible) return;
      const fresh = await api(`admin/route-leads/${id}/sample`), l = leads.find(x => x.id === id);
      if (!l) return;
      Object.assign(l, fresh);
      if (sampling(l)) continue;
      redrawCard(l);
      status(l.sample.state === 'ok' ? `「${l.channel}」已重新采样。` : `「${l.channel}」没有抓到画面${l.playable === 1 ? '，但线路有数据，可以再试一次。' : '，线路目前不能播放。'}`);
      return;
    }
  } catch (e) { if (!await reviewError(e)) status(e.message, e.code); }
  finally { watching.delete(id); }
}

function showSample(id) {
  const l = leads.find(x => x.id === id); if (!l) return;
  const s = l.sample, box = $('sample-media');
  $('sample').dataset.id = id; $('sample-title').textContent = l.channel; $('sample-time').textContent = sampling(l) ? '采样中，约需半分钟…' : sampleText(l);
  const items = [];
  if (s.clip) { const v = el('video'); v.controls = true; v.playsInline = true; v.preload = 'metadata'; v.src = sampleUrl(l, 'clip'); items.push(v); }
  const pictures = s.frames ? Array.from({length: s.frames}, (_, i) => sampleUrl(l, i + 1)) : l.frame ? [`/api/v1/admin/route-leads/${l.id}/frame`] : [];
  const grid = el('div', 'sample-frames');
  pictures.forEach((src, i) => { const a = el('a'), img = el('img'); a.href = src; a.target = '_blank'; a.rel = 'noopener'; img.src = src; img.alt = `${l.channel} 截图 ${i + 1}`; a.append(img); grid.append(a); });
  items.push(grid); box.replaceChildren(...items);
  $('sample-again').disabled = sampling(l); $('sample-again').onclick = () => resample(id);
  if (!$('sample').open) $('sample').showModal();
}

function card(l) {
  const c = el('article', 'card ' + l.status); c.dataset.id = l.id;
  const f = el('div', 'frame');
  const s = l.sample;
  if (s.frames || s.clip || l.frame) {
    const open = el('button', 'open-sample'); open.type = 'button'; open.title = '放大查看'; open.onclick = () => showSample(l.id);
    if (s.frames || l.frame) {
      const img = el('img'); img.loading = 'lazy'; img.alt = l.channel + ' 截图，点击放大';
      img.src = s.frames ? sampleUrl(l, Math.ceil(s.frames / 2)) : `/api/v1/admin/route-leads/${l.id}/frame`; open.append(img);
    } else open.append('点击预览');
    const has = [s.clip && '▶ 预览', s.frames && `${s.frames} 图`].filter(Boolean).join(' · ');
    if (has) open.append(el('span', 'has-sample', has));
    f.append(open);
  } else f.append(el('span', null, l.playable === 1 ? '未截到画面' : '无法播放'));
  f.append(tag(LEAD_STATUS[l.status], 'state' + (l.status === 'approved' ? ' lilac' : '')));
  c.append(f);
  const b = el('div', 'body');
  b.append(el('h3', null, l.channel));
  const t = el('div', 'tags');
  t.append(tag(LEAD_STATUS[l.status], 'status-' + l.status));
  t.append(tag(l.playable === 1 ? '复测能播' : l.playable === 0 ? '复测不能播' : '未复测', l.playable === 1 ? 'ok' : 'bad'));
  if (l.content) t.append(tag(l.content, MISMATCH.test(l.content) ? 'bad' : l.content.includes('相符') ? 'ok' : 'warn'));
  t.append(tag(REASON[l.reason] || l.reason, 'warn'));
  if (!l.channelId) t.append(tag('新频道', 'lilac'));
  if (l.stage) {
    const [label, kind] = STAGE[l.stage] || [l.stage, 'warn'];
    const s = tag(l.stage === 'skipped' ? `${label}：${l.outcome.slice(5)}` : label, kind);
    if (l.routeId) s.title = `线上目录 ${catalogue.version || ''} · ${l.catalogChannelId} · ${l.routeId}`;
    t.append(s);
  }
  b.append(t);
  const u = el('div', 'url', l.url); u.title = l.url; b.append(u);
  const line = el('div', 'sample-line'), again = el('button', 'resample', sampling(l) ? '采样中…' : '重新采样'); again.type = 'button';
  again.disabled = sampling(l); again.onclick = () => resample(l.id); line.append(el('span', null, sampleText(l)), again); b.append(line);
  if (l.decidedBy) b.append(el('div', 'decided', `${LEAD_STATUS[l.status]} · ${l.decidedBy} · ${new Date(l.decidedAt * 1000).toLocaleString()}`));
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

function leadStat(value, label, accent) { const s = el('div', 'stat' + (accent ? ' accent' : '')); s.append(el('b', null, value), el('span', null, label)); return s; }

// "已核准 N · 已入库 N · 已上线 N" for a whole group, whatever filter is showing.
function groupCounts(all) {
  const box = el('span', 'group-counts');
  box.append(tag(`已核准 ${approvedCount(all)}`, 'status-approved'), el('span', 'sep', '·'),
    tag(`已入库 ${inventoryCount(all)}`, inventoryCount(all) ? 'warn' : ''), el('span', 'sep', '·'),
    tag(`已上线 ${liveCount(all)}`, liveCount(all) ? 'ok' : ''));
  box.title = '已入库包括已上线和入库后被停用的线路，与卡片上的状态一致';
  return box;
}

function renderLeads() {
  for (const l of leads) if (sampling(l)) watchSample(l.id);
  const count = f => leads.filter(f).length;
  $('stats').replaceChildren(leadStat(leads.length, '线路总数'), leadStat(count(l => l.status === 'pending'), '待核准', true),
    leadStat(approvedCount(leads), '已核准'), leadStat(count(l => l.status === 'rejected'), '已拒绝'),
    leadStat(inventoryCount(leads), '已入库'), leadStat(liveCount(leads), '已上线'),
    leadStat(count(l => l.playable === 1), '复测能播'), leadStat(count(matches), '画面相符'));
  const pendingTotal = count(l => l.status === 'pending');
  $('tab-pending').textContent = pendingTotal; $('tab-pending').hidden = !pendingTotal;
  $('refreshed').textContent = loadedAt ? `更新于 ${loadedAt.toLocaleTimeString()}${inFlight() ? ' · 有线路在上线途中，每分钟自动刷新' : ''}` : '';
  const q = $('search').value.trim().toLowerCase();
  const shown = leads.filter(l => (!leadFilter || l.status === leadFilter) && (!$('playable').checked || l.playable === 1) &&
    (!$('matching').checked || matches(l)) && (!q || [l.channel, l.url, l.source, l.group].join(' ').toLowerCase().includes(q)));
  const groups = new Map();
  for (const l of shown) { if (!groups.has(l.group)) groups.set(l.group, []); groups.get(l.group).push(l); }
  const open = new Set([...document.querySelectorAll('#groups details.group[open]')].map(d => d.dataset.group));
  $('groups').replaceChildren();
  for (const [g, list] of [...groups].sort((a, b) => b[1].length - a[1].length)) {
    const d = el('details', 'group'); d.dataset.group = g; d.open = open.has(g) || groups.size === 1;
    const s = el('summary');
    const all = leads.filter(l => l.group === g), done = all.filter(l => l.status !== 'pending').length;
    const title = el('span', 'group-title'); title.append(el('h2', null, g), groupCounts(all));
    s.append(title, el('span', 'meta', `${list.length} 条 · 能播 ${list.filter(l => l.playable === 1).length} · 画面相符 ${list.filter(matches).length} · 已拒绝 ${list.filter(l => l.status === 'rejected').length}`));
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
    bulk.append(bulkButton('primary', '核准画面相符的', pending.filter(matches).map(l => l.id), 'approved'),
      bulkButton('secondary', '核准待核准且能播的', pending.filter(l => l.playable === 1).map(l => l.id), 'approved'),
      bulkButton('secondary', '拒绝全部待核准', pending.map(l => l.id), 'rejected'));
    s.append(bulk); d.append(s);
    const cards = el('div', 'cards'); for (const l of list) cards.append(card(l)); d.append(cards);
    $('groups').append(d);
  }
  $('empty').hidden = shown.length > 0;
}

function wireReview() {
  if (reviewWired) return;
  reviewWired = true;
  for (const b of $('status-filter').querySelectorAll('button')) b.onclick = () => {
    leadFilter = b.dataset.status;
    for (const x of $('status-filter').querySelectorAll('button')) x.setAttribute('aria-pressed', String(x === b));
    renderLeads();
  };
  $('search').oninput = renderLeads; $('playable').onchange = renderLeads; $('matching').onchange = renderLeads;
  $('sample-close').onclick = () => $('sample').close();
  $('sample').onclose = () => $('sample-media').replaceChildren();  // stops the clip
  $('refresh').onclick = () => refreshLeads(true);
  setInterval(() => { if (document.visibilityState === 'visible' && inFlight()) refreshLeads(false); }, 60000);
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') refreshLeads(false); });
}

window.RouteReview = {
  async show() {
    wireReview(); reviewVisible = true;
    $('sso-required').hidden = true; $('review').hidden = false;
    try { await loadLeads(); renderLeads(); } catch (e) { if (!await reviewError(e)) status(e.message, e.code); }
  },
  hide() { reviewVisible = false; },
  // The overview links straight to one status; the chip row follows.
  setFilter(status) {
    leadFilter = status || '';
    for (const x of $('status-filter').querySelectorAll('button')) x.setAttribute('aria-pressed', String(x.dataset.status === leadFilter));
  },
};
