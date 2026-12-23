"""Max-only MCP connector catalog and OpenCode configuration management."""
import json, os, re, shlex, socket, subprocess, tempfile, threading, urllib.parse, ipaddress
from pathlib import Path
try: import tomllib
except ImportError: tomllib=None
class AppConnectorError(Exception): pass
ID=re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
GOOGLE_DOC="https://developers.google.com/workspace/guides/configure-mcp-servers"
CATALOG={
 "github":("GitHub","https://api.githubcopilot.com/mcp/","local-oauth","https://docs.github.com/en/copilot/how-tos/copilot-in-your-ide/customize-copilot/extend-copilot-with-tools-and-context/set-up-the-github-mcp-server"),
 "notion":("Notion","https://mcp.notion.com/mcp","oauth","https://developers.notion.com/guides/mcp/get-started-with-mcp"),
 "linear":("Linear","https://mcp.linear.app/mcp","oauth","https://linear.app/docs/mcp"),
 "atlassian":("Jira / Confluence","https://mcp.atlassian.com/v2/mcp","oauth","https://github.com/mcp/com.atlassian/atlassian-mcp-server"),
 "cloudflare":("Cloudflare","https://mcp.cloudflare.com/mcp","oauth","https://developers.cloudflare.com/agents/model-context-protocol/cloudflare/servers-for-cloudflare/"),
 "vercel":("Vercel","https://mcp.vercel.com","oauth","https://vercel.com/docs/agent-resources/vercel-mcp"),
 "figma":("Figma","https://mcp.figma.com/mcp","oauth","https://developers.figma.com/docs/figma-mcp-server/remote-server-installation/"),
 "openai-docs":("OpenAI Developer Docs","https://developers.openai.com/mcp","public","https://developers.openai.com/learn/docs-mcp"),
 "slack":("Slack","https://mcp.slack.com/mcp","client","https://docs.slack.dev/ai/slack-mcp-server/connect-to-harnesses/"),
 "asana":("Asana","https://mcp.asana.com/v2/mcp","client","https://developers.asana.com/docs/connecting-mcp-clients-to-asanas-v2-server"),
}
for key,title,host in [("gmail","Gmail","gmailmcp.googleapis.com"),("drive","Google Drive","drivemcp.googleapis.com"),("docs","Google Docs","docsmcp.googleapis.com"),("sheets","Google Sheets","sheetsmcp.googleapis.com"),("slides","Google Slides","slidesmcp.googleapis.com"),("calendar","Google Calendar","calendarmcp.googleapis.com"),("chat","Google Chat","chatmcp.googleapis.com"),("tasks","Google Tasks","tasksmcp.googleapis.com"),("people","Google Contacts","people.googleapis.com")]:
 CATALOG["google-"+key]=(title,"https://"+host+"/mcp/v1","client",GOOGLE_DOC)

# Provider-published remote MCP endpoints; no connector is enabled until chosen.
CATALOG.update({'canva': ('Canva', 'https://api.canva.com/connect/v1/mcp', 'client', 'https://www.canva.dev/docs/apps/mcp/'), 'hubspot': ('HubSpot', 'https://mcp.hubspot.com', 'client', 'https://developers.hubspot.com/docs/apps/developer-platform/build-apps/integrate-with-the-remote-hubspot-mcp-server'), 'supabase': ('Supabase', 'https://mcp.supabase.com/mcp?read_only=true', 'oauth', 'https://supabase.com/docs/guides/ai-tools/mcp'), 'neon': ('Neon', 'https://mcp.neon.tech/mcp?readonly=true', 'oauth', 'https://neon.com/docs/ai/neon-mcp-server'), 'intercom': ('Intercom', 'https://mcp.intercom.com/mcp', 'oauth', 'https://developers.intercom.com/docs/guides/mcp'), 'datadog': ('Datadog (US1)', 'https://mcp.datadoghq.com/v1/mcp', 'oauth', 'https://docs.datadoghq.com/mcp_server/setup/'), 'paypal': ('PayPal', 'https://mcp.paypal.com/http', 'oauth', 'https://developer.paypal.com/ai-tools/mcp-server/')})


