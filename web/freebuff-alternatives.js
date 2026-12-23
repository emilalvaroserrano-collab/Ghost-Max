(()=>{"use strict";
const $=id=>document.getElementById(id),box=$("freebuffModelChoices"),dialog=$("modelIntegrationsDialog");if(!box||!dialog)return;
const picks=[["opencode","deepseek-v4.1-flash-free","DeepSeek V4.1 Flash · OpenCode Free"],["opencode","mimo-v2.6-flash-free","MiMo V2.6 Flash · OpenCode Free"],["openai","gpt-5.6-luna","GPT-5.6 Luna · ChatGPT plan"]];let working=false;
async function render(){if(working)return;working=true;try{const r=await fetch("/api/operator/models",{cache:"no-store"});const d=await r.json();if(!r.ok||!d.ok)throw Error("Catalog unavailable");
box.replaceChildren();for(const [providerID,id,label] of picks){const model=(d.data||[]).find(m=>m.providerID===providerID&&m.modelID===id&&m.tools);if(!model)continue;
const btn=document.createElement("button");btn.type="button";btn.textContent=label;btn.dataset.provider=providerID;btn.dataset.model=id;btn.title="Select this actual OpenCode operator model";
if(d.selected?.providerID===providerID&&d.selected?.id===id){btn.classList.add("freebuff-selected");btn.textContent+=" · Selected";}
btn.addEventListener("click",async()=>{if(!window.MaxOperatorModel){$("integrationMessage").textContent="Operator selector unavailable.";return;}btn.disabled=true;
try{await window.MaxOperatorModel.set({providerID,id});$("integrationMessage").textContent=label+" selected for the next operator task. Gemini Live is unchanged.";await render();}
catch(e){$("integrationMessage").textContent=e.message;}finally{btn.disabled=false;}});box.append(btn)}
if(!box.children.length)box.textContent="No matching tool-capable models currently available.";
}catch(_){box.textContent="Could not load the OpenCode catalog."}finally{working=false}}
const observer=new MutationObserver(()=>{if(dialog.open)render()});observer.observe(dialog,{attributes:true,attributeFilter:["open"]});$("refreshIntegrations")?.addEventListener("click",()=>setTimeout(render,600));document.addEventListener("ghost:operator-model",()=>{if(dialog.open)render()});
})();