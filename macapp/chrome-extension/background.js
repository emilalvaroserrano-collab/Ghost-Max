// Session rules are tab-local and expire on Chrome shutdown. Clean up when user closes a tab.
chrome.tabs.onRemoved.addListener(async id => {
 try {
 const entries=(await chrome.declarativeNetRequest.getSessionRules()).filter(r=>r.condition.tabIds?.length===1&&r.condition.tabIds[0]===id);
 if(entries.length)await chrome.declarativeNetRequest.updateSessionRules({removeRuleIds:entries.map(r=>r.id)});
 await chrome.storage.session.remove("maxTabPolicy:"+id);
 }catch(_){}
});

