(()=>{"use strict";
const $=id=>document.getElementById(id),panel=$("ocLogPanel"),app=$("app");if(!panel||!app)return;
const local=["127.0.0.1","localhost"].includes(location.hostname);
const jobs=new Map(),sessions=new Map(),events=new Map();let selected="",timer=null,polling=false,hiddenByUser=false,signature="",filter="all";
const get=async path=>{const r=await fetch(path,{cache:"no-store"});if(!r.ok)throw Error("HTTP "+r.status);return r.json()};
const node=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!=null)n.textContent=text;return n};
const clean=v=>String(v??"").replace(/(?:Bearer\s+)[^\s"',]+/gi,"Bearer [redacted]").replace(/\b(?:gh[pousr]_|github_pat_|cf[au]t_|AIza|sk-(?:proj-)?)\S{15,}/g,"[redacted]").replace(/\b(?:[a-f0-9]{32,})\b/gi,"[redacted]").replace(/((?:api[_ -]?key|secret|password|authorization|access[_ -]?token|refresh[_ -]?token|job|lease)\s*["']?\s*[:=]\s*["']?)[^\s"',}]+/gi,"$1[redacted]").slice(0,6000);
const model=m=>typeof m==="string"?clean(m):m&&typeof m==="object"?clean([m.providerID||m.provider,m.id||m.modelID||m.name].filter(Boolean).join("/")+(m.variant?" #"+m.variant:"")):"";
const active=j=>["queued","running","waiting","paused","preparing"].includes(j.status);
function kind(n){n=String(n||"").toLowerCase();if(/chrome|browser|playwright|web[_-]?navigate/.test(n))return "browser";if(/ghost[-_]pointer|ghost_task_|peekaboo|click|scroll|type_text|press_key|move_pointer|focus_app|open_app|ocr|screenshot|list_windows/.test(n))return "desktop";if(/bash|shell|terminal|command|exec|read|glob|grep|edit|patch|write|build|test/.test(n)&&!n.startsWith("max-"))return "terminal";return "connector"}
const labels={desktop:"Desktop",browser:"Browser",terminal:"CLI / Coding",connector:"Connector",status:"Status"};
function updateJob(j){if(!j?.id&&!j?.session_id)return;const id=String(j.id||j.session_id);jobs.set(id,{...jobs.get(id),...j,id});}
function current(){const s=window.MaxApp?.taskSnapshot?.()||{};if(s.sessionID){const id="chat:"+s.sessionID;updateJob({id,session_id:s.sessionID,kind:"text",objective:s.lastUser||"Current chat",status:s.busy?"running":"idle"});return id}return null}
function choose(){const list=[...jobs.values()].sort((a,b)=>Number(active(b))-Number(active(a))||(b.created||0)-(a.created||0));if(!jobs.has(selected))selected=list[0]?.id||"";return list}
function formatTime(v){if(!v)return "";const t=Number(v);return new Date(t<1e12?t*1000:t).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit",second:"2-digit"})}
function toolRow(t){const x=node("details","oc-log-row");x.dataset.key="tool:"+t.id;const sum=node("summary","oc-log-head");sum.append(node("span","oc-log-time",formatTime(t.at)),node("span","oc-log-kind",labels[kind(t.name)]),node("code","oc-log-name",clean(t.name||"tool")),node("span","oc-log-state "+String(t.status||""),clean(t.status||"unknown")));x.append(sum);
const body=node("div","oc-log-details");const input=t.input&&typeof t.input==="object"?t.input:{};const args={};for(const [k,v] of Object.entries(input)){if(/job|lease|token|password|secret|key|auth|image|base64/i.test(k))continue;if(["command","cmd","app","app_target","target","url","text","path","file_path","x","y","direction","amount","keys","key","window_id","query","description","pattern"].includes(k))args[k]=typeof v==="string"?clean(v):clean(JSON.stringify(v))}
if(Object.keys(args).length){body.append(node("div","oc-log-caption","Input"),node("pre","oc-log-pre",Object.entries(args).map(([k,v])=>k+": "+v).join("\n")))}
if(t.output){body.append(node("div","oc-log-caption","Result / output"),node("pre","oc-log-pre",clean(t.output)))}
if(t.error)body.append(node("pre","oc-log-pre oc-log-error",clean(t.error)));
if(!body.childNodes.length)body.append(node("div","oc-log-muted","No result received yet."));
x.append(body);return x}
function line(txt,state,at,key){const e=node("div","oc-log-line "+(state||""));e.dataset.key=key||"";e.append(node("span","oc-log-time",formatTime(at)),node("span","",clean(txt)));return e}
function render(){const list=choose(),sel=$("ocLogJobs"),j=jobs.get(selected),old=sel.value;const opts=list.map(x=>[x.id,(x.kind==="text"?"Chat":x.kind==="operator"?"Operator":"Coding")+" · "+(x.objective||x.session_id||x.id).slice(0,75)]);const osig=JSON.stringify(opts);if(sel.dataset.sig!==osig){sel.replaceChildren(...opts.map(([id,label])=>{const o=node("option","",label);o.value=id;return o}));sel.dataset.sig=osig}sel.value=selected;sel.disabled=!list.length;
$("ocLogModel").textContent=j?(model(j.model||j.worker_model)||"Model not yet reported"):"No active task";
$("ocLogStatus").textContent=j?j.status||"unknown":"Idle";$("ocLogStatus").dataset.state=j?.status||"idle";
const rows=j?(sessions.get(j.session_id)||[]).filter(t=>t.kind==="tool"):[];const live=j?(events.get(j.session_id)||new Map()):new Map();const merged=new Map(rows.map(t=>[String(t.id),t]));for(const [id,t] of live){if(!merged.has(id)||["preparing","running"].includes(merged.get(id).status||""))merged.set(id,{...merged.get(id),...t})}
const prog=j?.progress||[];const payload={selected,filter,rows:[...merged.values()],prog,error:j?.error,result:j?.result,status:j?.status};const next=JSON.stringify(payload);if(next===signature)return;signature=next;const body=$("ocLogBody"),opened=new Set([...body.querySelectorAll("details[open]")].map(x=>x.dataset.key)),near=body.scrollHeight-body.scrollTop-body.clientHeight<65,scroll=body.scrollTop;
const log=[];if(!j)log.push(node("p","oc-log-muted","Start a task and OpenCode’s real tool calls will appear here."));
if(j){if(filter==="all"||filter==="status"){log.push(line("Task: "+(j.objective||"OpenCode session"),"",j.created,"objective"));for(const [i,p] of prog.entries()){if(p.type==="tool")continue;if(/reasoning|text\.delta|input\.delta/i.test(p.type||""))continue;const text=p.text||p.name||p.type;if(text)log.push(line(text,p.type==="poll_error"?"oc-log-error":"",p.at,"p:"+i))}}
for(const t of merged.values()){if(filter!=="all"&&kind(t.name)!==filter)continue;const row=toolRow(t);row.open=opened.has(row.dataset.key);log.push(row)}
if((filter==="all"||filter==="status")&&j.error)log.push(line(j.error,"oc-log-error",j.finished,"failure"));
if((filter==="all"||filter==="status")&&j.result&&j.status==="completed"){const result=node("details","oc-log-row");result.dataset.key="result";result.open=opened.has("result");result.append(node("summary","","Final response"),node("pre","oc-log-pre",clean(j.result)));log.push(result)}
if(log.length===0)log.push(node("p","oc-log-muted","No matching tool calls yet."));}
body.replaceChildren(...log);body.scrollTop=near?body.scrollHeight:scroll;
}
async function poll(){if(polling||panel.hidden)return;polling=true;try{const text=current();if(local){const a=await Promise.allSettled([get("/api/operator/tasks"),get("/api/coding/status")]);for(const v of a)if(v.status==="fulfilled")for(const job of v.value.tasks||[])updateJob(job)}
if(!selected||!jobs.has(selected)){selected=choose()[0]?.id||text||""}
const j=jobs.get(selected);if(j?.session_id){const sid=encodeURIComponent(j.session_id);const r=await Promise.allSettled([get("/api/session/"+sid+"/messages"),j.kind==="text"?get("/api/session/"+sid):Promise.resolve(null)]);if(r[0].status==="fulfilled")sessions.set(j.session_id,r[0].value.items||[]);else $("ocLogConnection").textContent="Waiting for OpenCode messages";if(r[1].status==="fulfilled"&&r[1].value){const q=r[1].value.data||{};if(q.model)j.model=q.model}}
$("ocLogConnection").textContent="OpenCode event stream";render()}catch(e){$("ocLogConnection").textContent="Disconnected · retrying";}finally{polling=false}}
function show(auto=false){if(auto&&(hiddenByUser||innerWidth<900))return;panel.hidden=false;app.classList.add("oc-log-open");$("ocLogToggle")?.setAttribute("aria-expanded","true");clearInterval(timer);timer=setInterval(poll,1800);poll();render()}
function close(){hiddenByUser=true;panel.hidden=true;app.classList.remove("oc-log-open");$("ocLogToggle")?.setAttribute("aria-expanded","false");clearInterval(timer)}
$("ocLogClose").onclick=close;$("ocLogToggle").onclick=()=>{if(panel.hidden){hiddenByUser=false;show()}else close()};
document.querySelectorAll("[data-oc-log-open]").forEach(b=>b.onclick=()=>{hiddenByUser=false;show()});
$("ocLogJobs").onchange=e=>{selected=e.target.value;signature="";poll();render()};$("ocLogFilter").onchange=e=>{filter=e.target.value;render()};
window.addEventListener("max:live-event",e=>{const d=e.detail||{};if(["coding","task"].includes(d.kind)&&d.task?.id){const j=d.task;updateJob(j);if(active(j)&&(!selected||!active(jobs.get(selected)||{}))){selected=j.id;show(true)}if(!panel.hidden)render()}});
window.addEventListener("max:busy-changed",e=>{if(e.detail?.busy){const id=current();if(id&&(!selected||!active(jobs.get(selected)||{})))selected=id;show(true)}else if(!panel.hidden)poll()});
window.addEventListener("max:session-event",e=>{const ev=e.detail||{},d=ev.data||{},t=ev.type||"";if(!t.startsWith("session.tool."))return;const sid=d.sessionID||window.MaxApp?.taskSnapshot?.().sessionID;if(!sid||!d.id)return;let map=events.get(sid);if(!map){map=new Map();events.set(sid,map)}const old=map.get(d.id)||{id:d.id,kind:"tool",at:Date.now()/1000};let next={...old};if(d.name)next.name=d.name;if(t.endsWith("input.started"))next.status="preparing";if(t.endsWith("called")){next.status="running";next.input=d.input||{}}if(t.endsWith("success")||t.endsWith("failed")){next.status=t.endsWith("success")?"success":"error";next.output=(d.content||[]).filter(c=>c.type==="text").map(c=>c.text).join("\n");next.error=d.error?.message||""}map.set(d.id,next);if(!panel.hidden)render()});
window.addEventListener("max:session-changed",()=>{current();if(!panel.hidden)poll()});
window.addEventListener("max:session-connection",e=>{if(!e.detail?.connected)$("ocLogConnection").textContent="Event stream reconnecting"});
// Real event-triggered activity, no simulated execution.
if(innerWidth>=1100)show(true);
})();
