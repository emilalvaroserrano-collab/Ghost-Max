"""Authenticated Max catalog setup; only fixed provider MCP servers, never arbitrary commands."""
import os, pty, re, select, subprocess, threading, time, urllib.parse, struct, termios, fcntl, hmac, http.client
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

def _loopback_target(url,expected_state,value):
 # Browsers sometimes copy a URL with surrounding whitespace, encode the full
 # address, or display localhost rather than 127.0.0.1. Keep exact state, port,
 # and callback path checks; never accept an unbound code.
 if not isinstance(value,str) or len(value)>8192:
  raise AppConnectorError("Copy the entire callback address from the browser after approving access.")
 value=value.strip().strip('"').strip("'")
 if re.match(r"(?i)^https?%3a",value):value=urllib.parse.unquote(value)
 if any(ord(c)<32 for c in value):raise AppConnectorError("Paste just the callback URL, not other text.")
 try:
  actual=urllib.parse.urlsplit(value);expected=urllib.parse.urlsplit(url)
  actual_port=actual.port;expected_port=expected.port
 except ValueError:raise AppConnectorError("The callback address is not a valid URL.") from None
 aliases={"127.0.0.1","localhost","::1"}
 if actual.hostname not in aliases:
  raise AppConnectorError("This is not the callback address. After signing in, copy the full address beginning with "+url+".")
 if actual.scheme not in ("http","https") or actual.username or actual.password or expected.hostname not in aliases or expected.scheme!="http" or not expected_port or actual_port!=expected_port or actual.path!=expected.path:
  raise AppConnectorError("This callback is from another login. Tap Restart sign-in and use the new link.")
 params=urllib.parse.parse_qs(actual.query,keep_blank_values=True)
 states=params.get("state",[])
 if len(states)!=1 or not hmac.compare_digest(states[0],expected_state):
  raise AppConnectorError("This is an older or different sign-in attempt. Tap Restart sign-in and use its new link.")
 if params.get("error"):
  raise AppConnectorError("The provider did not grant access. Approve the permissions on a new sign-in attempt.")
 if len(params.get("code",[]))!=1 or not params["code"][0]:
  raise AppConnectorError("The callback has no authorization code. Complete the provider's consent screen first.")
 # Never forward arbitrary hosts or paths. Canonicalize to the address actually
 # registered by OpenCode, preserving the provider's exact query.
 canonical=urllib.parse.urlunsplit(("http",expected.netloc,expected.path,actual.query,""))
 return expected,canonical

def _same_owner_listener(port,cli):
 try:
  scan=subprocess.run(["/usr/sbin/lsof","-nP","-a","-iTCP:"+str(port),"-sTCP:LISTEN","-Fp"],capture_output=True,text=True,timeout=3)
  pids=[line[1:] for line in scan.stdout.splitlines() if line.startswith("p") and line[1:].isdigit()]
  for pid in pids:
   p=subprocess.run(["/bin/ps","-p",pid,"-o","uid=","-o","comm="],capture_output=True,text=True,timeout=3)
   fields=p.stdout.strip().split(None,1)
   if len(fields)==2 and fields[0]==str(os.getuid()) and os.path.realpath(fields[1])==os.path.realpath(cli):return True
 except (OSError,subprocess.TimeoutExpired):pass
 return False

def _send_local_callback(expected,canonical,cli):
 if not _same_owner_listener(expected.port,cli):return False
 target=urllib.parse.urlsplit(canonical)
 conn=http.client.HTTPConnection(expected.hostname,expected.port,timeout=6)
 try:
  conn.request("GET",target.path+"?"+target.query,headers={"Cache-Control":"no-store"})
  response=conn.getresponse()
  if 200<=response.status<400:return True
  raise AppConnectorError("OpenCode rejected this callback. Restart sign-in and approve access again.")
 except (OSError,http.client.HTTPException):
  # Avoid replaying a code if a request may already have reached the listener.
  raise AppConnectorError("Could not confirm callback delivery. Restart sign-in and use the new link.") from None
 finally:conn.close()

