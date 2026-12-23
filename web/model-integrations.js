(()=>{"use strict";
const $=id=>document.getElementById(id),dialog=$("modelIntegrationsDialog"),button=$("modelIntegrationsButton");
if(!dialog||!button)return;
const local=location.hostname==="127.0.0.1"||location.hostname==="localhost";
const msg=$("integrationMessage"),link=$("chatgptAuthLink"),code=$("chatgptCode"),submit=$("chatgptCodeSubmit");
let poll=0,busy=false;
function note(text){msg.textContent=text||""}
async function api(path="",body){const opts=body===undefined?{cache:"no-store"}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body),cache:"no-store"};const r=await fetch("/api/model-integrations"+path,opts);const j=await r.json();if(!r.ok||!j.ok)throw Error(j.error||"Integration unavailable");return j}
function render(data){for(const row of data.integrations||[]){const id=row.id==="openai"?"chatgpt":"claude";const status=$(id+"IntegrationStatus");status.textContent=row.connected?"Connected · "+row.models+" models":row.supported?"Not connected":"Not available in this OpenCode version";status.dataset.connected=String(row.connected);$(id+"SignIn").disabled=!local||!row.supported||busy;} $("claudeConnectExisting").disabled=!local||busy;}
async function refresh(){try{render(await api());}catch(e){note(e.message)}}
function stopPoll(){if(poll)clearInterval(poll);poll=0}
function clearAuth(){link.hidden=true;link.removeAttribute("href");code.hidden=true;code.value="";submit.hidden=true;$("chatgptCancel").hidden=true;stopPoll()}
async function updateModels(){if(window.MaxOperatorModel)await window.MaxOperatorModel.load();document.dispatchEvent(new Event("ghost:models-refresh"));}
async function pollChatGPT(){try{const data=await api("/chatgpt/status",{});if(data.status==="complete"){clearAuth();note("ChatGPT account connected.");await refresh();await updateModels()}else if(["expired","failed","idle","unknown"].includes(data.status)){clearAuth();note("Sign-in ended. You can try again.")}}catch(e){clearAuth();note(e.message)}}
async function run(fn){if(busy)return;busy=true;try{await fn()}catch(e){note(e.message)}finally{busy=false;await refresh()}}
button.addEventListener("click",()=>{note(local?"":"Sign-in is completed in Max on the Mac. Connected models are available here.");dialog.showModal();refresh();if(!link.hidden&&!poll)poll=setInterval(pollChatGPT,2500)});
$("closeIntegrations").addEventListener("click",()=>dialog.close());
$("refreshIntegrations").addEventListener("click",()=>run(async()=>{if(local){render(await api("/refresh",{}));await updateModels()}else{await refresh()}note("Model integrations refreshed.")}));
$("chatgptSignIn").addEventListener("click",()=>run(async()=>{clearAuth();const d=await api("/chatgpt/start",{});link.href=d.url;if(/Chrome\//.test(navigator.userAgent))link.target="_blank";link.hidden=false;$("chatgptCancel").hidden=false;code.hidden=d.mode!=="code";submit.hidden=d.mode!=="code";note("Open the official OpenAI sign-in page below. Choose Continue with Google if your ChatGPT account uses it.");poll=setInterval(pollChatGPT,2500);}));
$("chatgptCodeSubmit").addEventListener("click",()=>run(async()=>{await api("/chatgpt/complete",{code:code.value});code.value="";await pollChatGPT()}));
$("chatgptCancel").addEventListener("click",()=>run(async()=>{await api("/chatgpt/cancel",{});clearAuth();note("Sign-in cancelled.")}));
$("claudeSignIn").addEventListener("click",()=>run(async()=>{await api("/claude/start",{});note("Complete the official Claude Code sign-in on the Mac. Choose Google if offered, then return here and tap Connect existing Claude login.")}));
$("claudeConnectExisting").addEventListener("click",()=>run(async()=>{await api("/claude/connect",{});note("Claude account connected.");await updateModels()}));
if(!local){$("chatgptSignIn").disabled=true;$("claudeSignIn").disabled=true;$("claudeConnectExisting").disabled=true}
dialog.addEventListener("close",()=>{if(poll)stopPoll()});
})();
