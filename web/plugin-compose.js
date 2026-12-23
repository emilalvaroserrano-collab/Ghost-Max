(()=>{"use strict";
const input=document.getElementById("input"),composer=input?.closest(".composer"),wrap=composer?.closest(".composer-wrap");if(!input||!composer||!wrap)return;
const builtins=[{id:"browser-use",name:"Browser Use",description:"Use the actual browser, including signed-in websites",builtin:true},{id:"computer-use",name:"Computer Use",description:"Control Mac apps and desktop visibly",builtin:true}];
let entries=[...builtins],selected=null,match=null,visible=[],index=0,loadedAt=0,loading=null;
const el=(tag,cls,txt)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(txt!=null)n.textContent=txt;return n};
const chip=el("div","max-plugin-chip-row");chip.hidden=true;chip.setAttribute("aria-live","polite");wrap.insertBefore(chip,composer);
const menu=el("div","max-plugin-mention");menu.hidden=true;menu.setAttribute("role","listbox");menu.setAttribute("aria-label","Available tools and connected plugins");composer.append(menu);
async function refresh(force=false){
 if(loading)return loading;if(!force&&Date.now()-loadedAt<15000)return entries;
 loading=(async()=>{try{const [a,b]=await Promise.all([fetch("/connector-directory.json?v=2",{cache:"no-store"}),fetch("/api/connector-catalog",{cache:"no-store"})]);if(!a.ok||!b.ok)throw Error("Connection unavailable");const names=await a.json(),status=await b.json(),connected=new Set((status.catalog||[]).filter(x=>x.status==="connected").map(x=>x.id));entries=[...builtins,...names.filter(x=>connected.has(x.id))];loadedAt=Date.now();if(selected&&!entries.some(x=>x.id===selected.id))clear()}catch(_){entries=[...builtins]}finally{loading=null}return entries})();return loading;
}
function renderChip(){chip.replaceChildren();chip.hidden=!selected;if(!selected)return;const badge=el("span","max-plugin-chip");badge.append(el("span","max-plugin-chip-name","@"+selected.name));const remove=el("button","","×");remove.type="button";remove.setAttribute("aria-label","Remove "+selected.name);remove.onclick=clear;badge.append(remove);chip.append(badge)}
function clear(){selected=null;renderChip()}
function close(){menu.hidden=true;match=null;visible=[];input.removeAttribute("aria-activedescendant")}
function pick(entry,replace=false){if(replace&&match){const start=match.start,end=input.selectionStart;input.setRangeText("",start,end,"end");input.dispatchEvent(new Event("input",{bubbles:true}))}selected=entry;renderChip();close();input.focus()}
async function choose(id){await refresh(true);const e=entries.find(x=>x.id===id);if(!e)return false;pick(e);return true}
function display(){if(!match)return;const q=match.query.toLowerCase();visible=entries.filter(x=>x.name.toLowerCase().includes(q)||x.id.includes(q)).slice(0,10);menu.replaceChildren();index=Math.min(index,Math.max(0,visible.length-1));if(!visible.length){menu.append(el("div","max-plugin-mention-empty","No connected plugin matches."));return}for(const [i,x] of visible.entries()){const b=el("button","max-plugin-mention-option");b.type="button";b.id="max-plugin-option-"+i;b.setAttribute("role","option");b.setAttribute("aria-selected",String(i===index));b.append(el("strong","",x.name),el("small","",x.builtin?"Built-in": "Connected plugin"));b.addEventListener("mousedown",e=>e.preventDefault());b.onclick=()=>pick(x,true);menu.append(b)}input.setAttribute("aria-activedescendant","max-plugin-option-"+index)}
function inspect(){const pos=input.selectionStart,txt=input.value.slice(0,pos);const m=/(?:^|\s)@([a-zA-Z0-9 _-]{0,48})$/.exec(txt);if(!m){close();return}match={start:pos-m[1].length-1,query:m[1]};index=0;menu.hidden=false;display();refresh().then(()=>{if(match)display()})}
input.addEventListener("input",inspect);input.addEventListener("keydown",e=>{if(menu.hidden)return;if(e.key==="Escape"){e.preventDefault();e.stopImmediatePropagation();close()}else if(e.key==="ArrowDown"||e.key==="ArrowUp"){e.preventDefault();e.stopImmediatePropagation();index=(index+(e.key==="ArrowDown"?1:-1)+Math.max(visible.length,1))%Math.max(visible.length,1);display()}else if((e.key==="Enter"||e.key==="Tab")&&!e.shiftKey&&visible[index]){e.preventDefault();e.stopImmediatePropagation();pick(visible[index],true)}},true);
document.addEventListener("pointerdown",e=>{if(!menu.contains(e.target)&&e.target!==input)close()});
window.MaxPluginCompose={choose,clear,selected:()=>selected&&{id:selected.id,name:selected.name},validate:async()=>{const before=selected?.id;if(!before)return null;await refresh(true);return selected?.id===before?{id:selected.id,name:selected.name}:null}};
refresh();
})();
