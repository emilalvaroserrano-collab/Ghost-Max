(()=>{"use strict";
const workers=new Map(),toolNames=new Map();let current=null,seq=0,desktop={busy:false,stopped:false},connected=true,held=false,livePhase="Waiting for Max response";
const active=c=>c&&["running","waiting","queued","disconnected"].includes(c.status);
const snap=()=>window.MaxApp?.taskSnapshot?.()||{};
function phase(name){
 const n=String(name||"").toLowerCase().replace(/^ghost[-_]pointer[_-]/,"").replace(/^ghost_task_/,"");
 if(/type_text|input_text|paste|^type$/.test(n))return "Typing";
 if(/click|press_key|tap/.test(n))return "Clicking";
 if(/scroll|swipe/.test(n))return "Scrolling";
 if(/move_pointer|hover|drag/.test(n))return "Moving mouse";
 if(/search|find|ocr|screenshot|status|list_windows|list_apps|read/.test(n))return "Searching";
 if(/open_app|focus|window|chrome/.test(n))return "Opening";
 if(/build|compile|test/.test(n))return "Building";
 if(/edit|write|patch|code/.test(n))return "Coding";
 if(/image|generat/.test(n))return "Generating";
 return "Executing";
}
function clean(v){return String(v||"").replace(/\b[a-f0-9]{32,}\b/gi,"[redacted]").slice(0,1400)}
function make(id,objective,kind){return {id,objective:clean(objective),kind:"work",workerKind:kind,started:Date.now(),status:"waiting",stage:"Waiting for OpenCode response",steps:[],error:""}}
function put(c,stage,status,step,error){
 if(c.needsControl&&held&&["running","waiting","queued"].includes(status))stage="Waiting for you to give control";
 if(stage)c.stage=stage;if(status)c.status=status;
 if(step&&c.steps[c.steps.length-1]!==step)c.steps=[...c.steps.slice(-39),clean(step)];
 if(error)c.error=clean(error);
 if(!active(c)&&!c.finished)c.finished=Date.now();
 window.MaxApp?.upsertTaskCard?.({...c,steps:[...c.steps]});
}
function start(){if(snap().mode!=="text")return null;if(active(current))return current;
 current=make("text-work-"+Date.now()+"-"+(++seq),snap().lastUser,"text");
 put(current,"Waiting for OpenCode response","waiting","Submitted task to selected OpenCode operator. Waiting for model response.");
 return current;}
function complete(c,status,error){if(!c||!active(c))return;c.needsControl=false;put(c,status==="completed"?"Completed":status==="stopped"?"Stopped":"Failed",status,status==="completed"?"OpenCode reported execution completed.":status==="stopped"?"Execution was interrupted.":"OpenCode reported a failure.",error)}
function eventStage(d){return phase(d.name||toolNames.get(d.id))}
function foreground(name){return /(?:^|[_-])(click(?:_text)?|type_text|press_key|scroll|drag|move_pointer|open_app|focus_app|quit_app|chrome_focus_tab|chrome_close_tab|window)$/.test(String(name||""));}
function waitControl(c,name){c.pendingTool=name;if(!held||!foreground(name))return false;c.needsControl=true;put(c,"Waiting for you to give control","waiting","The next step needs the mouse or keyboard: "+clean(name)+". Background tasks can continue.");return true;}
window.addEventListener("max:control-held",e=>{held=!!e.detail?.held;if(held){for(const c of [current,...workers.values()])if(active(c)&&c.pendingTool)waitControl(c,c.pendingTool);}else{for(const c of [current,...workers.values()])if(active(c)&&c.needsControl){c.needsControl=false;put(c,"Control returned · verifying target","waiting","User returned desktop control. Re-checking target before the next action.");}}});

window.addEventListener("max:busy-changed",e=>{if(e.detail?.busy&&snap().mode==="text")start();else if(!e.detail?.busy&&active(current)&&current.status!=="disconnected")put(current,"Verifying execution result","waiting");});
window.addEventListener("max:session-changed",()=>{current=null;toolNames.clear();if(snap().busy)start()});
window.addEventListener("max:session-event",e=>{
 const ev=e.detail||{},d=ev.data||{},t=ev.type||"";
 if(snap().mode!=="text")return;
 if(t==="session.execution.started"){const c=start();if(c)put(c,"Waiting for OpenCode response","waiting","OpenCode accepted the task.");return;}
 const c=active(current)?current:null;if(!c)return;
 if(t==="session.execution.succeeded")complete(c,"completed");
 else if(t==="session.execution.failed")complete(c,"failed",d.error?.message||"Execution failed.");
 else if(t==="session.execution.interrupted")complete(c,"stopped");
 else if(t==="session.idle"){if(active(c)){const outcome=d.outcome;complete(c,outcome==="succeeded"?"completed":outcome==="interrupted"?"stopped":outcome==="failed"?"failed":"completed",d.error?.message);}}
 else if(t==="session.tool.input.started"){toolNames.set(d.id,d.name);put(c,"Preparing "+eventStage(d).toLowerCase(),"running");}
 else if(t==="session.tool.called"){const name=d.name||toolNames.get(d.id);if(!waitControl(c,name))put(c,eventStage(d),"running",eventStage(d)+" · "+clean(name||"operator tool"));}
 else if(t==="session.tool.success"){c.pendingTool=null;c.needsControl=false;put(c,"Waiting for operator response","waiting",eventStage(d)+" step completed.");}
 else if(t==="session.tool.failed"){c.pendingTool=null;c.needsControl=false;put(c,"Waiting for operator response","waiting",eventStage(d)+" step failed: "+clean(d.error?.message||"Tool failed"));}
 else if(t==="permission.asked")put(c,"Waiting for approval","waiting","The operator requested permission.");
 else if(t==="permission.replied")put(c,"Waiting for operator response","waiting","Permission decision received.");
 else if(t==="session.text.delta"||t==="session.text.ended")put(c,"Generating response","running");
 else if(t==="session.reasoning.delta")put(c,"Waiting for operator response","waiting");
});
window.addEventListener("max:session-connection",e=>{connected=!!e.detail?.connected;if(active(current)){if(connected)put(current,"Waiting for operator response","waiting","Connection restored.");else put(current,"Disconnected · reconnecting","disconnected","Live event connection interrupted; checking task again.");}});
window.addEventListener("max:session-snapshot",e=>{if(!active(current))return;if(e.detail?.running){put(current,connected?"Waiting for operator response":"Running · reconnecting","waiting");return;}const items=e.detail?.items||[],lastUser=items.map(i=>i.kind).lastIndexOf("user");const notices=items.slice(lastUser+1).filter(i=>i.kind==="notice"&&i.level==="error");complete(current,notices.length?"failed":"completed",notices.at(-1)?.text);});
window.addEventListener("max:live-event",e=>{
 const d=e.detail||{};
 if(!["coding","task"].includes(d.kind)||!d.task?.id)return;
 const w=d.task,id="worker-"+w.id;let c=workers.get(id);
 if(!c){c=make(id,w.objective||w.title||w.label||"Computer task",w.kind==="operator"?"operator":"coding");workers.set(id,c);put(c,"Delegating to OpenCode","queued",w.model?.providerID&&w.model?.id?"Operator: "+w.model.providerID+"/"+w.model.id+(w.model.variant?" · "+w.model.variant:""):"Delegating the requested task to OpenCode.");}
 if(w.status==="completed"){complete(c,"completed");return;}
 if(w.status==="cancelled"||w.status==="paused"){if(w.status==="paused")put(c,"Paused","waiting","Task paused.");else complete(c,"stopped",w.error);return;}
 if(w.status==="failed"){complete(c,"failed",w.error||"Operator task failed.");return;}
 if(d.event==="step_started")put(c,phase(d.tool),"running",phase(d.tool)+" · "+clean(d.tool));
 else if(d.event==="step_done")put(c,"Waiting for operator response","waiting","Step completed: "+clean(d.summary||d.tool||"action"));
 else if(d.event==="step_failed")put(c,"Waiting for operator response","waiting","Step failed: "+clean(d.error||"action"));
 else {
   const p=(w.progress||[]).filter(x=>x.type==="tool").at(-1);
   if(p&&["running","preparing","pending"].includes(p.status)){if(!waitControl(c,p.name))put(c,phase(p.name),"running",phase(p.name)+" · "+clean(p.name));}
   else {c.pendingTool=null;put(c,"Waiting for operator response","waiting",w.status==="queued"?"Queued for OpenCode.":"OpenCode job active; waiting for the next tool or result.");}
 }
});
// A latched desktop stop does not mean a model/terminal task failed. Wait for
// actual execution interrupted/failed events, not the recurring safety poll.
window.addEventListener("max:desktop-activity",e=>{desktop=e.detail||desktop;});
window.addEventListener("max:live-event",e=>{const d=e.detail||{};if(d.kind==="sent"||d.kind==="user")livePhase="Waiting for Max response";else if(d.kind==="assistant")livePhase="Generating response";else if(d.kind==="tool")livePhase=d.status==="running"?"Executing "+phase(d.name).toLowerCase():"Waiting for operator response";else if(d.kind==="error")livePhase="Response failed";else if(d.kind==="done")livePhase="Waiting for Max response";});
function el(tag,cls,txt){const n=document.createElement(tag);if(cls)n.className=cls;if(txt!=null)n.textContent=txt;return n;}
function updateCard(node,c){
 const give=node.querySelector(".max-task-give");give.hidden=true;
 node.dataset.state=c.status;node.querySelector(".max-task-title").textContent=c.stage;
 const subject=node.querySelector(".max-task-objective");if(subject.textContent!==c.objective)subject.textContent=c.objective||"Operator task";
 const steps=node.querySelector(".max-task-steps");const sig=JSON.stringify(c.steps);if(steps.dataset.sig!==sig){steps.replaceChildren(...c.steps.map(x=>el("li","",x)));steps.dataset.sig=sig;}
 const error=node.querySelector(".max-task-error");error.hidden=!c.error;error.textContent=c.error||"";
 node.dataset.started=c.started;node.dataset.finished=c.finished||"";tick(node);
}
function tick(node){const secs=Math.max(0,Math.floor(((Number(node.dataset.finished)||Date.now())-Number(node.dataset.started))/1000));node.querySelector(".max-task-time").textContent=Math.floor(secs/60)+":"+String(secs%60).padStart(2,"0");}
function renderCard(c,open){const node=el("details","max-task-card");node.dataset.id=c.id;node.open=open.has(c.id);
 const summary=el("summary"),dots=el("span","max-task-dots");dots.setAttribute("aria-hidden","true");dots.append(el("i"),el("i"),el("i"));const title=el("span","max-task-title");title.setAttribute("role","status");title.setAttribute("aria-live","polite");const give=el("button","max-task-give","Give Control");give.type="button";give.hidden=true;give.onclick=async e=>{e.preventDefault();e.stopPropagation();give.disabled=true;try{await window.MaxDesktopControl?.give();}catch(err){give.title=err.message;}finally{give.disabled=false;}};summary.append(dots,title,give,el("time","max-task-time"));
 const body=el("div","max-task-body");body.append(el("pre","max-task-objective"),el("ol","max-task-steps"),el("p","max-task-error"));node.append(summary,body);updateCard(node,c);return node;}
window.MaxTaskIndicator={renderCard,updateCard,label:()=>snap().mode==="live"?livePhase+"…":active(current)?current.stage+"…":"Waiting for OpenCode response…"};
setInterval(()=>document.querySelectorAll(".max-task-card").forEach(tick),1000);
})();
