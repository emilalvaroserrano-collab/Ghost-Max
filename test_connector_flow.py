import tempfile, pathlib, threading, time, os, sys
from connector_auth_flow import CatalogSetup,OAuthAttempt,scope_for,AppConnectorError
assert scope_for("google-gmail","read")=="https://www.googleapis.com/auth/gmail.readonly offline_access"
try:scope_for("canva","write");raise AssertionError("invented access")
except AppConnectorError:pass
class Manager:
 def __init__(self,w):self.workspace=w;self.opencode="/bin/false";self.lock=threading.RLock();self.servers={};self.calls=[]
 def _read_config(self):return self.servers
 def _servers(self,x):return x
 def _server_status(self):return {k:"needs_auth" for k in self.servers}
 def add(self,x):self.calls.append(x);self.servers["max-"+x["id"]]={"oauth":{"scope":x["scope"]}}
with tempfile.TemporaryDirectory() as td:
 m=Manager(td);s=CatalogSetup(m)
 try:s.action({"id":"evil","action":"configure","confirmed":True});raise AssertionError("arbitrary")
 except AppConnectorError:pass
 try:s.action({"id":"google-gmail","action":"configure","confirmed":False});raise AssertionError("unconfirmed")
 except AppConnectorError:pass
 a=s.action({"id":"google-gmail","action":"configure","confirmed":True,"access":"read","clientID":"fixture-id","clientSecret":"fixture-only"})
 assert a["status"]=="needs_auth" and a["access"]=="read"
 assert "fixture" not in str(a)
 assert m.calls[0]["scope"].endswith("gmail.readonly offline_access")
 f=pathlib.Path(td)/"fake-opencode";f.write_text("#!/bin/sh\necho 'Open: https://accounts.example.com/oauth?client_id=fixture&state=abc&redirect_uri=http%3A%2F%2F127.0.0.1%3A19876%2Fcallback'\nread -r response\n[ \"$response\" = 'http://127.0.0.1:19876/callback?code=fixture&state=abc' ]\n");f.chmod(0o700)
 attempt=OAuthAttempt(str(f),td,"max-test")
 for i in range(50):
  if attempt.public()["url"]:break
  time.sleep(.05)
 assert attempt.public()["url"].startswith("https://accounts.example.com/")
 try:attempt.complete("http://127.0.0.1:19876/callback?code=fixture&state=wrong");raise AssertionError("wrong state accepted")
 except AppConnectorError:pass
 attempt.complete("http://127.0.0.1:19876/callback?code=fixture&state=abc")
 for i in range(50):
  if attempt.finished:break
  time.sleep(.05)
 assert attempt.public()["state"]=="finished",attempt.public()
 print("PASS: known connector-only configuration; read scope; explicit confirmation; no secret in status; PTY auth link; rejected invalid state; accepted matching callback")

# A forgotten connector can leave a stale disabled OpenCode entry. The UI
# must not represent this as an installed-but-unconfigured connector, and
# should allow reuse of a saved Workspace client without returning secrets.
class SavedManager(Manager):
 def _server_status(self):return {"max-google-drive":"disabled",**super()._server_status()}
 def add(self,x):
  self.calls.append(x)
  from app_connectors import CATALOG
  self.servers["max-"+x["id"]]={"url":CATALOG[x["id"]][1],"oauth":{"scope":x["scope"],"client_id":x.get("clientID"),"client_secret":x.get("clientSecret")}}
 def existing_action(self,server,action):self.calls.append((server,action))
 def _save(self,x):pass
with tempfile.TemporaryDirectory() as td:
 m=SavedManager(td); m.opencode="/usr/bin/true"; s=CatalogSetup(m)
 s.action(dict(id="google-gmail",action="configure",confirmed=True,access="read",clientID="test-client",clientSecret="test-secret"))
 d=s.info("google-drive");assert d["status"]=="not_connected" and not d["configured"]
 assert d["saved_clients"]==[{"id":"google-gmail","label":"Saved Google credentials (Gmail)"}]
 assert "test-secret" not in str(d) and "test-client" not in str(d)
 assert not s.info("canva")["saved_clients"]
 try:s.action(dict(id="canva",action="configure",confirmed=True,savedClient="google-gmail"));raise AssertionError("cross-provider reuse")
 except AppConnectorError:pass
 d=s.action(dict(id="google-drive",action="configure",confirmed=True,access="read",savedClient="google-gmail"))
 assert d["configured"] and m.servers["max-google-drive"]["oauth"]["client_secret"]=="test-secret"
 s.action(dict(id="google-drive",action="sign-out",confirmed=True));assert "max-google-drive" in m.servers
 s.action(dict(id="google-drive",action="forget",confirmed=True));assert "max-google-drive" not in m.servers
 assert s.info("google-drive")["status"]=="not_connected"
 print("PASS: saved Google credential reuse, stale disabled recovery, cross-provider isolation, sign-out retains setup")
