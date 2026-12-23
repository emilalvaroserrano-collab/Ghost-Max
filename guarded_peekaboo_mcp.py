"""Lease-scoped proxy to the official Peekaboo MCP, not the legacy Ghost mouse."""
import json, os, selectors, subprocess, sys, time, urllib.request
import peekaboo_bridge as lease_store
import control_hold
API="http://127.0.0.1:8765"
# Do not expose a second AI agent, arbitrary browser calls, filesystem image inputs,
# or persistent clipboard access through this worker. The native plugin owns input validation.
EXPOSE={"permissions","app","window","see","inspect_ui","verify_state","click","type","press","scroll","drag","set_value","select_text","action","menu","dialog","sleep"}
TARGET_MUT={"click","type","press","scroll","drag","set_value","select_text","action"}
DENIED=("max os","ghost-max","ghost operator","terminal","iterm","warp","keychain","password","script editor","system settings","automator")
class Refused(RuntimeError):pass
def api(path,body=None,timeout=3):
 req=urllib.request.Request(API+path,data=json.dumps(body).encode() if body is not None else None,headers={"Content-Type":"application/json","Origin":API})
 with urllib.request.urlopen(req,timeout=timeout) as r:return json.load(r)
def valid(job):
 data=lease_store.lease(job)
 if api("/api/safety").get("stopped") is not False:raise Refused("Max is stopped; wait for the user's explicit Resume.")
 return data
def safe_app(value):
 if not isinstance(value,str) or not value.strip() or len(value)>120 or value.casefold() in ('frontmost','all','screen','desktop') or value.startswith(('PID:','screen:')) or any(t in value.casefold() for t in DENIED):
  raise Refused("Choose an explicit, non-sensitive application by name.")
 return value
def post(msg):
 print(json.dumps(msg,ensure_ascii=False,separators=(",",":")),flush=True)
def ok_err(i,msg):
 post({"jsonrpc":"2.0","id":i,"result":{"isError":True,"content":[{"type":"text","text":str(msg)[:400]}]}})
def readonly(name,a):
 return name in ("permissions","see","inspect_ui","verify_state","sleep") or name in ("app","window","menu","dialog") and a.get("action") in ("list","inspect","status")
