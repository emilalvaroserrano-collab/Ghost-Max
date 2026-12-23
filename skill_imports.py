"""User-selected Agent Skills import into the Max OpenCode workspace only."""
import json
import hashlib
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path
import threading

class SkillImportError(Exception): pass

ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
BLOCK = re.compile(r"(^\.env($|\.)|(^|[-_.])(secret|secrets|credential|credentials|token|tokens|password|private[-_]?key)([-_.]|$)|\.(pem|key|p12|pfx|sqlite|db)$)",re.I)
MAX_FILE=2*1024*1024
MAX_TOTAL=20*1024*1024
MAX_FILES=200

class SkillImports:
    def __init__(self,home,workspace,request,location):
        self.home=Path(home)
        self.root=Path(workspace)/".opencode"/"skills"
        self.request,self.location=request,location
        self.lock=threading.RLock()
        self.sources={
            "codex":("Codex / ChatGPT (local)",self.home/".codex"/"skills"),
            "claude":("Claude Code",self.home/".claude"/"skills"),
            "shared":("Shared Agent Skills",self.home/".agents"/"skills"),
            "cursor":("Cursor",self.home/".cursor"/"skills"),
            "gemini":("Gemini CLI",self.home/".gemini"/"skills"),
            "freebuff":("Freebuff",self.home/".config"/"freebuff"/"skills"),
        }

    def _catalog(self):
        try:
            data=self.request("GET",self.location("/api/skill"),timeout=8).get("data",[])
            # Never return raw skill content or absolute local paths.
            return {str(row.get("id")): str(row.get("path") or "") for row in data if isinstance(row,dict) and row.get("id")}
        except Exception:
            raise SkillImportError("OpenCode skill catalog is unavailable.") from None

    def _scan(self):
        rows={}
        for source,(label,root) in self.sources.items():
            if not root.is_dir() or root.is_symlink():continue
            for current,dirs,files in os.walk(root,followlinks=False):
                current=Path(current)
                dirs[:]=[d for d in dirs if not d.startswith(".") and not (current/d).is_symlink() and d not in ("node_modules","__pycache__")]
                if len(current.relative_to(root).parts)>=5:dirs[:]=[]
                file=current/"SKILL.md"
                if "SKILL.md" not in files or not file.is_file() or file.is_symlink():continue
                if not ID.fullmatch(current.name):continue
                rel=str(current.relative_to(root))
                key=hashlib.sha256((source+":"+rel).encode()).hexdigest()[:24]
                rows[key]=(source,label,root,current)
                dirs[:]=[] # A skill's children are supporting resources, not separate skills.
                if len(rows)>=500:return rows
        return rows

    def status(self):
        catalog=self._catalog()
        rows=[]
        for key,(source,label,base,path) in self._scan().items():
            skill=path.name
            destination=self.root/skill/"SKILL.md"
            if destination.is_file():state="imported"
            elif skill in catalog:
                try:state="available" if Path(catalog[skill]).resolve()==(path/"SKILL.md").resolve() else "name-conflict"
                except OSError:state="name-conflict"
            else:state="ready"
            rows.append({"id":key,"name":skill,"source":source,"sourceName":label,"state":state})
        # OpenCode's discovered IDs are safe enough for local user display.
        return {"ok":True,"available":sorted(catalog),"skills":sorted(rows,key=lambda x:(x["sourceName"],x["name"])),
                "sources":[{"id":key,"name":v[0]} for key,v in self.sources.items()]}

    @staticmethod
    def _manifest(content):
        try:text=content.decode("utf-8")
        except UnicodeDecodeError:raise SkillImportError("SKILL.md must be UTF-8 text.") from None
        if len(content)>MAX_FILE:raise SkillImportError("SKILL.md is too large.")
        header=re.match(r"^---\s*\r?\n(.*?)\r?\n---(?:\r?\n|$)",text,re.S)
        if not header:raise SkillImportError("SKILL.md needs Agent Skills YAML frontmatter.")
        if not re.search(r"(?m)^description:\s*\S",header.group(1)):
            raise SkillImportError("SKILL.md needs a description.")
        name=re.search(r"(?m)^name:\s*[\"']?([a-z0-9][a-z0-9-]{0,63})[\"']?\s*$",header.group(1))
        if not name:raise SkillImportError("SKILL.md needs a lowercase kebab-case name.")
        return name.group(1)

    def _destination(self,ident):
        if not ID.fullmatch(ident):raise SkillImportError("Invalid skill name.")
        self.root.mkdir(parents=True,exist_ok=True)
        if self.root.is_symlink():raise SkillImportError("Max skill destination must be a real directory.")
        dest=self.root/ident
        if dest.exists() or dest.is_symlink() or ident in self._catalog():
            raise SkillImportError("That skill is already available or its name is in use. No files were overwritten.")
        return dest

    def _register_root(self):
        # Explicit Max workspace path; avoid changing global OpenCode or other projects.
        conf=self.root.parent.parent/"opencode.json"
        try:
            cfg=json.loads(conf.read_text())
        except FileNotFoundError:
            cfg={"$schema":"https://opencode.ai/config.json"}
        except (ValueError,OSError):
            raise SkillImportError("Max OpenCode config needs review before import.") from None
        skills=cfg.setdefault("skills",{})
        if not isinstance(skills,dict):raise SkillImportError("Invalid OpenCode skills configuration.")
        paths=skills.setdefault("paths",[])
        if not isinstance(paths,list):raise SkillImportError("Invalid OpenCode skill paths.")
        root=str(self.root)
        if root in paths:return
        paths.append(root)
        fd,filename=tempfile.mkstemp(prefix=".max-skills-config-",dir=conf.parent)
        try:
            os.fchmod(fd,0o600)
            with os.fdopen(fd,"w") as f:json.dump(cfg,f,indent=2);f.write("\n")
            os.replace(filename,conf)
        finally:
            if os.path.exists(filename):os.unlink(filename)

    def _copy_bundle(self,base,source,dest):
        total=0;count=0
        stage=Path(tempfile.mkdtemp(prefix=".max-skill-",dir=self.root))
        try:
            for current,dirs,files in os.walk(source,followlinks=False):
                current=Path(current)
                if not current.resolve().is_relative_to(base.resolve()):raise SkillImportError("Skill path is outside the selected source.")
                for name in dirs:
                    child=current/name
                    if child.is_symlink() or name.startswith(".") or name in ("node_modules","__pycache__") or BLOCK.search(name):
                        raise SkillImportError("Skill includes a linked, hidden or sensitive folder; review it first.")
                rel=current.relative_to(source)
                (stage/rel).mkdir(parents=True,exist_ok=True)
                for name in files:
                    if name==".DS_Store":continue
                    file=current/name
                    if name.startswith(".") or BLOCK.search(name) or file.is_symlink():
                        raise SkillImportError("Skill includes a linked, hidden or sensitive file; review it first.")
                    st=file.stat()
                    if not stat.S_ISREG(st.st_mode) or st.st_size>MAX_FILE:
                        raise SkillImportError("Skill includes an unsupported or oversized file.")
                    total+=st.st_size;count+=1
                    if total>MAX_TOTAL or count>MAX_FILES:raise SkillImportError("Skill bundle exceeds the import limit.")
                    fd=os.open(file,os.O_RDONLY|os.O_NOFOLLOW)
                    with os.fdopen(fd,"rb") as f:
                        data=f.read(MAX_FILE+1)
                    if len(data)>MAX_FILE:raise SkillImportError("Skill file is too large.")
                    target=stage/rel/name
                    target.write_bytes(data);target.chmod(0o700 if st.st_mode&stat.S_IXUSR else 0o600)
            self._manifest((stage/"SKILL.md").read_bytes())
            if dest.exists():raise SkillImportError("A skill with this name already exists.")
            stage.rename(dest)
        finally:
            if stage.exists():shutil.rmtree(stage)

    def public_skills(self):
        """Expose discovered skill names and Max-owned skill metadata, never private paths."""
        visible=self._catalog()
        rows={}
        for ident in visible:
            if isinstance(ident,str) and 0<len(ident)<=120 and "/" not in ident and "\\" not in ident:
                rows[ident]={"name":ident,"source":"OpenCode","visible":True}
        if self.root.is_dir() and not self.root.is_symlink():
            for folder in self.root.iterdir():
                ident=folder.name
                if not ID.fullmatch(ident) or folder.is_symlink() or not folder.is_dir():continue
                manifest=folder/"SKILL.md"
                if not manifest.is_file() or manifest.is_symlink():continue
                rows[ident]={"name":ident,"source":"Max workspace","visible":ident in visible}
        return {"ok":True,"skills":sorted(rows.values(),key=lambda x:(x["source"]!="Max workspace",x["name"]))}

    def create_skill(self,body):
        if not isinstance(body,dict) or body.get("confirmed") is not True:
            raise SkillImportError("Confirm creating the skill.")
        name=body.get("name");desc=body.get("description");instructions=body.get("instructions")
        if not isinstance(name,str) or not ID.fullmatch(name):raise SkillImportError("Use a lowercase kebab-case skill name (1–64 characters).")
        if not isinstance(desc,str) or not desc.strip() or len(desc)>240 or any(ord(c)<32 for c in desc):raise SkillImportError("Enter a one-line description (up to 240 characters).")
        if not isinstance(instructions,str) or not instructions.strip() or len(instructions)>20000 or "\x00" in instructions:raise SkillImportError("Enter skill instructions (up to 20,000 characters).")
        text="---\nname: "+name+"\ndescription: "+json.dumps(desc.strip(),ensure_ascii=False)+"\n---\n\n# "+name+"\n\n"+instructions.strip()+"\n\nUse this workflow only when relevant to the user's request. Preserve Max's core safety, tool permissions, approval and Stop controls.\n"
        return self.upload(text)

    def import_one(self,key):
        with self.lock:
            found=self._scan().get(key)
            if not found:raise SkillImportError("Selected skill is not available.")
            _,_,base,source=found
            ident=source.name;dest=self._destination(ident)
            self._register_root()
            self._copy_bundle(base,source,dest)
            try:visible=ident in self._catalog()
            except SkillImportError:visible=False
            return {"ok":True,"name":ident,"visible":visible}

    def upload(self,content):
        if not isinstance(content,str) or not content.strip():raise SkillImportError("Select a SKILL.md file.")
        data=content.encode("utf-8");ident=self._manifest(data)
        with self.lock:
            dest=self._destination(ident)
            self._register_root()
            stage=Path(tempfile.mkdtemp(prefix=".max-skill-",dir=self.root))
            try:
                target=stage/"SKILL.md";target.write_bytes(data);target.chmod(0o600)
                if dest.exists():raise SkillImportError("A skill with this name already exists.")
                stage.rename(dest)
            finally:
                if stage.exists():shutil.rmtree(stage)
            try:visible=ident in self._catalog()
            except SkillImportError:visible=False
            return {"ok":True,"name":ident,"visible":visible}
