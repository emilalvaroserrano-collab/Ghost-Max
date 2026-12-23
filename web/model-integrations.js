(()=>{"use strict";
const $=id=>document.getElementById(id),dialog=$("modelIntegrationsDialog"),button=$("modelIntegrationsButton");
if(!dialog||!button)return;
const local=location.hostname==="127.0.0.1"||location.hostname==="localhost";
const msg=$("integrationMessage"),link=$("chatgptAuthLink"),code=$("chatgptCode"),submit=$("chatgptCodeSubmit");
let poll=0,busy=false,claudePoll=0,claudeDeadline=0,checking=false;
function note(text){msg.textContent=text||""}
async function api(path="",body){const opts=body===undefined?{cache:"no-store"}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body),cache:"no-store"};const r=await fetch("/api/model-integrations"+path,opts);const j=await r.json();if(!r.ok||!j.ok)throw Error(j.error||"Integration unavailable");return j}
function render(data){for(const row of data.integrations||[]){const id=row.id==="openai"?"chatgpt":"claude";const status=$(id+"IntegrationStatus");status.textContent=row.connected?"Connected · "+row.models+" models":row.supported?"Not connected":"Not available in this OpenCode version";status.dataset.connected=String(row.connected);$(id+"SignIn").disabled=!local||!row.supported||busy;} $("claudeConnectExisting").disabled=!local||busy;}
async function refresh(){try{const data=await api();render(data);return data}catch(e){note(e.message);return null}}
function stopClaudePoll(){if(claudePoll)clearInterval(claudePoll);claudePoll=0;claudeDeadline=0}
async function pollClaude(){if(checking||!claudeDeadline)return;if(Date.now()>claudeDeadline){stopClaudePoll();note("Claude sign-in is not yet verified. You can try again.");return}checking=true;try{await api("/claude/connect",{});const status=await api("/refresh",{});render(status);if(status.integrations?.some(x=>x.id==="claude-agent"&&x.connected)){stopClaudePoll();note("Claude account connected.");await updateModels()}}catch(e){if(!String(e.message).includes("Finish the Claude Code"))note(e.message)}finally{checking=false}}
function stopPoll(){if(poll)clearInterval(poll);poll=0}
function clearAuth(){link.hidden=true;link.removeAttribute("href");code.hidden=true;code.value="";submit.hidden=true;$("chatgptCancel").hidden=true;stopPoll()}
async function updateModels(){if(window.MaxOperatorModel)await window.MaxOperatorModel.load();document.dispatchEvent(new Event("ghost:models-refresh"));}
async function pollChatGPT(){if(checking)return;checking=true;try{const data=await api("/chatgpt/status",{});if(data.status==="complete"||data.status==="idle"){const status=await api("/refresh",{});render(status);if(status.integrations?.some(x=>x.id==="openai"&&x.connected)){clearAuth();note("ChatGPT account connected.");await updateModels()}else if(data.status==="idle"){clearAuth();note("Sign-in is not yet verified. Try again.")}}else if(["expired","failed"].includes(data.status)){clearAuth();note("Sign-in ended. You can try again.")}}catch(e){note(e.message)}finally{checking=false}}
async function run(fn){if(busy)return;busy=true;try{await fn()}catch(e){note(e.message)}finally{busy=false;await refresh()}}
button.addEventListener("click",()=>{note(local?"":"Sign-in is completed in Max on the Mac. Connected models are available here.");dialog.showModal();refresh();if(!link.hidden&&!poll)poll=setInterval(pollChatGPT,2500)});
$("closeIntegrations").addEventListener("click",()=>dialog.close());
$("refreshIntegrations").addEventListener("click",()=>run(async()=>{if(local){render(await api("/refresh",{}));await updateModels()}else{await refresh()}note("Model integrations refreshed.")}));
$("chatgptSignIn").addEventListener("click",()=>run(async()=>{clearAuth();const d=await api("/chatgpt/start",{});link.href=d.url;if(/Chrome\//.test(navigator.userAgent))link.target="_blank";link.hidden=false;$("chatgptCancel").hidden=false;code.hidden=d.mode!=="code";submit.hidden=d.mode!=="code";note("Open the official OpenAI sign-in page below. Choose Continue with Google if your ChatGPT account uses it.");poll=setInterval(pollChatGPT,2500);}));
$("chatgptCodeSubmit").addEventListener("click",()=>run(async()=>{await api("/chatgpt/complete",{code:code.value});code.value="";await pollChatGPT()}));
$("chatgptCancel").addEventListener("click",()=>run(async()=>{await api("/chatgpt/cancel",{});clearAuth();note("Sign-in cancelled.")}));
$("claudeSignIn").addEventListener("click",()=>run(async()=>{await api("/claude/start",{});note("Complete the official Claude Code sign-in. Max will verify and connect the account automatically.");stopClaudePoll();claudeDeadline=Date.now()+15*60*1000;claudePoll=setInterval(pollClaude,5000)}));
$("claudeConnectExisting").addEventListener("click",()=>run(async()=>{await api("/claude/connect",{});const data=await api("/refresh",{});render(data);if(!data.integrations?.some(x=>x.id==="claude-agent"&&x.connected))throw Error("Claude sign-in is not yet verified.");stopClaudePoll();note("Claude account connected.");await updateModels()}));
if(!local){$("chatgptSignIn").disabled=true;$("claudeSignIn").disabled=true;$("claudeConnectExisting").disabled=true}
window.addEventListener("focus",()=>{if(dialog.open){refresh();if(poll)pollChatGPT();if(claudeDeadline)pollClaude()}});document.addEventListener("visibilitychange",()=>{if(!document.hidden&&dialog.open){refresh();if(poll)pollChatGPT();if(claudeDeadline)pollClaude()}});
})();