class OAuthAttempt:
 def __init__(self,cli,workspace,server):
  self.lock=threading.RLock();self.created=time.monotonic();self.url=None;self.state="pending";self.finished=False;self.master=None;self.process=None;self.cli=cli;self.submitted=False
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
     if m.end()==len(buf):continue # wait for line termination, not a partial URL
     addr=m.group(0).rstrip(").,;]")
     try:
      u=urllib.parse.urlsplit(addr);q=urllib.parse.parse_qs(u.query)
      if u.scheme=="https" and u.hostname and not u.username and not u.password and q.get("state") and q.get("client_id") and q.get("redirect_uri") and not any(k in q for k in ("access_token","code","client_secret")):
       dest=urllib.parse.urlsplit(q["redirect_uri"][0])
       if dest.scheme=="http" and dest.hostname in ("localhost","127.0.0.1","::1") and dest.port and not dest.username and not dest.password:
        with self.lock:
         if not self.submitted:self.url=addr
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
  with self.lock:return {"state":self.state,"url":self.url if self.state=="pending" else None,"expires_in":max(0,int(300-(time.monotonic()-self.created))),"submitted":self.submitted}
 def complete(self,value):
  with self.lock:
   if self.finished or not self.url or not self.master:raise AppConnectorError("No pending sign-in. Tap Restart sign-in.")
   if self.submitted:raise AppConnectorError("Already checking this sign-in. Wait for the connection status.")
   q=urllib.parse.parse_qs(urllib.parse.urlsplit(self.url).query)
   expected,canonical=_loopback_target(q["redirect_uri"][0],q["state"][0],value)
   # OpenCode's actual localhost callback is reachable from Max, even when the
   # phone cannot reach it. Forward only to the same user's verified CLI listener.
   if not _send_local_callback(expected,canonical,self.cli):
    os.write(self.master,(canonical+"\n").encode())
   self.submitted=True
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
 def _saved_clients(self,ident,servers):
  # Credentials stay server-side; reuse only within the Google Workspace family.
  if not ident.startswith("google-") or CATALOG[ident][2]!="client":return []
  result=[];seen=set()
  for key,conf in servers.items():
   if not key.startswith("max-google-") or key[4:] not in CATALOG or key=="max-"+ident:continue
   if conf.get("url")!=CATALOG[key[4:]][1]:continue
   oauth=conf.get("oauth") or {}
   if not isinstance(oauth,dict):continue
   cid=oauth.get("client_id");secret=oauth.get("client_secret")
   if not isinstance(cid,str) or not cid or not isinstance(secret,str) or not secret:continue
   fingerprint=(cid,secret)
   if fingerprint in seen:continue
   seen.add(fingerprint);result.append({"id":key[4:],"label":"Saved Google credentials ("+CATALOG[key[4:]][0]+")"})
  return result
 def info(self,ident):
  name=self.validate(ident)
  with self.manager.lock:
   servers=self.manager._servers(self.manager._read_config())
   conf=servers.get(name)
   state=self.manager._server_status().get(name,"configured" if conf else "not_connected")
   if not conf:state="not_connected"
   saved_clients=self._saved_clients(ident,servers)
   scope=(conf.get("oauth") or {}).get("scope","") if conf and isinstance(conf.get("oauth"),dict) else ""
   access=next((k for k,label,s in options(ident) if scope==s),None) if conf else None
  with self.lock:
   a=self.attempts.get(ident);auth=a.public() if a else None
  # Status reflects the MCP server, not the result of a button click.
  return {"ok":True,"id":ident,"status":state,"configured":bool(conf),"mode":CATALOG[ident][2],"access":access,"choices":[{"id":k,"label":label} for k,label,s in options(ident)],"redirect_uri":FIXED_REDIRECT,"auth":auth,"saved_clients":saved_clients}
 def action(self,body):
  if not isinstance(body,dict) or body.get("confirmed") is not True:raise AppConnectorError("Confirm the connector action.")
  ident=body.get("id");server=self.validate(ident);action=body.get("action")
  if action=="configure":
   if self.manager._servers(self.manager._read_config()).get(server):raise AppConnectorError("Already configured. Disconnect or sign in using the existing setup.")
   access=body.get("access",options(ident)[0][0]);scope=scope_for(ident,access);payload={"id":ident,"scope":scope}
   if CATALOG[ident][2]=="client":
    reuse=body.get("savedClient")
    if reuse:
     with self.manager.lock:
      servers=self.manager._servers(self.manager._read_config())
      if not any(x["id"]==reuse for x in self._saved_clients(ident,servers)):raise AppConnectorError("Choose a saved Google client.")
      oauth=servers["max-"+reuse]["oauth"]
      payload.update(clientID=oauth["client_id"],clientSecret=oauth["client_secret"],redirectURI=FIXED_REDIRECT)
    else:payload.update(clientID=body.get("clientID"),clientSecret=body.get("clientSecret"),redirectURI=FIXED_REDIRECT)
   self.manager.add(payload)
  elif action in ("authorize","restart"):
   if not self.manager._servers(self.manager._read_config()).get(server):raise AppConnectorError("Configure the connector first.")
   if CATALOG[ident][2]=="local-oauth":self.manager.existing_action(server,"authorize")
   else:
    with self.lock:
     old=self.attempts.get(ident)
     if old and not old.finished:
      if action=="authorize":return self.info(ident)
      old.cancel()
      try:old.process.wait(timeout=2)
      except subprocess.TimeoutExpired:raise AppConnectorError("Previous sign-in is closing. Try again in a moment.")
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
  elif action in ("forget","sign-out"):
   # Signing out keeps OAuth app credentials; explicit forget also removes setup.
   with self.lock:
    a=self.attempts.pop(ident,None)
    if a:a.cancel()
   if CATALOG[ident][2]=="local-oauth":raise AppConnectorError("GitHub credentials are managed in its local GitHub MCP sign-in.")
   self.manager.existing_action(server,"disconnect")
   proc=subprocess.run([self.manager.opencode,"mcp","logout",server],cwd=self.manager.workspace,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=25)
   if proc.returncode:raise AppConnectorError("OpenCode could not remove the stored authorization.")
   if action=="forget":
    with self.manager.lock:
     cfg=self.manager._read_config();servers=self.manager._servers(cfg);servers.pop(server,None);self.manager._save(cfg)
  else:raise AppConnectorError("Unknown connector action.")
  return self.info(ident)
