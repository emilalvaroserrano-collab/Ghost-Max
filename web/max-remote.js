(()=>{"use strict";
const $=id=>document.getElementById(id),open=$("maxRemoteOpen"),dlg=$("maxRemoteDialog");if(!open||!dlg)return;
open.style.cssText="display:flex;justify-content:center;align-items:center;width:100%;padding:9px;border-radius:8px;font-size:12px;color:var(--text);background:#ffffff08;border:1px solid #e8bc9b25;text-align:center";
open.textContent="Connect to phone";
const style=document.createElement("style");style.textContent=`
#maxRemoteDialog{position:fixed!important;inset:0!important;margin:auto!important;width:min(90vw,370px)!important;max-width:370px!important;max-height:calc(100vh - 32px)!important;box-sizing:border-box;padding:26px 24px!important;text-align:center!important;border-radius:24px!important;background:linear-gradient(155deg,#3b241d,#231713 62%,#2b1c22)!important;border:1px solid #e5a18255!important;box-shadow:0 24px 90px #000a,inset 0 1px 0 #ffffff0b!important;overflow:auto}
#maxRemoteDialog::backdrop{background:#090607c7;backdrop-filter:blur(7px)}
#maxRemoteDialog h3{font-size:21px!important;line-height:1.25;margin:10px 0 7px!important;letter-spacing:-.02em;color:#fff0e5;font-weight:650}
#maxRemoteDialog .max-qr-mark{width:43px;height:43px;object-fit:contain;display:block;margin:0 auto 10px;clip-path:circle(38%);transform:scale(1.18);background:transparent;filter:drop-shadow(0 0 16px #f3a46c4d)}
#maxRemoteStatus{font-size:13px!important;line-height:1.5;color:#d7b9aa;margin:0 auto 15px!important;max-width:265px}
#maxRemoteDialog .max-qr-image{display:block;width:214px;height:214px;object-fit:contain;background:#fff;border:10px solid #fff;border-radius:18px;margin:18px auto 14px;box-shadow:0 7px 25px #0005}
#maxRemoteDialog .max-qr-image[hidden]{display:none!important}
#maxRemoteLink{display:block;font-size:11px!important;color:#deb6a4!important;max-width:100%;overflow-wrap:anywhere;margin:12px auto 21px;text-decoration:none}
#maxRemoteLink[hidden]{display:none!important}
#maxRemoteDialog .max-qr-actions{display:flex;justify-content:center;align-items:center;gap:9px}
#maxRemoteCopy,#maxRemoteClose{min-height:39px;border-radius:12px!important;padding:10px 18px!important;font-size:13px!important;font-weight:600;border:1px solid #e6b39f38}
#maxRemoteCopy{background:linear-gradient(125deg,#f0a36d,#df8190)!important;color:#2e150e!important;flex:1}
#maxRemoteClose{background:#ffffff0c!important;color:#f3dbd0!important;flex:1}
#maxRemoteCopy:disabled{opacity:.5}
`;document.head.append(style);
const title=dlg.querySelector("h3");title.textContent="Connect to phone";const mark=document.createElement("img");mark.className="max-qr-mark";mark.src="/max-app-192.png";mark.alt="";mark.setAttribute("aria-hidden","true");title.before(mark);
const qr=document.createElement("img");qr.className="max-qr-image";qr.alt="Scan to open Max on your phone";qr.hidden=true;$("maxRemoteStatus").after(qr);
const actions=$("maxRemoteCopy").parentElement;actions.classList.add("max-qr-actions");$("maxRemoteCopy").textContent="Copy link";$("maxRemoteClose").textContent="Done";
let url="";open.onclick=async()=>{dlg.showModal();qr.hidden=true;qr.removeAttribute("src");$("maxRemoteStatus").textContent="Preparing your secure connection…";try{const r=await fetch("/api/max-remote",{cache:"no-store"});const d=await r.json();const u=new URL(d.url||"https://invalid.invalid");url=d.url&&u.protocol==="https:"&&!u.username&&!u.password?u.href:"";$("maxRemoteStatus").textContent=url?"Scan with your phone camera. Sign in to continue.":"No secure remote address is configured.";if(url&&typeof d.qr==="string"&&d.qr.startsWith("data:image/png;base64,")){qr.src=d.qr;qr.hidden=false}$("maxRemoteLink").hidden=!url;$("maxRemoteLink").href=url||"#";$("maxRemoteLink").textContent=url?new URL(url).hostname:"";$("maxRemoteCopy").disabled=!url}catch(e){$("maxRemoteStatus").textContent="Remote connection unavailable."}};
$("maxRemoteClose").onclick=()=>dlg.close();$("maxRemoteCopy").onclick=async()=>{if(!url)return;try{await navigator.clipboard.writeText(url);$("maxRemoteCopy").textContent="Copied!";setTimeout(()=>$("maxRemoteCopy").textContent="Copy link",1200)}catch(e){$("maxRemoteStatus").textContent="Copy the link below."}};
})();
