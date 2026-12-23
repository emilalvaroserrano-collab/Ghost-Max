"""Authenticated Max catalog setup; only fixed provider MCP servers, never arbitrary commands."""
import os, pty, re, select, subprocess, threading, time, urllib.parse, struct, termios, fcntl
from app_connectors import CATALOG, AppConnectorError, refresh_catalog

GOOGLE="https://www.googleapis.com/auth/"
ACCESS={
 "google-gmail":[("read","Read only",GOOGLE+"gmail.readonly offline_access"),("partial","Read, compose and send mail",GOOGLE+"gmail.readonly "+GOOGLE+"gmail.compose offline_access"),("write","Read and modify mail",GOOGLE+"gmail.modify offline_access")],
 "google-drive":[("read","Read only",GOOGLE+"drive.readonly offline_access"),("partial","Only files authorized to this app",GOOGLE+"drive.file offline_access"),("write","Read all; edit authorized files",GOOGLE+"drive.readonly "+GOOGLE+"drive.file offline_access")],
}
FIXED_REDIRECT="http://127.0.0.1:19876/callback"
def options(ident):
 if ident in CATALOG and CATALOG[ident][2]=="public":return [("public","Public tools (no account sign-in required for discovery)","")]
 return ACCESS.get(ident,[("provider","Provider-managed consent","")])
def scope_for(ident,access):
 for k,label,scope in options(ident):
  if k==access:return scope
 raise AppConnectorError("Choose a supported permission option.")

class OAuthAttempt:
 def __init__(self,cli,workspace,server):
  self.lock=threading.RLock();self.created=time.monotonic();self.url=None;self.state="pending";self.finished=False;self.master=None;self.process=None
  master,slave=pty.openpty();self.master=master
  try:
   fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack("HHHH",40,260,0,0))
   env=os.environ.copy();env["NO_COLOR"]="1";env["TERM"]="xterm"
   self.process=subprocess.Popen([cli,"mcp","auth",server],cwd=workspace,stdin=slave,stdout=slave,stderr=slave,env=env,start_new_session=True)
  except Exception:
   os.close(master);raise
  finally:os.close(slave)
  threading.Thread(target=self._read,daemon=True).start()
 def _read(self):
  buf=""
  try:
   while time.monotonic()-self.created<300 and self.process.poll() is None:
    if not select.select([self.master],[],[],0.25)[0]:continue
    try:data=os.read(self.master,8192)
    except OSError:break
    if not data:break
    text=data.decode("utf-8","replace")
    # CLI can render escape sequences; never log or return its output.
    text=re.sub(r"\x1b\][^\x07]*(?:\x07|\x1b\\)","",text)
    text=re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]","",text)
    buf=(buf+text)[-65536:]
    for m in re.finditer(r"https://[^\s<>\x00-\x1f]+",buf):
     addr=m.group(0).rstrip(").,;]")
     try:
      u=urllib.parse.urlsplit(addr);q=urllib.parse.parse_qs(u.query)
      # Only actual OAuth authorization URLs, not docs or tokens.
      if u.scheme=="https" and u.hostname and not u.username and not u.password and q.get("state") and q.get("client_id") and q.get("redirect_uri") and not any(k in q for k in ("access_token","code","client_secret")):
       with self.lock:self.url=addr
     except ValueError:continue
   with self.lock:
    if self.state=="cancelled":pass
    else:
     try:self.process.wait(timeout=1)
     except subprocess.TimeoutExpired:
      self.state="expired" if time.monotonic()-self.created>=299 else "failed"
      self.process.terminate()
     else:self.state="finished" if self.process.returncode==0 else "failed"
  except Exception:
   with self.lock:self.state="failed"
  finally:
   with self.lock:
    self.finished=True
    try:os.close(self.master)
    except OSError:pass
    self.master=None
 def public(self):
  with self.lock:return {"state":self.state,"url":self.url if self.state=="pending" else None,"expires_in":max(0,int(300-(time.monotonic()-self.created)))}
 def complete(self,value):
  with self.lock:
   if self.finished or not self.url or not self.master:raise AppConnectorError("No pending authorization link. Start sign-in again.")
   if not isinstance(value,str) or len(value)>8192 or any(ord(c)<32 for c in value):raise AppConnectorError("Paste the complete callback URL from your browser.")
   auth=urllib.parse.urlsplit(self.url);q=urllib.parse.parse_qs(auth.query)
   actual=urllib.parse.urlsplit(value);expected=urllib.parse.urlsplit(q["redirect_uri"][0]);params=urllib.parse.parse_qs(actual.query)
   if actual.scheme!="http" or actual.hostname not in ("127.0.0.1","localhost") or actual.netloc!=expected.netloc or actual.path!=expected.path or params.get("state")!=q.get("state") or not params.get("code"):
    raise AppConnectorError("Callback does not match this sign-in attempt.")
   os.write(self.master,(value+"\n").encode())
   return self.public()
 def cancel(self):
  with self.lock:
   if self.process and self.process.poll() is None:self.process.terminate()
   self.state="cancelled"