child=None;sel=None
def start():
 global child,sel
 # Foreground capability is available only for explicit user-directed actions.
 # Background calls never set foreground; the guard also refuses it during Take Control.
 child=subprocess.Popen(["/opt/homebrew/bin/peekaboo","mcp","serve","--transport","stdio","--allow-foreground"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,bufsize=0)
 sel=selectors.DefaultSelector();sel.register(child.stdout,selectors.EVENT_READ)
def close():
 global child,sel
 if sel:sel.close()
 if child and child.poll() is None:
  child.terminate()
  try:child.wait(timeout=1)
  except subprocess.TimeoutExpired:child.kill();child.wait()
 child=None;sel=None
def relay(msg,job=None,foreground=False):
 if child is None:raise Refused("Peekaboo connection ended; reconnect before another action.")
 child.stdin.write((json.dumps(msg,ensure_ascii=False)+"\n").encode());child.stdin.flush()
 if "id" not in msg:return None
 deadline=time.monotonic()+130;buf=b""
 while time.monotonic()<deadline:
  if job:
   try:
    valid(job)
    if foreground and control_hold.held():raise Refused("User has taken foreground control.")
   except Exception:close();raise
  if not sel.select(.25):continue
  data=os.read(child.stdout.fileno(),65536)
  if not data:close();raise Refused("Peekaboo process closed.")
  buf+=data
  if len(buf)>24*1024*1024:close();raise Refused("Peekaboo result exceeds safe size.")
  while b"\n" in buf:
   line,buf=buf.split(b"\n",1)
   if not line:continue
   resp=json.loads(line)
   if resp.get("id")==msg["id"]:return resp
 close();raise Refused("Peekaboo tool timed out. Observe the target before retrying.")
def validate(name,a,job):
 data=valid(job); snap=data.get("official_snapshot"); app=None; fg=bool(a.get("foreground")) or a.get("background") is False
 if name not in EXPOSE:raise Refused("This tool is not exposed to the computer operator.")
 if name in ("see","inspect_ui"):
  app=safe_app(a.get("app_target"))
  if not a.get("window_id"):raise Refused("List windows for the named app, then observe one exact window.")
  if a.get("path"):raise Refused("Arbitrary screenshot file paths are unavailable.")
  a["fresh"]=True;a["include_elements"]=True;a["max_elements"]=min(int(a.get("max_elements") or 700),1000)
 elif name in TARGET_MUT:
  if not snap or a.get("snapshot")!=snap.get("id"):raise Refused("Observe the exact window first; use its fresh snapshot ID.")
  if time.time()-snap.get("time",0)>45:raise Refused("Snapshot expired; observe again.")
  app=safe_app(snap.get("app"))
  if name=="type":
   if len(str(a.get("text","")))>5000:raise Refused("Type text in bounded sections.")
   if any(x in app.casefold() for x in ("textedit","pages","word","notes")):a.update(profile="linear",delay=25)
  if name=="press" and (len(a.get("keys",[]))>5 or int(a.get("count",1))>5):raise Refused("Keep key sequences small and verify.")
 elif name in ("app","window","menu","dialog","verify_state"):
  act=a.get("action")
  if name=="app" and act=="list":pass
  else:
   app=safe_app(a.get("app") or a.get("name") or a.get("bundleId"))
  if a.get("all") or a.get("force"):raise Refused("Bulk or force actions are not permitted.")
  if name=="window" and act!="list" and not a.get("window_id"):raise Refused("Exact window ID required.")
  if name=="dialog" and act not in ("list","inspect") and not a.get("window_id"):raise Refused("Exact dialog window required.")
  if name=="menu" and act not in ("list","inspect"):fg=True
  if name=="app" and act!="list":fg=True
 if control_hold.held() and not readonly(name,a):
  if fg or not app or api("/api/status").get("ghost",{}).get("frontmost","").casefold()==app.casefold():
   raise Refused("User has taken control. Only exact background work in another application is available.")
 return app,fg
def main():
 start()
 try:
  for line in sys.stdin:
   try:msg=json.loads(line)
   except Exception:continue
   mid=msg.get("id");method=msg.get("method")
   if method=="tools/list":
    resp=relay(msg)
    tools=resp.get("result",{}).get("tools",[])
    kept=[]
    for t in tools:
     if t.get("name") not in EXPOSE:continue
     schema=t.setdefault("inputSchema",{});schema.setdefault("properties",{})["job"]={"type":"string","description":"Active Max operator job lease from the task prompt."};schema.setdefault("required",[]).append("job");kept.append(t)
    resp["result"]["tools"]=kept;post(resp);continue
   if method!="tools/call":
    resp=relay(msg)
    if resp is not None:post(resp)
    continue
   params=msg.get("params") or {};name=params.get("name");a=dict(params.get("arguments") or {});job=a.pop("job",None);rec=None
   try:
    app,fg=validate(name,a,job);mut=not readonly(name,a)
    if mut:
     rec=api("/api/actions/begin",{"tool":("peekaboo_fg_" if fg else "peekaboo_bg_")+name,"args":{"app":app or "", "action":str(a.get("action") or name)},"source":"Max OpenCode Peekaboo worker"},timeout=120)
     if not rec.get("allowed"):raise Refused(rec.get("error") or "Action not approved.")
    app,fg=validate(name,a,job)
    msg["params"]["arguments"]=a
    if mut and fg:control_hold.begin_foreground()
    try:resp=relay(msg,job,fg)
    finally:
     if mut and fg:control_hold.end_foreground()
    result=resp.get("result",{});success=not result.get("isError") and "error" not in resp
    valid(job)
    if success:
     d=lease_store.lease(job);changes={"evidence":d.get("evidence",[])[-15:]+[{"kind":"official-peekaboo","tool":name,"app":app or "", "status":"result returned"}]}
     if name in ("see","inspect_ui"):
      sn=result.get("_meta",{}).get("snapshot_id")
      if sn:changes["official_snapshot"]={"id":sn,"app":app,"time":time.time()}
     elif mut:changes["official_snapshot"]=None
     lease_store.update(job,changes)
    if rec and rec.get("id"):api("/api/actions/end",{"id":rec["id"],"ok":success,"result":"Official Peekaboo response; re-observe before declaring success."},timeout=10)
    post(resp)
   except Exception as e:
    if rec and rec.get("id"):
     try:api("/api/actions/end",{"id":rec["id"],"ok":False,"error":str(e)[:200]},timeout=8)
     except Exception:pass
    ok_err(mid,e)
 finally:close()
if __name__=="__main__":main()