# Curated locally-maintained catalog. Loaded on demand so new verified providers
# can be added without restarting the live voice service. Never fetched from
# the network, never accept connector URLs from the phone on this path.
_CATALOG_BASE=set(CATALOG)
_CATALOG_LOCK=threading.RLock()
def refresh_catalog():
 path=Path(__file__).with_name("connector_extensions.json")
 try:
  st=path.stat()
  if st.st_uid!=os.getuid() or st.st_mode & 0o022:return
  data=json.loads(path.read_text(encoding="utf-8"))
 except (OSError,ValueError):return
 if not isinstance(data,list) or len(data)>500:return
 verified={}
 for x in data:
  if not isinstance(x,dict):return
  ident=x.get("id")
  if not isinstance(ident,str) or not ID.fullmatch(ident) or ident in _CATALOG_BASE:return
  if x.get("mode") not in ("oauth","client","public"):return
  name=x.get("name");url=x.get("url");docs=x.get("docs")
  if not all(isinstance(v,str) and 0<len(v)<1500 for v in (name,url,docs)):return
  try:
   for value in (url,docs):
    u=urllib.parse.urlsplit(value)
    if u.scheme!="https" or not u.hostname or u.username or u.password or u.port not in (None,443) or u.fragment:return
    if u.hostname in ("localhost","127.0.0.1") or u.hostname.endswith(".local"):return
    try:ipaddress.ip_address(u.hostname);return
    except ValueError:pass
  except ValueError:return
  verified[ident]=(name,url,x["mode"],docs)
 with _CATALOG_LOCK:
  CATALOG.update(verified)
refresh_catalog()

