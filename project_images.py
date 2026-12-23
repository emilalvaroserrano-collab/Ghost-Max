"""Project-private image generation via the user's configured Gemini API."""
import base64,json,os,re,threading,time,uuid,urllib.request,urllib.error
from pathlib import Path
class ImageError(Exception):pass
MODELS=["gemini-2.5-flash-image","gemini-3.1-flash-lite-image","gemini-3.1-flash-image","gemini-3-pro-image"]
class ProjectImages:
 def __init__(self,root_lookup,key_fn,folder):
  self.root_lookup=root_lookup;self.key_fn=key_fn;self.folder=Path(folder);self.lock=threading.RLock();self.jobs={}
 def _dir(self,pid):
  self.root_lookup(pid)
  if not re.fullmatch(r"[a-z0-9-]{1,64}",pid):raise ImageError("Invalid project.")
  p=self.folder/pid;p.mkdir(parents=True,exist_ok=True,mode=0o700);return p
 def status(self,pid):
  p=self._dir(pid);images=[]
  for file in sorted(p.glob("*.json"),key=lambda x:x.stat().st_mtime,reverse=True)[:50]:
   try:
    d=json.loads(file.read_text())
    if re.fullmatch(r"[0-9a-f]{32}",str(d.get("id",""))):images.append(d)
   except Exception:pass
  with self.lock:jobs=[{k:v for k,v in j.items() if k!="project_id"} for j in self.jobs.values() if j["project_id"]==pid][-15:]
  return {"ok":True,"configured":bool(self.key_fn()),"models":MODELS,"images":images,"jobs":jobs}
 def start(self,pid,model,prompt,confirmed=False):
  self._dir(pid);key=self.key_fn()
  if not key:raise ImageError("Configure a Gemini API key first.")
  if confirmed is not True:raise ImageError("Confirm the provider generation request first.")
  if model not in MODELS:raise ImageError("Choose a supported image model.")
  if not isinstance(prompt,str) or not prompt.strip() or len(prompt)>3000:raise ImageError("Enter an image prompt up to 3000 characters.")
  with self.lock:
   if any(x["project_id"]==pid and x["status"]=="running" for x in self.jobs.values()):raise ImageError("Wait for the current image job.")
   ident=uuid.uuid4().hex;j={"id":ident,"project_id":pid,"model":model,"status":"running","created":time.time()}
   self.jobs[ident]=j
   for old in list(self.jobs)[:-40]:
    if self.jobs[old]["status"]!="running":self.jobs.pop(old,None)
  threading.Thread(target=self._run,args=(j,key,prompt),daemon=True).start()
  return {"ok":True,"job":{"id":ident,"status":"running"}}
 def _run(self,j,key,prompt):
  try:
   request=urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models/"+j["model"]+":generateContent",
    data=json.dumps({"contents":[{"parts":[{"text":prompt}]}],"generationConfig":{"responseModalities":["TEXT","IMAGE"]}}).encode(),
    headers={"x-goog-api-key":key,"Content-Type":"application/json"},method="POST")
   with urllib.request.urlopen(request,timeout=120) as f:data=json.loads(f.read(30*1024*1024))
   image=None;mime=None
   for c in data.get("candidates",[]):
    for part in (c.get("content") or {}).get("parts",[]):
     inline=part.get("inlineData") or part.get("inline_data")
     if inline and inline.get("data"):image=base64.b64decode(inline["data"],validate=True);mime=inline.get("mimeType") or inline.get("mime_type");break
    if image:break
   if not image or len(image)>15*1024*1024:raise ImageError("Provider returned no supported image.")
   if image.startswith(b"\x89PNG\r\n\x1a\n"):ext,mime="png","image/png"
   elif image.startswith(b"\xff\xd8\xff"):ext,mime="jpg","image/jpeg"
   elif image[:4]==b"RIFF" and image[8:12]==b"WEBP":ext,mime="webp","image/webp"
   else:raise ImageError("Provider returned an unsupported image format.")
   folder=self._dir(j["project_id"]);ident=j["id"];path=folder/(ident+"."+ext)
   fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
   with os.fdopen(fd,"wb") as f:f.write(image)
   meta={"id":ident,"name":"Max image "+ident[:8],"model":j["model"],"mime":mime,"ext":ext,"size":len(image),"created":j["created"]}
   fd=os.open(folder/(ident+".json"),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
   with os.fdopen(fd,"w") as f:json.dump(meta,f)
   with self.lock:j["status"]="completed"
  except urllib.error.HTTPError as e:
   with self.lock:j["status"]="failed";j["error"]="Gemini image request failed (HTTP %d). Check model access and quota."%e.code
  except ImageError as e:
   with self.lock:j["status"]="failed";j["error"]=str(e)
  except Exception:
   with self.lock:j["status"]="failed";j["error"]="Image generation failed or timed out. No automatic retry."
 def file(self,pid,ident):
  if not isinstance(ident,str) or not re.fullmatch(r"[0-9a-f]{32}",ident):raise ImageError("Invalid image.")
  p=self._dir(pid);meta=p/(ident+".json")
  try:
   d=json.loads(meta.read_text());ext=d["ext"];mime=d["mime"]
   if ext not in ("png","jpg","webp") or mime not in ("image/png","image/jpeg","image/webp"):raise ValueError()
   target=p/(ident+"."+ext)
   if target.is_symlink() or not target.is_file():raise ValueError()
   return target.read_bytes(),mime
  except Exception:raise ImageError("Generated image not found.") from None
