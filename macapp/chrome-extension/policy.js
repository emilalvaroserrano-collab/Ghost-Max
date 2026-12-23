/* Shared pure validation and session DNR rule construction. */
(function(global) {
 "use strict";
 const MAX=40;
 function domain(v) {
   const d=String(v).trim().toLowerCase();const labels=d.split(".");
   if(!/^[a-z0-9.-]{1,253}$/.test(d)||labels.length<2||
       labels.some(x=>!x.length||x.length>63||x.startsWith("-")||x.endsWith("-"))||
       !/[a-z]/.test(labels.at(-1))||
       ["localhost","local","internal","lan","home","arpa"].includes(labels.at(-1)))
     throw Error("Use a bare DNS hostname such as example.com, not a URL, IP, wildcard or port.");
   return d;
 }
 function parse(v) {
   const all=String(v).split(/[,\n]/).map(s=>s.trim()).filter(Boolean);
   if(all.length>MAX)throw Error("At most "+MAX+" domains per list.");
   return [...new Set(all.map(domain))].sort();
 }
 function matches(host,d){return host===d||host.endsWith("."+d)}
 function allows(raw,p) {
   try{
     if(!raw||String(raw).includes("\\")||/[\x00-\x1f\x7f]/.test(raw))return false;
     const u=new URL(raw);
     if(u.protocol!=="https:"||u.username||u.password||u.port)return false;
     const host=domain(u.hostname);
     return p.allowed.some(d=>matches(host,d))&&!p.blocked.some(d=>matches(host,d))
   }catch(_){return false}
 }
 function ruleSet(p,tabId,nextId) {
   if(!Number.isInteger(tabId)||tabId<0)throw Error("Select an existing Chrome tab.");
   p={allowed:parse(p.allowed.join("\n")),blocked:parse(p.blocked.join("\n"))};
   const documents=["main_frame","sub_frame"];
   const all=["main_frame","sub_frame","stylesheet","script","image","font","object","xmlhttprequest","ping","media","websocket","other"];
   const rx=(d,https)=> (https?"^https://":"^(https?|wss?)://")+"([a-zA-Z0-9-]+\\.)*"+d.replaceAll(".","\\.")+(https?"(:443)?/":"[:/]");
   const rule=(type,priority,regexFilter,resourceTypes)=>({id:nextId(),priority,action:{type},condition:{regexFilter,resourceTypes,tabIds:[tabId],isUrlFilterCaseSensitive:false}});
   return [rule("block",100,"^https?://",documents),
     ...p.allowed.map(d=>rule("allow",200,rx(d,true),documents)),
     ...p.blocked.map(d=>rule("block",300,rx(d,false),all))];
 }
 global.MaxTabPolicy={domain,parse,allows,ruleSet};
})(typeof globalThis!=="undefined"?globalThis:this);

