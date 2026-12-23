"""Private Max project registry: explicit roots, project-scoped job admission."""
import json, os, re, subprocess, tempfile, threading, uuid, time
from pathlib import Path
class ProjectError(Exception):pass
ID=re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
class Projects:
 def __init__(self,store,default_root):
  self.path=Path(store);self.default=str(Path(default_root).expanduser().resolve());self.lock=threading.RLock()
 def _read(self):
  try:
   rows=json.loads(self.path.read_text())
   if not isinstance(rows,list):raise ValueError()
  except FileNotFoundError:rows=[]
  except Exception:raise ProjectError("Project registry is unreadable.") from None
  return [{"id":"ghost-max","name":"Ghost-Max","path":self.default,"created":0}]+[r for r in rows if isinstance(r,dict) and r.get("id")!="ghost-max"]
 def _save(self,rows):
  self.path.parent.mkdir(parents=True,exist_ok=True)
  fd,tmp=tempfile.mkstemp(prefix=".max-projects-",dir=self.path.parent)
  try:
   os.fchmod(fd,0o600)
   with os.fdopen(fd,"w") as f:json.dump([r for r in rows if r["id"]!="ghost-max"],f,indent=2)
   os.replace(tmp,self.path)
  finally:
   if os.path.exists(tmp):os.unlink(tmp)
 @staticmethod
 def _git_root(path):
  try:
   p=subprocess.run(["git","-C",str(path),"rev-parse","--show-toplevel"],capture_output=True,text=True,timeout=5)
   if p.returncode or not p.stdout.strip():raise ProjectError("Select a Git repository or worktree root.")
   return str(Path(p.stdout.strip()).resolve())
  except ProjectError:raise
  except Exception:raise ProjectError("Could not identify the repository.") from None
 def list(self,local=True):
  with self.lock:rows=self._read()
  return [{"id":r["id"],"name":r["name"],**({"path":r["path"]} if local else {}),"available":os.path.isdir(r["path"])} for r in rows]
 def get(self,ident):
  if not isinstance(ident,str) or not ID.fullmatch(ident):raise ProjectError("Invalid project identifier.")
  with self.lock:
   for row in self._read():
    if row["id"]==ident:
     root=Path(row["path"])
     if not root.is_dir() or str(root.resolve())!=row["path"]:raise ProjectError("Project root is no longer available. Re-register it on the Mac.")
     return dict(row)
  raise ProjectError("Project is not registered.")
 def root(self,ident):return self.get(ident)["path"]
 def add(self,path,name=None):
  if not isinstance(path,str) or not path.strip():raise ProjectError("Choose a local project path.")
  p=Path(path.strip()).expanduser()
  if not p.is_absolute() or not p.is_dir():raise ProjectError("Enter an existing absolute project folder.")
  root=self._git_root(p)
  if Path(root)==Path.home() or Path(root).parent==Path(root):raise ProjectError("Choose a specific codebase, not your home or filesystem root.")
  with self.lock:
   rows=self._read()
   for r in rows:
    if r["path"]==root:return dict(r)
   # An explicit Add Project click authorizes exactly this repository root.
   label=str(name or Path(root).name).strip()[:80]
   ident="project-"+uuid.uuid4().hex[:16]
   r={"id":ident,"name":label or Path(root).name,"path":root,"created":time.time()}
   rows.append(r);self._save(rows);return dict(r)
 def remove(self,ident):
  if ident=="ghost-max":raise ProjectError("The default Max project cannot be removed.")
  with self.lock:
   rows=self._read();kept=[r for r in rows if r["id"]!=ident]
   if len(kept)==len(rows):raise ProjectError("Project not found.")
   self._save(kept)
 def authorize_workspace(self,path):
  raw=str(path or "").strip()
  if not raw:raise ProjectError("Workspace is required.")
  real=str(Path(raw).expanduser().resolve())
  if not os.path.isdir(real):raise ProjectError("Workspace is unavailable.")
  # Only a registered root and its descendants, checked after resolving links.
  with self.lock:
   candidates=[r for r in self._read() if real==r["path"] or real.startswith(r["path"]+os.sep)]
   if not candidates:raise ProjectError("Workspace not authorized. Add its project on the Mac first.")
   chosen=max(candidates,key=lambda r:len(r["path"]))
   if real!=chosen["path"] and ".git" in Path(real).relative_to(chosen["path"]).parts:raise ProjectError("Git metadata is not a coding workspace.")
   return real,chosen["id"]


class ForkLinks:
 def __init__(self,path):
  self.path=Path(path);self.lock=threading.RLock()
 def _read(self):
  try:return json.loads(self.path.read_text())
  except (OSError,ValueError):return {}
 def parent(self,pid,child):
  with self.lock:
   row=self._read().get(child)
   return row.get("parent") if isinstance(row,dict) and row.get("project_id")==pid else None
 def record(self,pid,child,parent):
  with self.lock:
   rows=self._read();rows[child]={"project_id":pid,"parent":parent}
   fd,tmp=tempfile.mkstemp(prefix=".max-fork-",dir=self.path.parent)
   try:
    os.fchmod(fd,0o600)
    with os.fdopen(fd,"w") as f:json.dump(rows,f)
    os.replace(tmp,self.path)
   finally:
    if os.path.exists(tmp):os.unlink(tmp)