class CatalogSetup:
 def __init__(self,manager):self.manager=manager;self.lock=threading.RLock();self.attempts={}
 def validate(self,ident):
  refresh_catalog()
  if not isinstance(ident,str) or ident not in CATALOG:raise AppConnectorError("Choose a connector from Max's catalog.")
  return "max-"+ident
 def info(self,ident):
  name=self.validate(ident)
  with self.manager.lock:
   conf=self.manager._servers(self.manager._read_config()).get(name)
   state=self.manager._server_status().get(name,"configured" if conf else "not_connected")
   scope=(conf.get("oauth") or {}).get("scope","") if conf and isinstance(conf.get("oauth"),dict) else ""
   access=next((k for k,label,s in options(ident) if scope==s),None) if conf else None
  with self.lock:
   a=self.attempts.get(ident);auth=a.public() if a else None
  # Status reflects the MCP server, not the result of a button click.
  return {"ok":True,"id":ident,"status":state,"configured":bool(conf),"mode":CATALOG[ident][2],"access":access,"choices":[{"id":k,"label":label} for k,label,s in options(ident)],"redirect_uri":FIXED_REDIRECT,"auth":auth}
 def action(self,body):
  if not isinstance(body,dict) or body.get("confirmed") is not True:raise AppConnectorError("Confirm the connector action.")
  ident=body.get("id");server=self.validate(ident);action=body.get("action")
  if action=="configure":
   if self.manager._servers(self.manager._read_config()).get(server):raise AppConnectorError("Already configured. Disconnect or sign in using the existing setup.")
   access=body.get("access",options(ident)[0][0]);scope=scope_for(ident,access);payload={"id":ident,"scope":scope}
   if CATALOG[ident][2]=="client":
    payload.update(clientID=body.get("clientID"),clientSecret=body.get("clientSecret"),redirectURI=FIXED_REDIRECT)
   self.manager.add(payload)
  elif action=="authorize":
   if not self.manager._servers(self.manager._read_config()).get(server):raise AppConnectorError("Configure the connector first.")
   if CATALOG[ident][2]=="local-oauth":self.manager.existing_action(server,"authorize")
   else:
    with self.lock:
     old=self.attempts.get(ident)
     if old and not old.finished:return self.info(ident)
     if not os.access(self.manager.opencode,os.X_OK):raise AppConnectorError("OpenCode CLI not installed.")
     self.attempts[ident]=OAuthAttempt(self.manager.opencode,self.manager.workspace,server)
  elif action=="callback":
   with self.lock:
    a=self.attempts.get(ident)
    if not a:raise AppConnectorError("No pending sign-in.")
    a.complete(body.get("callback"))
  elif action=="cancel":
   with self.lock:
    a=self.attempts.get(ident)
    if a:a.cancel()
  elif action in ("disconnect","reconnect"):
   with self.lock:
    a=self.attempts.pop(ident,None)
    if a:a.cancel()
   self.manager.existing_action(server,action)
  elif action=="forget":
   # Remove stored grant before reconfiguring or narrowing scope. User explicitly requested this.
   with self.lock:
    a=self.attempts.pop(ident,None)
    if a:a.cancel()
   if CATALOG[ident][2]=="local-oauth":raise AppConnectorError("GitHub credentials are managed in its local GitHub MCP sign-in.")
   self.manager.existing_action(server,"disconnect")
   proc=subprocess.run([self.manager.opencode,"mcp","logout",server],cwd=self.manager.workspace,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=25)
   if proc.returncode:raise AppConnectorError("OpenCode could not remove the stored authorization.")
   with self.manager.lock:
    cfg=self.manager._read_config();servers=self.manager._servers(cfg);servers.pop(server,None);self.manager._save(cfg)
  else:raise AppConnectorError("Unknown connector action.")
  return self.info(ident)
