(() => {
  'use strict';
  const $ = id => document.getElementById(id), list=$('mobileHistoryList'), dialog=$('mobileHistoryDialog'), app=$('app');
  if(!list||!dialog||!app)return;
  const compact=s=>String(s||'').trim().replace(/\s+/g,' ').slice(0,84);
  const format=t=>{const n=Number(t);const d=new Date(Number.isFinite(n)&&n>0?(n<1e12?n*1000:n):t||0);return d.getTime()>0?d.toLocaleString([], {dateStyle:'medium',timeStyle:'short'}):'';};
  const stamp=t=>{const n=Number(t);return Number.isFinite(n)&&n>0?(n<1e12?n*1000:n):(Date.parse(t)||0);};
  function note(parent,text){const e=document.createElement('div');e.className='history-empty';e.textContent=text;parent.append(e);}
  async function get(url){const r=await fetch(url,{cache:'no-store'});if(!r.ok)throw Error('Unavailable');const j=await r.json();if(j.ok===false)throw Error(j.error||'Unavailable');return j;}
  let seq=0;
  async function showHistory(row){const n=++seq; $('mobileHistoryTitle').textContent=row.title;const box=$('mobileHistoryTurns');box.replaceChildren();note(box,'Loading conversation…');if(!dialog.open)dialog.showModal();
    try{let turns=row.turns||((await get('/api/session/'+encodeURIComponent(row.id)+'/messages')).items||[]);if(n!==seq||!dialog.open)return;box.replaceChildren();if(row.ts)note(box,'Conversation · '+format(row.ts));turns=turns.filter(t=>['user','assistant'].includes(t.role||t.kind)&&typeof t.text==='string'&&t.text.trim());if(!turns.length){note(box,'No saved messages in this conversation.');return;}for(const t of turns){const e=document.createElement('div');e.className='history-turn';const b=document.createElement('b');b.textContent=(t.role||t.kind)==='user'?'You':'Max';const text=document.createElement('div');text.textContent=t.text;const time=t.ts||t.time?.created||t.timestamp; e.append(b);if(stamp(time)){const tm=document.createElement('time');tm.className='history-message-time';tm.dateTime=new Date(stamp(time)).toISOString();tm.textContent=format(time);e.append(tm);}e.append(text);box.append(e)} }catch(_){if(n===seq&&dialog.open){box.replaceChildren();note(box,'Could not load this conversation.')}}}
  $('historyClose').addEventListener('click',()=>dialog.close());dialog.addEventListener('close',()=>++seq);
  let rowsCache=[], partial=false, unavailable=false;
  function renderRows(){const q=String($('mobileHistorySearch')?.value||'').trim().toLowerCase();const rows=rowsCache.filter(row=>!q||[row.title,row.kind,...(row.turns||[]).map(t=>t.text)].some(t=>String(t||'').toLowerCase().includes(q)));list.replaceChildren();if(!rows.length)note(list,unavailable?'Could not load chat history.':q?'No matching chats.':'No saved conversations yet.');for(const row of rows){const b=document.createElement('button');b.type='button';b.className='history-entry';const title=document.createElement('strong');title.textContent=row.title;const sub=document.createElement('small');sub.textContent=row.kind;const tm=document.createElement('time');if(stamp(row.ts)){tm.dateTime=new Date(stamp(row.ts)).toISOString();tm.textContent=format(row.ts);}else tm.textContent='Date unavailable';b.append(title,sub,tm);b.addEventListener('click',()=>showHistory(row));list.append(b)}if(rows.length&&partial)note(list,'Some history could not be loaded.');}
  $('mobileHistorySearch')?.addEventListener('input',renderRows);
  let loading=false;
  async function refresh(){if(loading)return;loading=true;list.replaceChildren();note(list,'Loading chats…');try{const [live,code]=await Promise.allSettled([get('/api/memory'),get('/api/sessions?limit=40')]);const rows=[];if(live.status==='fulfilled'){const groups=new Map();for(const t of live.value.recent||[]){if(t.channel!=='gemini-live'||!t.session||!['user','assistant'].includes(t.role))continue; if(!groups.has(t.session))groups.set(t.session,[]);groups.get(t.session).push(t)}for(const [id,turns] of groups){turns.sort((a,b)=>a.ts-b.ts);rows.push({id,title:compact(turns.find(t=>t.role==='user')?.text)||'Voice conversation',kind:'Voice',turns,ts:turns.at(-1).ts});}}
  if(code.status==='fulfilled'){for(const s of code.value.data||[]){if(!s.id)continue;rows.push({id:s.id,title:compact(s.title)||'Untitled chat',kind:'Coding',ts:s.time?.updated||s.time?.created||0})}}
  rowsCache=rows.sort((a,b)=>stamp(b.ts)-stamp(a.ts));partial=live.status==='rejected'||code.status==='rejected';unavailable=live.status==='rejected'&&code.status==='rejected';renderRows();}finally{loading=false}}
  const desktop=matchMedia('(min-width:761px) and (hover:hover)');
  if(desktop.matches)refresh();
  desktop.addEventListener('change',e=>{if(e.matches)refresh()});
  document.addEventListener('visibilitychange',()=>{if(!document.hidden&&desktop.matches)refresh()});
  new MutationObserver(()=>{if(app.classList.contains('menu-open'))refresh()}).observe(app,{attributes:true,attributeFilter:['class']});
})();
