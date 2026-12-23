(()=>{"use strict";const $=id=>document.getElementById(id),sidebar=$("sidebar"),app=$("app");if(!sidebar||!app)return;
const palette=document.createElement("dialog");palette.id="maxCommandPalette";palette.className="max-command-palette";palette.setAttribute("aria-label","Command menu");
const header=document.createElement("div");header.className="max-command-head";const input=document.createElement("input");input.type="search";input.placeholder="Search commands…";input.setAttribute("aria-label","Search commands");input.autocomplete="off";const esc=document.createElement("kbd");esc.textContent="Esc";header.append(input,esc);const list=document.createElement("div");list.className="max-command-list";list.setAttribute("role","listbox");palette.append(header,list);document.body.append(palette);
const mq=matchMedia("(min-width:761px) and (hover:hover)");
function expand(){if(mq.matches&&app.classList.contains("desktop-sidebar-collapsed"))$("desktopSidebarToggle")?.click();if(!mq.matches&&!app.classList.contains("menu-open"))$("menuButton")?.click();}
function settings(){expand();if(mq.matches&&!sidebar.classList.contains("desktop-settings-open"))$("desktopSettings")?.click();if(!mq.matches)$("maxOpenCodeToolsOpen")?.scrollIntoView({block:"nearest"});}
function searchThreads(){expand();if(mq.matches&&sidebar.classList.contains("desktop-settings-open"))$("desktopSettings")?.click();setTimeout(()=>{$("mobileHistorySearch")?.scrollIntoView({block:"nearest"});$("mobileHistorySearch")?.focus()},80)}
const click=(id,needsSettings=false)=>()=>{if(needsSettings)settings();$(id)?.click()};
const commands=[
 {title:"Remote connection",sub:"Protected mobile URL",action:click("maxRemoteOpen",true)},
 {title:"Project threads",sub:"Browse and fork real project sessions",action:()=>{expand();$("maxThreadsOpen")?.click()}},
 {title:"Generate image",sub:"Gemini image artifact",action:()=>{expand();$("maxImageOpen")?.click()}},
 {title:"Projects",sub:"Open registered codebases",action:()=>{expand();$("maxProjectsOpen")?.click()}},
 {title:"Git and Worktrees",sub:"Real Git status, diffs and worktrees",action:()=>{expand();$("maxGitOpen")?.click()}},
 {title:"Artifacts and editor",sub:"Edit selected project text files",action:()=>{expand();$("maxArtifactsOpen")?.click()}},
 {title:"Terminal and PR feedback",sub:"Local project commands and review feedback",action:()=>{expand();$("maxProjectToolsOpen")?.click()}},
 {title:"Project goal",sub:"Edit the project operator goal",action:()=>{expand();$("maxGoalOpen")?.click()}},
 {title:"Personalization",sub:"Personality, themes, fonts and pets",action:click("maxPersonalizationOpen",true)},
 {title:"New thread",sub:"Start a new Max conversation",action:click("newChat")},
 {title:"Search threads",sub:"Find real conversations · Cmd/Ctrl+G",action:searchThreads},
 {title:"Settings",sub:"Open Max settings · Cmd+,",action:settings},
 {title:"OpenCode Tools",sub:"Status, models, skills and MCP configuration",action:click("maxOpenCodeToolsOpen",true)},
 {title:"Model Integrations",sub:"ChatGPT, Claude and operator models",action:click("modelIntegrationsButton",true)},
 {title:"Skills Import",sub:"Compatible local Agent Skills",action:click("maxSkillsOpen",true)},
 {title:"App Connectors",sub:"Connect official MCP apps",action:click("maxConnectorsOpen",true)},
 {title:"Scheduled Tasks",sub:"New task, templates and run controls",action:()=>{expand();$("scheduledTaskOpen")?.click()}},
 {title:"Choose operator model",sub:"Independent OpenCode model selection",action:click("modelButton")},
 {title:"Live screen",sub:"Inspect the Mac screen",action:click("peekTop")},
];
let index=0,filtered=[];
function render(){const q=input.value.trim().toLowerCase();filtered=commands.filter(c=>(c.title+" "+c.sub).toLowerCase().includes(q));index=Math.min(index,Math.max(0,filtered.length-1));list.replaceChildren();for(const [i,c] of filtered.entries()){const b=document.createElement("button");b.type="button";b.className="max-command-row"+(i===index?" active":"");b.setAttribute("role","option");b.setAttribute("aria-selected",String(i===index));const name=document.createElement("strong");name.textContent=c.title;const sub=document.createElement("small");sub.textContent=c.sub;b.append(name,sub);b.addEventListener("click",()=>invoke(i));list.append(b)}if(!filtered.length){const empty=document.createElement("div");empty.className="max-command-empty";empty.textContent="No matching commands.";list.append(empty)}}
function invoke(i){const c=filtered[i];if(!c)return;palette.close();c.action()}
function show(){if(!mq.matches)return;if(palette.open){palette.close();return}input.value="";index=0;render();palette.showModal();input.focus()}
input.addEventListener("input",()=>{index=0;render()});palette.addEventListener("keydown",e=>{if(e.key==="ArrowDown"||e.key==="ArrowUp"){e.preventDefault();index=Math.max(0,Math.min(filtered.length-1,index+(e.key==="ArrowDown"?1:-1)));render();list.children[index]?.scrollIntoView({block:"nearest"})}else if(e.key==="Enter"){e.preventDefault();invoke(index)}});
document.addEventListener("keydown",e=>{if(palette.open&&e.key==="Escape"){e.preventDefault();e.stopImmediatePropagation();palette.close();return}if(!mq.matches||!(e.metaKey||e.ctrlKey)||e.altKey)return;const k=e.key.toLowerCase();if(k==="k"||(k==="p"&&e.shiftKey)){e.preventDefault();e.stopImmediatePropagation();show()}else if(k==="g"){e.preventDefault();e.stopImmediatePropagation();searchThreads()}else if(k===","){e.preventDefault();e.stopImmediatePropagation();settings()}},true);
const top=document.querySelector(".topbar-actions");if(top){const b=document.createElement("button");b.className="icon-button max-desktop-only max-command-trigger";b.id="maxCommandTrigger";b.type="button";b.title="Command menu (⌘K)";b.setAttribute("aria-label","Command menu");b.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M8 8V5a3 3 0 1 0-3 3h14a3 3 0 1 0-3-3v14a3 3 0 1 0 3-3H5a3 3 0 1 0 3 3z"/></svg>';top.prepend(b);b.addEventListener("click",show)}
const route=new URLSearchParams(location.search).get("view");
if(route&&["settings","skills","connectors","new-thread","remote"].includes(route))setTimeout(()=>{if(route==="settings")settings();else if(route==="skills")click("maxSkillsOpen",true)();else if(route==="connectors")click("maxConnectorsOpen",true)();else if(route==="remote"){settings();$("maxRemoteOpen")?.click()}else if(route==="new-thread")click("newChat")()},600);
})();