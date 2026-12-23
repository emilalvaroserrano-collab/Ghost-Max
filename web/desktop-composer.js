(()=>{"use strict";
const byId=id=>document.getElementById(id),bar=byId("liveBar"),input=byId("input"),composer=input?.closest(".composer");
if(!bar||!composer)return;
const mq=matchMedia("(min-width:761px) and (hover:hover)");
const barAnchor=document.createComment("max-livebar-original");bar.before(barAnchor);
const tools=[bar.querySelector("[data-gx-share]"),bar.querySelector("[data-gx-ocr]"),byId("liveKey")].filter(Boolean);
const originals=tools.map(node=>{const anchor=document.createComment("max-tool-original");node.before(anchor);return{node,anchor,label:null}});
const group=document.createElement("div");group.className="max-prompt-tools";group.hidden=true;
const plus=document.createElement("button");plus.id="maxPromptPlus";plus.type="button";plus.setAttribute("aria-label","Prompt tools");plus.setAttribute("aria-expanded","false");plus.setAttribute("aria-controls","maxPromptMenu");plus.title="Prompt tools";plus.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>';
const menu=document.createElement("div");menu.id="maxPromptMenu";menu.className="max-prompt-menu";menu.hidden=true;menu.setAttribute("aria-label","Prompt tools");
const label=document.createElement("div");label.className="max-prompt-menu-heading";label.textContent="Tools";menu.append(label);
function action(text,handler,icon){const btn=document.createElement("button");btn.type="button";btn.className="max-menu-action";btn.innerHTML=icon;const name=document.createElement("span");name.textContent=text;btn.append(name);btn.addEventListener("click",()=>{close();handler()?.click()});menu.append(btn);}
action("Screen peek",()=>byId("peekTop"),'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8m-4-4v4"/></svg>');
action("Model integrations",()=>byId("modelIntegrationsButton"),'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="3" y="3" width="7" height="7" rx="2"/><rect x="14" y="3" width="7" height="7" rx="2"/><rect x="3" y="14" width="7" height="7" rx="2"/><rect x="14" y="14" width="7" height="7" rx="2"/></svg>');
group.append(plus,menu);composer.append(group);
function close(focus=false){menu.hidden=true;plus.setAttribute("aria-expanded","false");if(focus)plus.focus()}
plus.addEventListener("click",()=>{const open=menu.hidden;menu.hidden=!open;plus.setAttribute("aria-expanded",String(open));if(open)menu.querySelector("button:not([hidden]):not(.hidden)")?.focus()});
document.addEventListener("pointerdown",e=>{if(!group.contains(e.target))close()});
document.addEventListener("keydown",e=>{if(e.key==="Escape"&&!menu.hidden){e.preventDefault();e.stopImmediatePropagation();close(true)}},true);
let desktop=false;
function sync(){const next=mq.matches;if(desktop===next)return;desktop=next;
 if(next){composer.classList.add("max-composer-unified");group.hidden=false;composer.append(bar);
  for(const item of originals){const node=item.node;node.classList.add("max-live-tool");if(node.matches("[data-gx-share],[data-gx-ocr]")){item.label=document.createElement("span");item.label.textContent=node.hasAttribute("data-gx-share")?"Share screen":"Read screen text";node.append(item.label)}menu.append(node)}
 }else{close();for(const item of originals){item.label?.remove();item.label=null;item.node.classList.remove("max-live-tool");item.anchor.after(item.node)}barAnchor.after(bar);group.hidden=true;composer.classList.remove("max-composer-unified")}
}
// The Live control stays in its own slot in text mode. Explicitly switching
// to Live first preserves Max's existing busy/recording checks.
const liveToggle=byId("liveToggle");let startingLive=false;
liveToggle?.addEventListener("click",async e=>{
 if(window.MaxApp?.getModel?.().mode!=="text"||startingLive)return;
 e.preventDefault();e.stopImmediatePropagation();startingLive=true;
 try{if(await window.MaxApp.setMode("live"))liveToggle.click();}finally{startingLive=false;}
},true);
sync();mq.addEventListener("change",sync);
})();
