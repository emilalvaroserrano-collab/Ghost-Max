"use strict";
const $=id=>document.getElementById(id);
let current=-1;
const perTab=id=>"maxTabPolicy:"+id;
const status=(text)=>{$("status").textContent=text};
async function rulesFor(id) {return (await chrome.declarativeNetRequest.getSessionRules()).filter(r=>r.condition.tabIds?.length===1&&r.condition.tabIds[0]===id)}
async function getActive(){const [tab]=await chrome.tabs.query({active:true,currentWindow:true});if(!tab||typeof tab.id!=="number")throw Error("No selected tab available.");return tab}
async function selectedPolicy(){
 const rows=await rulesFor(current), state=(await chrome.storage.session.get(perTab(current)))[perTab(current)];
 if(!rows.length||!state||state.ids?.length!==rows.length||!state.ids.every(id=>rows.some(r=>r.id===id)))return null;
 return state.policy;
}
async function refresh() {
 const tab=await getActive();current=tab.id;
 const p=await selectedPolicy();
 $('go').disabled=!p;$('stop').disabled=!p;
 status(p?"Protected tab · approved HTTPS network navigations only.":"This tab is not protected.");
}
async function clear() {
 const tab=await getActive();const rs=await rulesFor(tab.id);
 await chrome.declarativeNetRequest.updateSessionRules({removeRuleIds:rs.map(r=>r.id)});
 await chrome.storage.session.remove(perTab(tab.id));await refresh();
}
$('protect').addEventListener('click',async ()=>{
 $('protect').disabled=true;
 try{
 const tab=await getActive(), policy={allowed:MaxTabPolicy.parse($('allowed').value),blocked:MaxTabPolicy.parse($('blocked').value)};
 if(!policy.allowed.length)throw Error("Add an allowed HTTPS hostname first.");
 if(!MaxTabPolicy.allows(tab.url||"",policy))throw Error("The current tab is not an approved HTTPS site. Open the intended site yourself first.");
 const old=await rulesFor(tab.id);const occupied=new Set((await chrome.declarativeNetRequest.getSessionRules()).map(r=>r.id));
 let next=1;const allocate=()=>{while(occupied.has(next))next++;occupied.add(next);return next++};
 const addRules=MaxTabPolicy.ruleSet(policy,tab.id,allocate);
 // Verify each regex is supported by this actual Chrome before changing rules.
 for(const rule of addRules){
   const result=await chrome.declarativeNetRequest.isRegexSupported({regex:rule.condition.regexFilter,isCaseSensitive:false});
   if(!result.isSupported)throw Error("Browser cannot install the requested policy. Previous policy unchanged.");
 }
 const active=await getActive();if(active.id!==tab.id||!MaxTabPolicy.allows(active.url||"",policy))throw Error("Active site changed. Choose the intended tab again.");
 await chrome.declarativeNetRequest.updateSessionRules({removeRuleIds:old.map(r=>r.id),addRules});
 await chrome.storage.session.set({[perTab(tab.id)]:{policy,ids:addRules.map(r=>r.id)}});
 await chrome.storage.local.set({allowed:policy.allowed,blocked:policy.blocked});
 await refresh();
 }catch(e){status(e.message||"Could not activate protection.")}finally{$('protect').disabled=false}
});
$('stop').addEventListener('click',async()=>{try{await clear()}catch(e){status(e.message)}});
$('go').addEventListener('click',async()=>{
 try{
 const tab=await getActive();if(tab.id!==current)throw Error("Selected tab changed. Reopen the extension.");
 const p=await selectedPolicy();if(!p)throw Error("Activate protection first.");
 const raw=$('url').value.trim();const u=raw.includes("://")?raw:"https://"+raw;
 if(!MaxTabPolicy.allows(u,p))throw Error("Navigation blocked by active policy.");
 // User pressed Go, and the actual browser rules are installed.
 await chrome.tabs.update(tab.id,{url:u});status("Navigation requested; redirects remain subject to the tab's rules.");
 }catch(e){status(e.message)}
});
(async()=>{try{const d=await chrome.storage.local.get(["allowed","blocked"]);$('allowed').value=(d.allowed||[]).join("\n");$('blocked').value=(d.blocked||[]).join("\n");await refresh()}catch(e){status(e.message)}})();