class AppConnectors:
 def __init__(self,home,workspace,request,location,opencode):
  self.home=Path(home);self.workspace=Path(workspace);self.config=self.workspace/"opencode.json"
  self.request,self.location,self.opencode=request,location,opencode
  self.lock=threading.RLock()
 def _call(self,method,path,body=None):
  try:return self.request(method,self.location(path),body=body,timeout=20)
  except Exception:raise AppConnectorError("OpenCode could not complete this connector request. Check its service and provider setup.") from None
 def _server_status(self):
  rows=self._call("GET","/api/mcp").get("data",[])
  result={}
  for x in rows:
   if not isinstance(x,dict) or not isinstance(x.get("name"),str):continue
   state=x.get("status") or {};state=state.get("status") if isinstance(state,dict) else str(state)
   result[x["name"]]=state if state in ("connected","pending","disabled","failed","needs_auth") else "unknown"
  return result
 def _read_config(self):
  try:return json.loads(self.config.read_text())
  except FileNotFoundError:return {"$schema":"https://opencode.ai/config.json","mcp":{"servers":{}}}
  except Exception:raise AppConnectorError("Max OpenCode config could not be read.") from None
 def _servers(self,cfg):
  m=cfg.setdefault("mcp",{})
  if not isinstance(m,dict):raise AppConnectorError("Invalid OpenCode MCP configuration.")
  if "servers" not in m:
   if m:raise AppConnectorError("Legacy MCP configuration requires review before editing.")
   m["servers"]={}
  if not isinstance(m["servers"],dict):raise AppConnectorError("Invalid MCP server map.")
  return m["servers"]
 def _save(self,cfg):
  self.workspace.mkdir(parents=True,exist_ok=True)
  fd,temp=tempfile.mkstemp(prefix=".max-mcp-",dir=self.workspace)
  try:
   os.fchmod(fd,0o600)
   with os.fdopen(fd,"w") as f:json.dump(cfg,f,indent=2);f.write("\n")
   os.replace(temp,self.config)
  finally:
   if os.path.exists(temp):os.unlink(temp)
 @staticmethod
 def _slug(name):
  n=str(name).strip().lower()
  if not ID.fullmatch(n):raise AppConnectorError("Use a lowercase connector name with letters, numbers or hyphens.")
  return n
 @staticmethod
 def _url(url,check_dns=True):
  if not isinstance(url,str) or len(url)>2048:raise AppConnectorError("Enter a valid HTTPS MCP endpoint.")
  p=urllib.parse.urlsplit(url)
  if p.scheme!="https" or not p.hostname or p.username or p.password or p.fragment or p.query or p.port not in (None,443):
   raise AppConnectorError("Use a public HTTPS MCP endpoint without embedded credentials or query parameters.")
  if p.hostname=="localhost" or p.hostname.endswith(".local"):raise AppConnectorError("Local-network endpoints are not supported here.")
  if check_dns:
   try:
    addresses={a[4][0] for a in socket.getaddrinfo(p.hostname,443,type=socket.SOCK_STREAM)}
    if not addresses or any(not ipaddress.ip_address(a).is_global for a in addresses):raise ValueError()
   except Exception:raise AppConnectorError("The connector endpoint must resolve to a public address.") from None
  return url
 def _imports(self):
  definitions=[]
  files=[("Codex",self.home/".codex"/"config.toml","toml"),("Claude Code",self.home/".claude.json","json"),
         ("Claude MCP",self.home/".claude"/"mcp.json","json"),("Claude Desktop",self.home/"Library"/"Application Support"/"Claude"/"claude_desktop_config.json","json"),
         ("Max project Claude",self.home/"workstation"/"Ghost-Max"/".mcp.json","json")]
  for label,file,fmt in files:
   try:
    if file.stat().st_size>4*1024*1024:continue
    cfg=tomllib.loads(file.read_text()) if fmt=="toml" and tomllib else json.loads(file.read_text())
   except Exception:continue
   maps=[cfg.get("mcp_servers") or cfg.get("mcpServers") or {}]
   if file.name==".claude.json":
    projects=cfg.get("projects") or {}
    for directory in (str(self.workspace),str(self.home/"workstation"/"Ghost-Max")):
     maps.append((projects.get(directory) or {}).get("mcpServers") or {})
   for m in maps:
    if not isinstance(m,dict):continue
    for name,entry in m.items():
     if not isinstance(entry,dict):continue
     url=entry.get("url") or entry.get("serverUrl")
     mode="local-command" if not url else "remote"
     if url:
      try:self._url(url,False)
      except AppConnectorError:mode="setup-required"
      if entry.get("headers") or entry.get("http_headers") or entry.get("env_http_headers") or entry.get("bearer_token_env_var") or entry.get("oauth"):mode="setup-required"
     # No headers, env values, local commands, or OAuth credentials returned.
     definitions.append({"name":str(name)[:80],"source":label,"mode":mode,"url":url if mode=="remote" else None})
  unique={}
  for item in definitions:unique[(item["source"],item["name"])]=item
  return list(unique.values())
 @staticmethod
 def _catalog_state(server,servers,states):
  if server not in servers:return "not_connected"
  return states.get(server,"configured" if server in servers else "not_connected")
 def public_catalog(self):
  refresh_catalog()
  # Never include tokens, custom/imported servers, config paths or private account data.
  states=self._server_status()
  servers=self._servers(self._read_config())
  return {"ok":True,"catalog":[{"id":ident,"status":self._catalog_state("max-"+ident,servers,states)} for ident in CATALOG]}
 def status(self):
  refresh_catalog()
  states=self._server_status()
  cfg=self._read_config();servers=self._servers(cfg)
  catalog=[]
  for ident,(name,url,mode,docs) in CATALOG.items():
   server="max-"+ident
   state=self._catalog_state(server,servers,states)
   catalog.append({"id":ident,"server":server,"name":name,"url":url,"mode":mode,"docs":docs,"status":state})
  managed=[{"server":name,"status":states.get(name,"configured" if name in servers else "not_connected")}
           for name in sorted(set(servers)|set(states)) if name.startswith("max-")]
  existing=[{"name":name,"status":state} for name,state in sorted(states.items()) if not name.startswith("max-")]
  return {"ok":True,"catalog":catalog,"existing":existing,"managed":managed,"imports":self._imports()}
 def _github_config(self):
  binary="/opt/homebrew/bin/github-mcp-server"
  if not os.access(binary,os.X_OK):raise AppConnectorError("Install the official GitHub MCP server on this Mac first.")
  return {"type":"local","command":[binary,"stdio","--read-only","--oauth-scopes","repo,read:user"],"protocol":"legacy","timeout":{"startup":180000}}
 def _github_connect(self,servers,cfg):
  old=servers.get("max-github")
  if old and old.get("type")!="local" and old.get("url")!=CATALOG["github"][1]:raise AppConnectorError("Review the existing GitHub configuration before replacing it.")
  conf=self._github_config();servers["max-github"]=conf;self._save(cfg)
  try:self._call("PUT","/api/experimental/mcp/max-github",{"config":conf})
  except AppConnectorError:pass
  return {"ok":True,"server":"max-github","status":self._server_status().get("max-github","pending")}
 def add(self,body):
  refresh_catalog()
  with self.lock:
   custom=body.get("custom") is True;ident=self._slug(body.get("id",""))
   if custom:
    url=self._url(body.get("url"));mode="client" if body.get("clientID") else "oauth"
   else:
    if ident not in CATALOG:raise AppConnectorError("Unknown connector.")
    _,url,mode,_=CATALOG[ident]
   server="max-"+ident
   if not custom and ident=="github":
    cfg=self._read_config();return self._github_connect(self._servers(cfg),cfg)
   if len(server)>68:raise AppConnectorError("Connector name too long.")
   conf={"type":"remote","url":url}
   if mode=="public":conf["oauth"]=False
   if mode=="client":
    client=body.get("clientID");secret=body.get("clientSecret")
    if not isinstance(client,str) or not client.strip() or not isinstance(secret,str) or not secret.strip() or len(client)>2048 or len(secret)>4096:
     raise AppConnectorError("Enter the OAuth client ID and secret from the app's official setup guide.")
    oauth={"client_id":client.strip(),"client_secret":secret.strip()}
    for src,target in [("scope","scope"),("redirectURI","redirect_uri")]:
     value=body.get(src)
     if isinstance(value,str) and value.strip():
      if len(value)>2048:raise AppConnectorError("OAuth setting too long.")
      if src=="redirectURI":
       u=urllib.parse.urlsplit(value)
       if u.scheme!="http" or u.hostname not in ("127.0.0.1","localhost") or not u.port:raise AppConnectorError("Use the registered local loopback callback.")
       oauth["callback_port"]=u.port
      oauth[target]=value.strip()
    conf["oauth"]=oauth
   cfg=self._read_config();servers=self._servers(cfg);old=servers.get(server)
   if old and old.get("url")!=url:raise AppConnectorError("That connector name is already configured with a different URL.")
   self._call("PUT","/api/experimental/mcp/"+server,{"config":conf})
   servers[server]=conf;self._save(cfg)
   return {"ok":True,"server":server,"status":self._server_status().get(server,"pending")}
 def existing_action(self,server,action):
  if not isinstance(server,str) or not re.fullmatch(r"max-[a-z0-9-]{1,64}",server):raise AppConnectorError("Only connectors added from Max can be managed here.")
  with self.lock:
   cfg=self._read_config();servers=self._servers(cfg);conf=servers.get(server)
   if not conf:raise AppConnectorError("Connector is not configured.")
   if server=="max-github" and action in ("authorize","reconnect"):
    return self._github_connect(servers,cfg)
   if action=="disconnect":
    self._call("POST","/api/experimental/mcp/"+server+"/disconnect")
    conf["disabled"]=True;self._save(cfg)
   elif action=="reconnect":
    conf["disabled"]=False;self._call("PUT","/api/experimental/mcp/"+server,{"config":conf});self._save(cfg)
   elif action=="authorize":
    # OpenCode itself owns the official OAuth browser flow and token storage.
    if not os.access(self.opencode,os.X_OK):raise AppConnectorError("OpenCode CLI is not installed.")
    folder=self.workspace.parent/"connector-auth";folder.mkdir(mode=0o700,exist_ok=True)
    fd,path=tempfile.mkstemp(prefix="oauth-",suffix=".command",dir=folder)
    try:
     os.fchmod(fd,0o700)
     with os.fdopen(fd,"w") as f:f.write("#!/bin/bash\nrm -f -- "+shlex.quote(path)+"\ncd "+shlex.quote(str(self.workspace))+"\nexec "+shlex.quote(self.opencode)+" mcp auth "+shlex.quote(server)+"\n")
     subprocess.run(["/usr/bin/open","-a","Terminal",path],check=True,timeout=8,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    except Exception:
     try:os.unlink(path)
     except OSError:pass
     raise AppConnectorError("Could not open OpenCode's official authorization flow.") from None
   else:raise AppConnectorError("Unknown connector action.")
   return {"ok":True,"server":server,"status":self._server_status().get(server,"configured")}
