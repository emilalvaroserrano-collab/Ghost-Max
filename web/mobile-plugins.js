(()=>{"use strict";
const $=id=>document.getElementById(id),nav=document.querySelector(".bottom-nav"),dialog=$("maxPluginBrowser");if(!nav||!dialog)return;
const local=["localhost","127.0.0.1"].includes(location.hostname),items=$("maxPluginRows"),search=$("maxPluginSearch"),filters=$("maxPluginFilters"),detail=$("maxPluginDetail"),list=$("maxPluginList"),label=$("maxPluginTitle"),notice=$("maxPluginNotice");let rows=[],states={},category="All",chosen=null,refreshTimer=0,detailTimer=0,version=0,info=null,busy=false;
const categories=["All","Communication","Productivity","Design","Developer","Commerce","Data","Research","Media","Automation"];
const stateNames={connected:"Connected",needs_auth:"Sign-in required",configured:"Configured",pending:"Connecting…",disabled:"Disabled",failed:"Connection failed",not_connected:"Not connected",unknown:"Status unavailable"};
const node=(tag,text,cls)=>{const n=document.createElement(tag);if(text)n.textContent=text;if(cls)n.className=cls;return n};
function tab(name){nav.querySelectorAll("[data-nav]").forEach(b=>b.setAttribute("aria-current",String(b.dataset.nav===name)))}
function home(){if(dialog.open)dialog.close();$("closePeek")?.click();$("homeView")?.classList.add("hidden");$("chat")?.classList.remove("hidden");document.querySelector(".composer-wrap")?.classList.remove("hidden");tab("home")}
function reset(){version++;clearInterval(detailTimer);chosen=null;info=null;busy=false;detail.hidden=true;menuOpen=false;list.hidden=false;label.textContent="Plugins";$("maxPluginBack").setAttribute("aria-label","Back to Home");render()}
const icons={
"google-drive":'<svg viewBox="0 0 48 48" aria-hidden="true"><path fill="#0F9D58" d="M17 4h14l13 23H30L17 4z"/><path fill="#4285F4" d="m17 4 13 23-7 12H8L2 28 17 4z"/><path fill="#FBBC04" d="M30 27h14l-7 12H8l7-12z"/></svg>',
"google-gmail":'<svg viewBox="0 0 48 48" aria-hidden="true"><path fill="#4285f4" d="M5 12h7v29H5z"/><path fill="#34a853" d="M36 12h7v29h-7z"/><path fill="#ea4335" d="M5 11c0-4 4-5 7-2l12 9 12-9c3-3 7-2 7 2v9l-19 14L5 20z"/><path fill="#fbbc04" d="m36 9 7 5v6l-7 5z"/><path fill="#c5221f" d="m5 11 7-2v16l-7-5z"/></svg>',
"google-calendar":'<svg viewBox="0 0 48 48" aria-hidden="true"><rect x="5" y="6" width="38" height="36" rx="7" fill="#4285f4"/><path fill="#1967d2" d="M5 14V12q0-6 6-6h26q6 0 6 6v2z"/><rect x="11" y="15" width="26" height="21" rx="3" fill="white"/><text x="24" y="31" text-anchor="middle" font-size="17" font-family="Arial" font-weight="700" fill="#4285f4">31</text></svg>',
"google-sheets":'<svg viewBox="0 0 48 48" aria-hidden="true"><path fill="#188038" d="M10 3h20l9 9v33H10z"/><path fill="#81c995" d="M30 3v10h9z"/><path stroke="white" stroke-width="2.3" fill="none" d="M16 20h17v16H16zM16 25h17M16 31h17M24 20v16"/></svg>',
"google-docs":'<svg viewBox="0 0 48 48" aria-hidden="true"><path fill="#4285f4" d="M10 3h20l9 9v33H10z"/><path fill="#a8c7fa" d="M30 3v10h9z"/><path stroke="white" stroke-width="2.4" stroke-linecap="round" d="M16 21h17M16 26h17M16 31h17M16 36h12"/></svg>',
"notion":'<svg viewBox="0 0 48 48" aria-hidden="true"><rect x="6" y="7" width="36" height="35" rx="3" fill="#fff"/><path stroke="#181818" stroke-width="3" fill="none" d="m8 10 30 2v28L8 37z"/><text x="24" y="33" text-anchor="middle" font-family="Georgia" font-size="27" font-weight="bold" fill="#161616">N</text></svg>',
"slack":'<svg viewBox="0 0 48 48" aria-hidden="true"><g stroke-width="7" stroke-linecap="round"><path stroke="#36c5f0" d="M17 5v12M5 17h1"/><path stroke="#2eb67d" d="M43 17H31M31 5v1"/><path stroke="#ecb22e" d="M31 43V31m12 0h-1"/><path stroke="#e01e5a" d="M5 31h12m0 12v-1"/></g></svg>',
"canva":'<svg viewBox="0 0 48 48" aria-hidden="true"><defs><linearGradient id="canvaGrad" x1="0" y1="1" x2="1" y2="0"><stop stop-color="#00c4cc"/><stop offset="1" stop-color="#7d2ae8"/></linearGradient></defs><rect x="3" y="3" width="42" height="42" rx="13" fill="url(#canvaGrad)"/><text x="23" y="34" text-anchor="middle" font-size="34" font-family="Georgia" font-style="italic" fill="white">C</text></svg>'
};
function icon(e){const el=node("span",icons[e.id]?"":e.mark||e.name.slice(0,1),"max-plugin-logo"+(icons[e.id]?" max-plugin-logo-vector":""));el.style.setProperty("--logo-color",e.color||"#9b7bf1");el.setAttribute("aria-hidden","true");if(icons[e.id])el.innerHTML=icons[e.id];return el}
let view="featured",menuOpen=false;
const installedStates=new Set(["connected","needs_auth","configured","pending","disabled","failed"]);
const popularIds=["google-drive","google-calendar","google-gmail","notion","slack","canva","github"];
const newIds=["elevenlabs","composio","monday","zoom","tavily","firecrawl","context7","airtable","miro","perplexity","gitlab","sentry","deepwiki","make","apify","huggingface","exa","box","todoist","todoist-comms","todoist-automations","microsoft-learn","aws-knowledge","shop","canva","hubspot","supabase","neon","intercom","datadog","paypal"];
function navigate(v){view=v;category="All";search.value="";menuOpen=false;render();$("maxPluginContent").scrollTop=0}
function row(e){const b=node("button","","max-plugin-row");b.type="button";b.dataset.connector=e.id;const actual=states[e.id]||"unknown";b.append(icon(e));const body=node("span","","max-plugin-info");body.append(node("strong",e.name),node("span",e.description));if(actual==="connected"||installedStates.has(actual))body.append(node("small",stateNames[actual],actual==="connected"?"connected":""));b.append(body);const arrow=node("span",installedStates.has(actual)?"•••":"+","max-plugin-chevron");arrow.setAttribute("aria-hidden","true");b.append(arrow);b.setAttribute("aria-label",e.name+(installedStates.has(actual)?", manage plugin":", connect plugin"));b.onclick=()=>show(e);return b}
function group(title,entries,v,strip=false){const sec=node("section","","max-plugin-section");const head=node("button",title+" ›","max-plugin-section-title");head.type="button";head.onclick=()=>navigate(v);sec.append(head);
 if(strip){const bar=node("div","","max-installed-strip");for(const e of entries.slice(0,5)){const b=node("button","","max-installed-icon");b.type="button";b.title=e.name;b.setAttribute("aria-label","Manage "+e.name);b.append(icon(e));b.onclick=()=>show(e);bar.append(b)}if(entries.length>5){const b=node("button","+"+(entries.length-5),"max-installed-more");b.onclick=()=>navigate("installed");bar.append(b)}if(!entries.length)bar.append(node("span",Object.keys(states).length?"No installed plugins yet.":"Checking installed plugins…","max-installed-empty"));sec.append(bar)}
 else {const group=node("div","","max-plugin-group");for(const e of entries)group.append(row(e));if(!entries.length)group.append(node("p","No matching plugins.","max-plugin-empty"));sec.append(group)}
 items.append(sec)}
function render(){
 filters.replaceChildren();items.replaceChildren();const q=search.value.trim().toLowerCase();
 if(!chosen){label.textContent=q?"Search plugins":({featured:"Plugins",installed:"Installed",popular:"Popular",new:"New & Noteworthy",all:"All plugins"}[view]||"Plugins");label.classList.add("max-plugin-title-select");label.setAttribute("role","button");label.tabIndex=0;label.setAttribute("aria-expanded",String(menuOpen));}
 filters.hidden=!(view==="all"||q||menuOpen);if(menuOpen){for(const [v,t] of [["featured","Plugins"],["installed","Installed"],["popular","Popular"],["new","New & Noteworthy"],["all","All plugins"]]){const b=node("button",t);b.type="button";b.setAttribute("aria-pressed",String(v===view));b.onclick=()=>navigate(v);filters.append(b)}}
 else if(view==="all"||q){for(const c of categories){const b=node("button",c);b.type="button";b.setAttribute("aria-pressed",String(c===category));b.onclick=()=>{category=c;render()};filters.append(b)}}
 const installed=rows.filter(x=>installedStates.has(states[x.id]));const lookup=ids=>ids.map(id=>rows.find(r=>r.id===id)).filter(Boolean);
 if(q){group("Search results",rows.filter(x=>(category==="All"||x.category===category)&&[x.name,x.description,x.category].join(" ").toLowerCase().includes(q)),"all");return;}
 if(view==="featured"){group("Installed",installed,"installed",true);group("Popular",lookup(popularIds).slice(0,4),"popular");group("New & Noteworthy",lookup(newIds).slice(0,4),"new");const all=node("button","Browse all "+rows.length+" plugins ›","max-plugin-section-title max-plugin-browse-all");all.type="button";all.onclick=()=>navigate("all");items.append(all);}
 else if(view==="installed")group("Installed",installed,"installed");
 else if(view==="popular")group("Popular",lookup(popularIds),"popular");
 else if(view==="new")group("New & Noteworthy",lookup(newIds),"new");
 else group("All plugins",rows.filter(x=>category==="All"||x.category===category),"all");
}
label.addEventListener("click",()=>{if(!chosen){menuOpen=!menuOpen;render()}});
label.addEventListener("keydown",e=>{if(!chosen&&(e.key==="Enter"||e.key===" ")){e.preventDefault();menuOpen=!menuOpen;render()}});
async function api(path,body){const r=await fetch("/api/connector-catalog"+path,body?{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)}:{cache:"no-store"});let j;try{j=await r.json()}catch(_){throw Error("Connector service is not active yet.")}if(!r.ok||!j.ok)throw Error(j.error||"Connector unavailable.");return j}
function field(title,control){const l=node("label",title,"max-plugin-field");l.append(control);return l}
function input(placeholder,type="text"){const i=document.createElement("input");i.type=type;i.placeholder=placeholder;i.autocomplete="off";return i}
function button(text,fn,primary=true){const b=node("button",text,primary?"max-plugin-primary":"max-plugin-secondary");b.type="button";b.onclick=fn;return b}
function say(text,error=false){const n=$("maxPluginActionNotice");if(n){n.textContent=text;n.dataset.error=String(error)}}
function refreshStatus(d){
 if(!chosen||d.id!==chosen.id)return;
 info=d;states[d.id]=d.status;
 const s=$("maxPluginState");if(s){s.textContent=stateNames[d.status]||"Status unavailable";s.classList.toggle("connected",d.status==="connected")}
 const initial=$("maxPluginSignIn");if(initial)initial.hidden=d.auth?.state==="pending"||d.status==="connected";
 const a=$("maxPluginAuthBox");if(!a)return;
 if(!d.auth){a.replaceChildren();return}
 const auth=d.auth,prior=a.dataset.authState||"",key=[auth.state,auth.url||"",auth.submitted||false,d.status].join("|");
 if(prior===key)return;
 a.dataset.authState=key;a.replaceChildren();
 if(d.status==="connected"){a.append(node("p","OpenCode confirms this connector is connected."));return}
 if(auth.state==="pending"){
  if(auth.submitted){a.append(node("p","Authorization returned to the Mac. Verifying OpenCode connection…"));a.append(button("Restart sign-in",()=>action("restart"),false));return}
  if(auth.url){
   let url;try{url=new URL(auth.url)}catch(_){}
   if(url?.protocol==="https:"){
    a.append(node("p","1. Open the official provider sign-in and approve access."));
    const link=node("a","Continue to "+url.hostname+" ↗","max-plugin-primary");link.href=url.href;link.target="_blank";link.rel="noopener noreferrer";a.append(link);
    a.append(node("p","2. On your phone, the local callback page may show “site can’t be reached.” That is expected. Copy the full address from the browser’s address bar and paste it below."));
    const expected=url.searchParams.get("redirect_uri");if(expected)a.append(node("code",expected+"?code=…&state=…"));
    const cb=input("Paste full callback URL","text");cb.autocapitalize="off";cb.spellcheck=false;cb.inputMode="url";cb.autocomplete="off";
    a.append(field("Callback address",cb),button("Complete sign-in",async()=>{if(await action("callback",{callback:cb.value.trim()}))cb.value=""}));
   }
  }else a.append(node("p","Waiting for the provider authorization link. If OpenCode opens the Mac browser, you can sign in there."));
  a.append(button("Restart sign-in",()=>action("restart"),false),button("Cancel sign-in",()=>action("cancel"),false));
 }else if(auth.state==="failed"||auth.state==="expired"||auth.state==="cancelled"){a.append(node("p","Sign-in did not complete. Start a fresh attempt."),button("Restart sign-in",()=>action("restart")))}
 else if(auth.state==="finished"){a.append(node("p","Authorization returned. Waiting for OpenCode to verify the connection."),button("Restart sign-in",()=>action("restart"),false))}
}
async function action(kind,extra={}){if(busy||!chosen)return false;const tag=version,id=chosen.id;busy=true;const buttons=[...detail.querySelectorAll("button")];buttons.forEach(b=>b.disabled=true);say("Working with OpenCode…");try{const d=await api("/action",{id,action:kind,confirmed:true,...extra});if(tag!==version)return;info=d;refreshStatus(d);if(kind==="configure"||kind==="disconnect"||kind==="reconnect"||kind==="forget"||kind==="sign-out"){draw(d);say(kind==="configure"?"Connector configured. Sign in if required.":"Updated OpenCode connection.");}else say(kind==="authorize"||kind==="restart"?"Authorization started. Complete provider sign-in.":kind==="callback"?"Checking authorization…":"Updated.");render();return true}catch(e){if(tag===version)say(e.message,true);return false}finally{if(tag===version){busy=false;buttons.forEach(b=>b.disabled=false)}}}
function draw(d){if(!chosen)return;const e=chosen;detail.replaceChildren();const hero=node("div","","max-plugin-detail-hero");hero.append(icon(e),node("h2",e.name),node("p",e.description));const status=node("span",stateNames[d?.status||states[e.id]||"unknown"]||"Status unavailable","max-plugin-state");status.id="maxPluginState";hero.append(status);detail.append(hero);
 const card=node("div","","max-plugin-detail-card");card.append(node("h3","Connect to Max"));const hint=node("p","Connect your own account through OpenCode. Provider consent controls the access actually granted.");card.append(hint);
 const msg=node("p","","max-plugin-action-notice");msg.id="maxPluginActionNotice";msg.setAttribute("role","status");
 if(!d){card.append(node("p","Connector service not active. Reopen after the backend update."));card.append(button("Retry",()=>show(e),false))}
 else if(!d.configured){const sel=document.createElement("select");for(const c of d.choices){const opt=node("option",c.label);opt.value=c.id;sel.append(opt)}card.append(field("Requested access",sel));if(d.choices.length===1&&d.choices[0].id==="provider")card.append(node("small","This provider manages permissions in its consent screen. Max does not grant extra access."));
 let client,secret,saved,manual;
 if(d.mode==="client"){
  const candidates=Array.isArray(d.saved_clients)?d.saved_clients:[];
  if(candidates.length){saved=document.createElement("select");for(const c of candidates){const opt=node("option",c.label);opt.value=c.id;saved.append(opt)}card.append(field("Saved Google account setup",saved),node("small","Reuse the OAuth app already saved on your Mac. Google may still ask you to authorize this service."));}
  manual=node("details");manual.append(node("summary",candidates.length?"Use a different OAuth client":"Advanced: set up OAuth client"));
  client=input("OAuth client ID");secret=input("OAuth client secret","password");
  manual.append(node("p","Only needed for a first-time or different provider setup. Register this exact callback in your OAuth client."));const uri=node("code",d.redirect_uri);manual.append(uri,button("Copy redirect URL",async()=>{try{await navigator.clipboard.writeText(d.redirect_uri);say("Copied callback URL.")}catch(_){say("Select the URL above to copy it.")}},false),field("Client ID",client),field("Client secret",secret));card.append(manual);
 }
 card.append(button("Connect "+e.name,async()=>{const data={access:sel.value};if(client){if(saved&&!manual.open){data.savedClient=saved.value}else if(client.value.trim()&&secret.value.trim()){data.clientID=client.value.trim();data.clientSecret=secret.value}else{manual.open=true;say("Enter the provider client credentials, or choose a saved setup.",true);return}}const ok=await action("configure",data);if(secret)secret.value="";if(ok&&info?.status!=="connected"&&d.mode!=="public")await action("authorize")}));}
 else {const access=d.choices.find(c=>c.id===d.access);card.append(node("p",access?"Requested access: "+access.label:"Access is governed by provider authorization."));if(d.status==="connected"){const use=button("Use plugin",async()=>{if(!await window.MaxPluginCompose?.choose(e.id)){say("This plugin is not connected. Refresh its status.",true);return;}dialog.close();setTimeout(()=>$("input")?.focus(),50)});use.id="maxUsePlugin";card.append(use);card.append(button("Disconnect",async()=>{if(confirm("Disable this connector in Max?"))await action("disconnect")},false))}
 else if(d.status==="disabled"){card.append(button("Reconnect",()=>action("reconnect")))}else if(d.mode!=="public"){const sign=button("Sign in with "+e.name,()=>action("authorize"));sign.id="maxPluginSignIn";sign.hidden=d.auth?.state==="pending";card.append(sign)}else card.append(button("Reconnect",()=>action("reconnect")));
 if(d.mode!=="public"&&d.mode!=="local-oauth"){
  const settings=node("details");settings.append(node("summary","Connection settings"));
  settings.append(button("Sign out (keep setup)",async()=>{if(confirm("Sign out without deleting the saved OAuth app credentials?"))await action("sign-out")},false));
  settings.append(button("Remove saved configuration",async()=>{if(confirm("Remove the stored authorization AND saved credentials? This will require setup again."))await action("forget")},false));card.append(settings);
 }}
 if(e.docs){const a=node("a","Official setup guide ↗");a.href=e.docs;a.target="_blank";a.rel="noopener noreferrer";card.append(a)}
 const authBox=node("div","","max-plugin-auth-box");authBox.id="maxPluginAuthBox";card.append(authBox,msg);detail.append(card);if(d)refreshStatus(d)}
async function show(e){clearInterval(detailTimer);const tag=++version;chosen=e;info=null;busy=false;list.hidden=true;detail.hidden=false;label.textContent=e.name;label.classList.remove("max-plugin-title-select");label.removeAttribute("role");label.removeAttribute("aria-expanded");label.removeAttribute("tabindex");$("maxPluginBack").setAttribute("aria-label","Back to connectors");draw(null);try{const d=await api("/details?id="+encodeURIComponent(e.id));if(tag!==version)return;draw(d);detailTimer=setInterval(async()=>{if(version!==tag||busy)return;try{const d=await api("/details?id="+encodeURIComponent(e.id));if(version!==tag)return;const old=info?.status,wasConfigured=info?.configured;refreshStatus(d);if((old!==d.status||wasConfigured!==d.configured)&&!(d.auth?.state==="pending"))draw(d);render()}catch(_){}},3000)}catch(err){if(tag===version)say(err.message,true)}}
async function load(){try{const r=await fetch("/connector-directory.json?v=2",{cache:"no-store"});if(!r.ok)throw Error();rows=await r.json();render();}catch(_){notice.textContent="Could not load connector directory.";return}await refresh()}
async function refresh(){try{const d=await api("");states=Object.fromEntries(d.catalog.map(x=>[x.id,x.status]));notice.textContent="Live connection status from OpenCode";render();return}catch(_){}
if(local){try{const r=await fetch("/api/app-connectors",{cache:"no-store"}),d=await r.json();if(r.ok&&d.ok){states=Object.fromEntries(d.catalog.map(x=>[x.id,x.status]));notice.textContent="Status from OpenCode on your Mac";render();return}}catch(_){}}
try{const r=await fetch("/connector-status-snapshot.json",{cache:"no-store"});if(r.ok){const d=await r.json();states=Object.fromEntries(d.catalog.map(x=>[x.id,x.status]));notice.textContent="Last checked "+new Date(d.checkedAt).toLocaleString()+" · not live";render();return}}catch(_){}
notice.textContent="Connector directory · live status unavailable";render()}
function plugins(){tab("plugins");if(!dialog.open){dialog.showModal();view="featured";category="All";search.value="";reset();load();refreshTimer=setInterval(refresh,15000)}}
$("maxPluginBack").onclick=()=>chosen?reset():dialog.close();$("maxPluginRefresh").onclick=()=>chosen?show(chosen):refresh();search.addEventListener("input",render);dialog.addEventListener("close",()=>{clearInterval(refreshTimer);clearInterval(detailTimer);version++;tab("home")});
nav.addEventListener("click",e=>{const b=e.target.closest("[data-nav]");if(!b)return;if(b.dataset.nav==="home")home();else if(b.dataset.nav==="plugins")plugins();else if(b.dataset.nav==="screen"){if($("screenPanel").classList.contains("hidden"))$("peekTop").click();else $("closePeek").click()}});
const screen=nav.querySelector('[data-nav="screen"]'),share=document.querySelector("[data-gx-share]"),live=$("liveToggle");
function screenStatus(){const enabled=share?.getAttribute("aria-pressed")==="true",on=enabled&&live?.dataset.state==="on",connecting=enabled&&live?.dataset.state==="connecting";screen.dataset.shareState=on?"on":connecting?"connecting":"off";screen.setAttribute("aria-label",on?"Mac screen sharing active — open preview":connecting?"Connecting screen share — open preview":"Screen share inactive — open preview");screen.querySelector("span").textContent=on?"Sharing":connecting?"Connecting":"Screen"}
const mo=new MutationObserver(screenStatus);if(share)mo.observe(share,{attributes:true,attributeFilter:["aria-pressed"]});if(live)mo.observe(live,{attributes:true,attributeFilter:["data-state"]});screenStatus();tab("home");
})();