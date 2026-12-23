"""User-operated local project terminal command runner and PR feedback reader."""
import json, os, signal, subprocess, threading, time, uuid, re
from pathlib import Path
class ProjectToolError(Exception):pass
class ProjectTools:
 def __init__(self,root_lookup):
  self.root_lookup=root_lookup;self.lock=threading.RLock();self.jobs={}
 def _job(self,pid,jid):
  j=self.jobs.get(jid)
  if not j or j["project_id"]!=pid:raise ProjectToolError("Command does not belong to this project.")
  return j
 def _public(self,j):
  return {"id":j["id"],"status":j["status"],"output":j["output"],"exit_code":j["exit_code"],"started":j["started"]}
 def start(self,pid,command):
  root=self.root_lookup(pid)
  if not isinstance(command,str) or not command.strip() or len(command)>4000 or "\0" in command:raise ProjectToolError("Enter a command.")
  with self.lock:
   if any(j["project_id"]==pid and j["status"]=="running" for j in self.jobs.values()):raise ProjectToolError("Another terminal command is active in this project.")
   jid=uuid.uuid4().hex[:16]
   try:
    p=subprocess.Popen(["/bin/zsh","-c",command],cwd=root,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,start_new_session=True)
   except OSError:raise ProjectToolError("Could not launch command.") from None
   j={"id":jid,"project_id":pid,"process":p,"status":"running","output":"","exit_code":None,"started":time.time()}
   self.jobs[jid]=j
   for old in list(self.jobs)[:-30]:
    if self.jobs[old]["status"]!="running":self.jobs.pop(old,None)
   threading.Thread(target=self._collect,args=(j,),daemon=True).start()
   threading.Thread(target=self._watch,args=(j,),daemon=True).start()
   return self._public(j)
 def _collect(self,j):
  p=j["process"]
  try:
   while True:
    data=os.read(p.stdout.fileno(),4096)
    if not data:break
    with self.lock:j["output"]=(j["output"]+data.decode("utf-8","replace"))[-120000:]
  finally:
   rc=p.wait()
   with self.lock:
    j["exit_code"]=rc
    j["status"]="cancelled" if j.get("cancelled") else "completed" if rc==0 else "failed"
 def _watch(self,j):
  try:j["process"].wait(timeout=900)
  except subprocess.TimeoutExpired:self.stop(j["project_id"],j["id"])
 def status(self,pid,jid):
  with self.lock:return self._public(self._job(pid,jid))
 def stop(self,pid,jid):
  with self.lock:
   j=self._job(pid,jid);p=j["process"]
   if j["status"]=="running":
    j["cancelled"]=True
    try:os.killpg(p.pid,signal.SIGTERM)
    except ProcessLookupError:pass
    def kill_later():
     try:p.wait(timeout=3)
     except subprocess.TimeoutExpired:
      try:os.killpg(p.pid,signal.SIGKILL)
      except ProcessLookupError:pass
    threading.Thread(target=kill_later,daemon=True).start()
   return self._public(j)
 def stop_all(self):
  with self.lock:active=[(j["project_id"],j["id"]) for j in self.jobs.values() if j["status"]=="running"]
  for pid,jid in active:self.stop(pid,jid)
  return len(active)
 def pr_feedback(self,pid,number):
  root=self.root_lookup(pid)
  raw=str(number or "").strip()
  if not re.fullmatch(r"[1-9][0-9]{0,8}",raw):raise ProjectToolError("Enter the pull request number.")
  # Use the GitHub CLI's authenticated read-only PR view, scoped to this registered Git root.
  gh="/opt/homebrew/bin/gh" if os.path.isfile("/opt/homebrew/bin/gh") else "gh"
  try:
   p=subprocess.run([gh,"pr","view",raw,"--json","number,title,state,url,reviewDecision,reviews,comments"],cwd=root,capture_output=True,text=True,timeout=25)
   if p.returncode:raise ProjectToolError("GitHub PR not available in this registered repository. Sign in with gh first.")
   x=json.loads(p.stdout)
   def rows(items):
    return [{"author":(t.get("author") or {}).get("login"),"body":str(t.get("body") or "")[:4000],"state":t.get("state"),"submittedAt":t.get("submittedAt") or t.get("createdAt")} for t in (items or [])[:30]]
   return {"number":x.get("number"),"title":x.get("title"),"state":x.get("state"),"url":x.get("url"),"reviewDecision":x.get("reviewDecision"),"reviews":rows(x.get("reviews")),"comments":rows(x.get("comments"))}
  except ProjectToolError:raise
  except Exception:raise ProjectToolError("Could not read pull request feedback.") from None

class ProjectGoals:
 def __init__(self,path):
  self.path=path;self.lock=threading.RLock()
 def _read(self):
  try:
   with open(self.path) as f:return json.load(f)
  except (FileNotFoundError,ValueError):return {}
 def get(self,pid):
  with self.lock:return str(self._read().get(pid,""))[:800]
 def save(self,pid,goal):
  if not isinstance(goal,str) or len(goal)>800:raise ProjectToolError("Goal must be at most 800 characters.")
  with self.lock:
   d=self._read();d[pid]=goal.strip();tmp=self.path+".tmp"
   fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
   with os.fdopen(fd,"w") as f:json.dump(d,f)
   os.replace(tmp,self.path)
   return d[pid]


class MaxAdvancedConfig:
 def __init__(self,path):
  self.path=Path(path);self.lock=threading.RLock()
 def slash_goal(self):
  try:
   import tomllib
   return tomllib.loads(self.path.read_text()).get("features",{}).get("slash_goal") is True
  except (OSError,ValueError,TypeError):return False
 def ensure(self):
  if not self.path.exists():
   fd=os.open(self.path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
   with os.fdopen(fd,"w") as f:f.write("# Max OS advanced options\n[features]\nslash_goal = false\n")
 def save_slash_goal(self,value):
  if not isinstance(value,bool):raise ProjectToolError("Choose a boolean feature flag.")
  with self.lock:
   self.ensure()
   import tomllib
   text=self.path.read_text()
   try:tomllib.loads(text)
   except ValueError:raise ProjectToolError("Correct the TOML configuration before changing feature flags.") from None
   lines=text.splitlines();section=None;index=None;last=None
   for i,line in enumerate(lines):
    if line.strip().startswith("["):
     if section=="features" and last is None:last=i
     section=line.strip()
     section="features" if section=="[features]" else section
    elif section=="features" and re.match(r"^\s*slash_goal\s*=",line):index=i
   if section=="features" and last is None:last=len(lines)
   setting="slash_goal = "+("true" if value else "false")
   if index is not None:lines[index]=setting
   elif last is not None:lines.insert(last,setting)
   else:lines.extend(["","[features]",setting])
   new="\n".join(lines)+"\n";tomllib.loads(new)
   tmp=self.path.with_suffix(".tmp")
   fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
   with os.fdopen(fd,"w") as f:f.write(new)
   os.replace(tmp,self.path)
   return self.slash_goal()
