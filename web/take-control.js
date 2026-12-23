(()=>{"use strict";
const footer=document.querySelector(".composer-wrap");if(!footer)return;
const slot=document.createElement("div");slot.className="max-control-slot";footer.prepend(slot);
const btn=document.createElement("button");btn.type="button";btn.id="maxTakeControl";btn.className="max-control-button";btn.hidden=true;slot.append(btn);
let held=false,automatic=false,waiting=false,ready=false,operator=false,stopped=false,pending=false;
function render(){
 btn.hidden=!ready||stopped||(!operator&&!held)||(held&&automatic&&!waiting);
 btn.textContent=held?"Give Back Control":"Take Control";
 btn.setAttribute("aria-pressed",String(held));
 btn.classList.toggle("max-control-running",ready&&operator&&!held&&!stopped);
 btn.classList.toggle("max-control-held",held);slot.classList.toggle("max-control-visible",!btn.hidden);
 btn.title=held?"Return mouse and keyboard to Max. Background work was not cancelled.":"Pause Max desktop input; independent background work continues.";
}
async function api(action){
 if(pending&&!action)return;const r=await fetch("/api/take-control",action?{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({action})}:{cache:"no-store"});
 const d=await r.json();if(!r.ok||!d.ok)throw Error(d.error||"Take control unavailable");
 ready=true;held=!!d.held;automatic=!!d.automatic;waiting=!!d.waiting;operator=!!d.operator_active;stopped=!!d.stopped;
 window.dispatchEvent(new CustomEvent("max:control-held",{detail:{held,waiting,automatic}}));render();return d;
}
async function transfer(action){if(!ready||pending)return false;pending=true;btn.disabled=true;try{await api(action);return true}finally{pending=false;btn.disabled=false}}
window.MaxDesktopControl={held:()=>held,give:()=>transfer("give")};
btn.onclick=async()=>{try{await transfer(held?"give":"take")}catch(e){alert(e.message)}};
window.addEventListener("max:desktop-activity",e=>{if(e.detail?.stopped){stopped=true;render()}if(!pending)api().catch(()=>{})});
window.addEventListener("max:live-event",e=>{if(e.detail?.task?.kind==="operator"&&!pending)api().catch(()=>{})});
api().catch(()=>{});setInterval(()=>{if(!document.hidden&&!pending)api().catch(()=>{})},1800);
})();
