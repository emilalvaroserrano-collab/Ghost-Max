"""Explicit IDE context sharing for registered projects only."""
import json,os,re,threading,time
from pathlib import Path
from project_tools import ProjectToolError
from memory import SECRET_RE
class ProjectIDE:
 def __init__(self,root_lookup,path):
  self.root_lookup=root_lookup;self.path=Path(path);self.lock=threading.RLock()
 def _read(self):
  try:return json.loads(self.path.read_text())
  except (OSError,ValueError):return {}
 def get(self,pid):
  self.root_lookup(pid)
  with self.lock:return self._read().get(pid)
 def save(self,pid,body):
  root=Path(self.root_lookup(pid));raw=body.get("file")
  if not isinstance(raw,str) or not raw:raise ProjectToolError("Select a file in this registered workspace.")
  file=Path(raw).resolve()
  if not file.is_relative_to(root) or not file.is_file():raise ProjectToolError("Active file is outside the selected project.")
  rel=file.relative_to(root)
  if any(part.startswith(".env") or part in (".git","node_modules") or re.search(r"(?i)(password|credential|secret|token|\.pem$|\.key$)",part) for part in rel.parts):raise ProjectToolError("Sensitive files are excluded.")
  text=body.get("selection","")
  if not isinstance(text,str) or len(text)>3000 or SECRET_RE.search(text):raise ProjectToolError("Selection is too large or looks sensitive.")
  start=body.get("startLine");end=body.get("endLine")
  if not isinstance(start,int) or not isinstance(end,int) or start<1 or end<start or end>10000000:raise ProjectToolError("Invalid IDE selection range.")
  row={"file":str(rel),"selection":text,"startLine":start,"endLine":end,"updated":time.time()}
  with self.lock:
   d=self._read();d[pid]=row;tmp=self.path.with_suffix(".tmp");fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
   with os.fdopen(fd,"w") as f:json.dump(d,f)
   os.replace(tmp,self.path)
  return row
