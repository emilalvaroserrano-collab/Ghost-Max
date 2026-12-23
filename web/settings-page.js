(()=>{"use strict";
const $=id=>document.getElementById(id),sidebar=$("sidebar"),scroll=sidebar?.querySelector(".sidebar-scroll"),footer=sidebar?.querySelector(".sidebar-save-footer"),page=$("settingsSheet"),main=document.querySelector("#app>.main"),app=$("app");if(!scroll||!footer||!page||!main)return;
const model=$("modelButton")?.closest(".side-section"),history=$("mobileHistory"),search=history?.querySelector(".history-search"),newChat=$("newChat"),settings=$("desktopSettings"),sheet=page.querySelector(".sheet-body");
if(!model||!history||!search||!newChat||!settings||!sheet)return;
const el=(tag,cls,txt)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(txt!=null)n.textContent=txt;return n};
const group=(title,desc)=>{const section=el("section","max-settings-category");section.append(el("h3","",title));if(desc)section.append(el("p","max-settings-desc",desc));const rows=el("div","max-settings-rows");section.append(rows);sheet.append(section);return rows};
const move=(to,ids)=>{for(const id of ids){const n=typeof id==="string"?$(id):id;if(n){n.classList.remove("max-desktop-only","desktop-side-extra");to.append(n)}}};
const integration=group("Integrations","Connect model accounts and configure OpenCode tools.");
move(integration,["modelIntegrationsButton","maxOpenCodeToolsOpen","maxSkillsOpen","scheduledTaskOpen","maxPersonalizationOpen"]);
const projects=group("Projects & developer tools","Manage your codebases, worktrees and project resources.");
move(projects,["maxProjectsOpen",scroll.querySelector(".project-section"),"maxThreadsOpen",scroll.querySelector(".sessions-section"),"maxGitOpen","maxArtifactsOpen","maxProjectToolsOpen","maxGoalOpen","maxImageOpen"]);
const activity=group("Computer & activity","Inspect current tasks, screen and local tools.");
move(activity,["sidebarStatus",scroll.querySelector('[data-gx-open="screen"]'),scroll.querySelector('[data-gx-open="activity"]'),scroll.querySelector("[data-oc-log-open]"),scroll.querySelector('[data-gx-open="clipboard"]'),scroll.querySelector('[data-gx-open="routines"]'),"peekButton"]);
const device=group("Device & remote access","Connect the phone and manage installation.");
move(device,["maxRemoteOpen",scroll.querySelector('a[href="/"]')]);
const install=()=>{const n=footer.querySelector(".max-install-menu");if(n)device.append(n)};install();document.addEventListener("DOMContentLoaded",install,{once:true});
const plugin=el("button","max-sidebar-link");plugin.type="button";plugin.id="maxSidebarPlugins";plugin.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><rect x="3" y="3" width="7" height="7" rx="2"/><rect x="14" y="3" width="7" height="7" rx="2"/><rect x="3" y="14" width="7" height="7" rx="2"/><rect x="14" y="14" width="7" height="7" rx="2"/></svg><span>Plugins</span>';
const connectors=$("maxConnectorsOpen");connectors.classList.add("max-sidebar-link");
footer.classList.remove("max-desktop-only");settings.classList.remove("max-desktop-only");settings.setAttribute("aria-controls","settingsSheet");
footer.prepend(plugin,connectors);
newChat.querySelectorAll("span").forEach(s=>s.textContent="New chat");
scroll.append(model,search,newChat,history);
scroll.querySelectorAll(".side-foot,.side-spacer").forEach(n=>n.remove());
sidebar.classList.add("max-sidebar-clean");
function relocateLate(){const n=$("maxPersonalizationOpen");if(n&&!integration.contains(n))move(integration,[n]);const a=$("maxArtifactsOpen");if(a&&!projects.contains(a))move(projects,[a]);install()}
new MutationObserver(relocateLate).observe(scroll,{childList:true,subtree:true});
document.addEventListener("DOMContentLoaded",relocateLate,{once:true});relocateLate();

page.classList.remove("mobile-sheet");page.classList.add("max-settings-page");page.setAttribute("role","region");page.removeAttribute("aria-modal");main.append(page);
const head=page.querySelector(".sheet-head"),back=$("settingsClose");back.textContent="‹";back.setAttribute("aria-label","Back to chat");head.prepend(back);
const original=sheet.querySelectorAll(".settings-group");for(const g of original)g.classList.add("max-settings-category");
function sync(){const info=window.MaxApp?.getModel?.()||{};$("settingsModelName").textContent=$("modelName").textContent;$("settingsModelMeta").textContent=$("modelMeta").textContent;$("modeText").setAttribute("aria-pressed",String(info.mode==="text"));$("modeLive").setAttribute("aria-pressed",String(info.mode==="live"));const source=$("maxVoiceSelect"),target=$("voiceSelect");if(source&&target){target.replaceChildren(...Array.from(source.options).map(o=>new Option(o.text,o.value,o.defaultSelected,o.selected)));target.disabled=source.disabled;target.value=source.value}}
function close(){page.classList.add("hidden");main.classList.remove("max-settings-open");settings.setAttribute("aria-expanded","false")}
function open(){main.classList.add("max-settings-open");page.classList.remove("hidden");settings.setAttribute("aria-expanded","true");sync();if(app.classList.contains("menu-open"))$("menuButton").click();sheet.scrollTop=0;back.focus({preventScroll:true})}
window.MaxSettingsPage={open,close,isOpen:()=>main.classList.contains("max-settings-open")};
settings.onclick=()=>window.MaxSettingsPage.isOpen()?close():open();
back.onclick=close;
plugin.onclick=()=>{close();document.querySelector('[data-nav="plugins"]')?.click()};
connectors.addEventListener("click",close);
$("settingsModel").onclick=()=>$("modelButton").click();
$("modeText").onclick=async()=>{await window.MaxApp?.setMode?.("text");sync()};
$("modeLive").onclick=async()=>{await window.MaxApp?.setMode?.("live");sync()};
$("voiceSelect").onchange=()=>{const source=$("maxVoiceSelect");source.value=$("voiceSelect").value;source.dispatchEvent(new Event("change",{bubbles:true}))};
const observer=new MutationObserver(()=>{if(window.MaxSettingsPage.isOpen())sync()});
observer.observe($("maxVoiceSelect"),{childList:true,subtree:true,attributes:true});
observer.observe($("modelName"),{childList:true,subtree:true,characterData:true});
observer.observe($("modelMeta"),{childList:true,subtree:true,characterData:true});
$("newChat").addEventListener("click",close);
history.addEventListener("click",e=>{if(e.target.closest("button"))close()});
document.querySelector('[data-nav="home"]')?.addEventListener("click",close);
document.addEventListener("keydown",e=>{if(e.key==="Escape"&&window.MaxSettingsPage.isOpen()&&!document.querySelector("dialog[open]")&&!$("modelModal").classList.contains("hidden"))return;if(e.key==="Escape"&&window.MaxSettingsPage.isOpen()&&!document.querySelector("dialog[open]"))close()});
})();
