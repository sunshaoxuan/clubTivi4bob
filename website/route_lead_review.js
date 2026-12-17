'use strict';
const $ = id => document.getElementById(id);
const STATUS = {pending:'待核准', approved:'已核准', rejected:'已拒绝'};
const REASON = {token:'带令牌', bare_ip:'裸 IP', unlisted_origin:'未列名单来源'};
let leads = [];
function status(m){ $('status').textContent = m; }
async function api(path, method='GET', body){
  const r = await fetch('/api/v1/'+path, {method, credentials:'same-origin', cache:'no-store', headers: body?{'Content-Type':'application/json'}:{}, body: body?JSON.stringify(body):undefined});
  const data = await r.json().catch(()=>({}));
  if(r.status===401){ const e=Error('login'); e.login=true; throw e; }
  if(!r.ok) throw Error(r.status===403?'该账号没有管理员权限':(data.detail||'请求失败'));
  return data;
}
function el(tag, cls, text){ const e=document.createElement(tag); if(cls)e.className=cls; if(text!==undefined)e.textContent=text; return e; }
function tag(text, cls){ return el('span','tag '+(cls||''),text); }
async function decide(ids, next){
  if(!ids.length) return;
  if(next==='approved' && ids.length>1 && !confirm(`核准 ${ids.length} 条线路进入公开目录？`)) return;
  try{ const r=await api('admin/route-leads/decision','POST',{ids,status:next}); status(`已更新 ${r.changed} 条`); await load(); }catch(e){ status(e.message); }
}
function row(l){
  const d=el('div','lead');
  if(l.frame){ const img=el('img'); img.loading='lazy'; img.alt=l.channel+' 画面'; img.src=`/api/v1/admin/route-leads/${l.id}/frame`; d.append(img); }
  else d.append(el('div','noframe', l.playable?'未截到画面':'无法播放'));
  const info=el('div');
  const title=el('div'); title.append(el('strong',null,l.channel+' ')); 
  title.append(tag(STATUS[l.status], l.status==='approved'?'approved':''), tag(REASON[l.reason]||l.reason,'warn'),
    tag(l.playable===1?'复测能播':l.playable===0?'复测不能播':'未复测', l.playable===1?'ok':'bad'));
  if(l.content) title.append(tag(l.content, /不符|广告|黑屏|静态|错误|占位/.test(l.content)?'bad':''));
  if(l.published) title.append(tag('已在目录','ok'));
  if(l.outcome.startsWith('skip:')) title.append(tag('未能加入：'+l.outcome.slice(5),'bad'));
  info.append(title, el('div','url',l.url), el('div','url','来源：'+l.source));
  if(l.decidedBy) info.append(el('div','url',`${STATUS[l.status]}：${l.decidedBy} ${new Date(l.decidedAt*1000).toLocaleString()}`));
  d.append(info);
  const a=el('div','actions');
  for(const [s,label] of [['approved','核准'],['rejected','拒绝'],['pending','改回待核准']]){
    if(l.status===s) continue; const b=el('button',null,label); b.onclick=()=>decide([l.id],s); a.append(b);
  }
  d.append(a); return d;
}
function render(){
  const fs=$('filter-status').value, fp=$('filter-playable').checked;
  const shown=leads.filter(l=>(!fs||l.status===fs)&&(!fp||l.playable===1));
  const groups=new Map(); for(const l of shown){ if(!groups.has(l.group))groups.set(l.group,[]); groups.get(l.group).push(l); }
  $('summary').textContent=`共 ${leads.length} 条：待核准 ${leads.filter(l=>l.status==='pending').length}，已核准 ${leads.filter(l=>l.status==='approved').length}，已拒绝 ${leads.filter(l=>l.status==='rejected').length}；复测能播 ${leads.filter(l=>l.playable===1).length}。当前显示 ${shown.length} 条。`;
  const open=new Set([...document.querySelectorAll('details[open]')].map(d=>d.dataset.group));
  $('groups').replaceChildren();
  for(const [g,list] of [...groups].sort((a,b)=>b[1].length-a[1].length)){
    const det=el('details'); det.dataset.group=g; det.open=open.has(g);
    const s=el('summary'); s.append(el('strong',null,g), el('span','meta',`${list.length} 条 · 能播 ${list.filter(l=>l.playable===1).length} · 已核准 ${list.filter(l=>l.status==='approved').length}`));
    const acts=el('span','actions');
    const ok=el('button',null,'整组核准（能播的）'); ok.onclick=e=>{e.preventDefault(); decide(list.filter(l=>l.playable===1&&l.status!=='approved').map(l=>l.id),'approved');};
    const no=el('button',null,'整组拒绝'); no.onclick=e=>{e.preventDefault(); decide(list.filter(l=>l.status!=='rejected').map(l=>l.id),'rejected');};
    acts.append(ok,no); s.append(acts); det.append(s);
    for(const l of list) det.append(row(l));
    $('groups').append(det);
  }
}
async function load(){ leads=(await api('admin/route-leads')).leads; render(); }
$('filter-status').onchange=render; $('filter-playable').onchange=render;
(async()=>{ try{ await load(); $('review').hidden=false; }catch(e){ if(e.login) $('login').hidden=false; else status(e.message); } })();
