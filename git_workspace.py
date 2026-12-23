"""Max Git/worktree controls. All roots come from the authorized project registry."""
from __future__ import annotations
import os, re, subprocess, tempfile, threading
from pathlib import Path, PurePosixPath

class GitWorkspaceError(RuntimeError): pass

_SAFE_NAME=re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_REF=re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,175}$")
_LIMIT=2*1024*1024

def _sanitize(txt):
    txt=re.sub(r"(?i)(https?://)[^\s/@]+@",r"\1[redacted]@",str(txt))
    return re.sub(r"(?i)(gh[pousr]_[A-Za-z0-9_]{15,}|github_pat_[A-Za-z0-9_]{15,}|(bearer|token|password)\s*[:=]\s*[^\s,;]+)","[redacted]",txt)

class GitWorkspace:
    def __init__(self, root_lookup):
        self.root_lookup=root_lookup
        self._locks={}
        self._lock=threading.Lock()

    def _run(self,root,*args,timeout=25,check=True,write=False):
        env={k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
        env.update({"GIT_TERMINAL_PROMPT":"0","GIT_PAGER":"cat","LC_ALL":"C"})
        if not write: env["GIT_OPTIONAL_LOCKS"]="0"
        cmd=["/usr/bin/git","-C",str(root),"--literal-pathspecs","-c","core.fsmonitor=false","-c","core.pager=cat",*args]
        try:
            with tempfile.TemporaryFile() as out,tempfile.TemporaryFile() as err:
                p=subprocess.run(cmd,stdin=subprocess.DEVNULL,stdout=out,stderr=err,env=env,timeout=timeout,check=False)
                out.seek(0);err.seek(0);data=out.read(_LIMIT+1);error=err.read(16384)
        except subprocess.TimeoutExpired: raise GitWorkspaceError("Git operation timed out; refresh status before retrying.")
        except OSError as e: raise GitWorkspaceError("Git executable unavailable: "+str(e))
        if check and p.returncode: raise GitWorkspaceError(_sanitize(error.decode("utf-8","replace").strip() or "Git exited "+str(p.returncode))[:1500])
        return p.returncode,data[:_LIMIT],len(data)>_LIMIT

    def _repo(self,project_id):
        # No user-supplied filesystem fallback: unresolved IDs are denied.
        found=self.root_lookup(project_id)
        if isinstance(found,dict): found=found.get("root") or found.get("path") or found.get("workspace")
        if not isinstance(found,(str,os.PathLike)) or not os.path.isabs(found):
            raise GitWorkspaceError("Unknown or unauthorized project.")
        root=Path(found).resolve(strict=True)
        if not root.is_dir(): raise GitWorkspaceError("Authorized root does not exist.")
        code,out,_=self._run(root,"rev-parse","--show-toplevel",check=False)
        if code or Path(os.fsdecode(out).strip()).resolve()!=root: raise GitWorkspaceError("Authorized root must be the Git repository root.")
        return root

    def _mutex(self,root):
        with self._lock:return self._locks.setdefault(str(root),threading.RLock())

    def _name(self,v):
        if not isinstance(v,str) or not _SAFE_NAME.fullmatch(v) or v in (".","..","main"): raise GitWorkspaceError("Invalid worktree name.")
        return v

    def _ref(self,root,v,what="branch"):
        if not isinstance(v,str) or not _REF.fullmatch(v) or ".." in v or "//" in v:
            raise GitWorkspaceError("Invalid "+what+".")
        if what=="branch":
            if self._run(root,"check-ref-format","--branch",v,check=False)[0]:
                raise GitWorkspaceError("Invalid branch name.")
        return v

    def _base(self,root,create=False):
        dotgit=root/".git"
        if not dotgit.is_dir() or dotgit.is_symlink() or dotgit.resolve()!=dotgit:
            raise GitWorkspaceError("Managed worktrees require a regular .git directory in the authorized project root.")
        base=dotgit/"max-workspaces"
        if base.exists() and (not base.is_dir() or base.is_symlink() or base.resolve()!=base):
            raise GitWorkspaceError("Unsafe worktree storage path.")
        if create: base.mkdir(mode=0o700,exist_ok=True)
        return base

    def _raw_worktrees(self,root):
        _,raw,trunc=self._run(root,"worktree","list","--porcelain","-z")
        if trunc:raise GitWorkspaceError("Worktree metadata exceeded safe limit.")
        rows=[];row={}
        for tok in raw.split(b"\0"):
            if not tok:
                if row:rows.append(row);row={}
                continue
            key,_,val=os.fsdecode(tok).partition(" ")
            if key=="worktree" and row:rows.append(row);row={}
            row[key]=val if val else True
        if row:rows.append(row)
        return rows

    def worktrees(self,project_id):
        root=self._repo(project_id)
        try:base=self._base(root)
        except GitWorkspaceError:base=None
        rows=[];omitted=0
        for row in self._raw_worktrees(root):
            path=Path(str(row.get("worktree",""))).resolve()
            managed=base is not None and path.parent==base and _SAFE_NAME.fullmatch(path.name) is not None
            if path!=root and not managed:omitted+=1;continue
            rows.append({"name":path.name if managed else None,"path":str(path),"branch":str(row.get("branch","")).removeprefix("refs/heads/") or None,"head":row.get("HEAD"),"detached":bool(row.get("detached")),"locked":bool(row.get("locked")),"managed":managed,"main":path==root})
        return {"ok":True,"worktrees":rows,"omitted":omitted}

    def _target(self,root,worktree):
        if worktree in (None,"","main"):return root
        name=self._name(worktree);base=self._base(root);path=base/name
        if not path.is_dir() or path.is_symlink() or path.resolve()!=path:raise GitWorkspaceError("Unknown managed worktree.")
        registered=any(Path(str(row.get("worktree",""))).resolve()==path for row in self._raw_worktrees(root))
        if not registered:raise GitWorkspaceError("Unregistered worktree.")
        _,out,_=self._run(path,"rev-parse","--show-toplevel")
        if Path(os.fsdecode(out).strip()).resolve()!=path:raise GitWorkspaceError("Invalid worktree root.")
        return path

    def _path(self,value):
        if not isinstance(value,str) or not value or "\0" in value or "\\" in value or value.startswith(("/",":","-")):
            raise GitWorkspaceError("Expected an explicit repository-relative file path.")
        parts=value.split("/")
        if any(p in ("",".","..",".git") or p.casefold()==".git" for p in parts):
            raise GitWorkspaceError("Path is outside repository scope or targets metadata.")
        return value

    def _status(self,target):
        _,raw,trunc=self._run(target,"status","--porcelain=v1","-z","--untracked-files=all")
        if trunc:raise GitWorkspaceError("Status exceeded safe output limit.")
        tokens=raw.split(b"\0");rows=[];i=0
        while i<len(tokens) and tokens[i]:
            tok=os.fsdecode(tokens[i]);i+=1
            xy=tok[:2];path=tok[3:];orig=None
            if ("R" in xy or "C" in xy) and i<len(tokens):orig=os.fsdecode(tokens[i]);i+=1
            rows.append({"path":path,"status":xy,"index":xy[0],"worktree":xy[1],"staged":xy[0] not in (" ","?","!"),"unstaged":xy[1]!=" ","untracked":xy=="??","original_path":orig})
        def txt(*args):return os.fsdecode(self._run(target,*args,check=False)[1]).strip()
        branch=txt("symbolic-ref","--quiet","--short","HEAD") or None
        head=txt("rev-parse","--verify","HEAD") or None
        upstream=txt("rev-parse","--abbrev-ref","--symbolic-full-name","@{upstream}") or None
        ahead=behind=0
        if upstream:
            try:ahead,behind=map(int,txt("rev-list","--left-right","--count","HEAD...@{upstream}").split())
            except (ValueError,TypeError):pass
        remotes=txt("remote").splitlines()
        return {"ok":True,"path":str(target),"branch":branch,"head":head,"upstream":upstream,"ahead":ahead,"behind":behind,"files":rows,"clean":not rows,"remotes":remotes}

    def status(self,project_id,worktree=None):
        root=self._repo(project_id)
        with self._mutex(root):return self._status(self._target(root,worktree))

    def diff(self,project_id,path=None,staged=False,worktree=None):
        root=self._repo(project_id)
        with self._mutex(root):
            target=self._target(root,worktree)
            args=["diff","--no-ext-diff","--no-textconv","--no-color","--ignore-submodules=all"]
            if staged is True:args.append("--cached")
            if path is not None:
                path=self._path(path);args.extend(["--",path])
            code,data,truncated=self._run(target,*args)
            # A normal git diff does not display untracked files. Read only the explicit regular file,
            # and never follow a symlink or traverse an untrusted intermediate directory.
            if not data and path is not None and not staged:
                row=next((f for f in self._status(target)["files"] if f["path"]==path and f["untracked"]),None)
                if row:
                    p=target/path
                    if p.is_file() and not p.is_symlink() and p.resolve()==p:
                        with open(p,"rb") as f:b=f.read(_LIMIT+1)
                        if b"\0" not in b:
                            txt=b[:_LIMIT].decode("utf-8","replace")
                            data=("--- /dev/null\n+++ b/"+path+"\n"+"".join("+"+l+"\n" for l in txt.splitlines())).encode("utf-8")[:_LIMIT]
                            truncated=len(b)>_LIMIT
                        else:data=b"Binary untracked file; contents not displayed."
            return {"ok":True,"path":path,"staged":bool(staged),"diff":data.decode("utf-8","replace"),"truncated":truncated}

    def _confirm(self,body):
        if body.get("confirmed") is not True:raise GitWorkspaceError("Explicit confirmation required.")

    def _hooks(self,target,names):
        # Do not silently bypass a configured hook, or execute arbitrary hooks/filters.
        code,out,_=self._run(target,"config","--get","core.hooksPath",check=False)
        if not code:raise GitWorkspaceError("Custom Git hooks are configured; perform this operation through your reviewed CLI workflow.")
        _,out,_=self._run(target,"rev-parse","--git-common-dir")
        common=Path(os.fsdecode(out).strip())
        if not common.is_absolute():common=target/common
        for name in names:
            p=common/"hooks"/name
            if p.exists() and os.access(p,os.X_OK):
                raise GitWorkspaceError("Executable Git hook "+name+" is configured; use your reviewed CLI workflow.")

    def _filters(self,target,paths):
        # Git LFS and similar global filter definitions alone are harmless.
        # Reject only a selected path with an active external filter attribute.
        code,defined,_=self._run(target,"config","--name-only","--get-regexp",r"^filter\..*\.(clean|smudge|process)$",check=False)
        if code:return
        filters={os.fsdecode(x).split(".")[1] for x in defined.splitlines() if b"." in x}
        for i in range(0,len(paths),200):
            _,raw,truncated=self._run(target,"check-attr","-z","filter","--",*paths[i:i+200])
            if truncated:raise GitWorkspaceError("Filter inspection exceeded output limit.")
            entries=raw.split(b"\0")
            if any(os.fsdecode(entries[j]) in filters for j in range(2,len(entries)-1,3)):
                raise GitWorkspaceError("A selected file uses an external Git filter; use your reviewed CLI workflow.")

    def _checkout_filters(self,target,oid):
        _,raw,truncated=self._run(target,"ls-tree","-r","--name-only","-z",oid)
        if truncated:raise GitWorkspaceError("Tree too large to verify external filter requirements.")
        paths=[os.fsdecode(p) for p in raw.split(b"\0") if p]
        self._filters(target,paths)
        # The checked-out commit may contain attribute rules other than HEAD's rules;
        # conservatively refuse a target tree with filter assignments.
        for path in paths:
            if Path(path).name==".gitattributes":
                _,content,truncated=self._run(target,"show",oid+":"+path)
                if truncated or re.search(rb"(?m)^[^#\r\n]*\bfilter=",content):
                    raise GitWorkspaceError("Target commit has Git filter rules; use your reviewed CLI workflow.")

    def action(self,project_id,body):
        if not isinstance(body,dict):raise GitWorkspaceError("Invalid action.")
        root=self._repo(project_id);act=body.get("action")
        with self._mutex(root):
            target=self._target(root,body.get("worktree"))
            if act in ("stage","unstage"):
                paths=body.get("paths")
                if paths is None:paths=[body.get("path")]
                if not isinstance(paths,list) or not (1<=len(paths)<=1000):raise GitWorkspaceError("Select 1-1000 changed files.")
                paths=list(dict.fromkeys(self._path(p) for p in paths))
                rows=self._status(target)["files"];valid={r["path"] for r in rows}
                if any(p not in valid for p in paths):raise GitWorkspaceError("Only individual changed files may be selected; refresh status.")
                # Include the old path of a rename to stage/unstage it as one change.
                orig={r["path"]:r.get("original_path") for r in rows}
                allpaths=list(dict.fromkeys(paths+[self._path(orig[p]) for p in paths if orig.get(p)]))
                if act=="stage":
                    self._filters(target,allpaths);self._run(target,"add","--",*allpaths,write=True,timeout=60)
                else:
                    if self._run(target,"rev-parse","--verify","HEAD",check=False)[0]:
                        self._run(target,"rm","--cached","--",*allpaths,write=True)
                    else:self._run(target,"restore","--staged","--",*allpaths,write=True)
                return self._status(target)
            if act=="commit":
                self._confirm(body);msg=body.get("message")
                if not isinstance(msg,str) or not msg.strip() or len(msg)>4000 or "\0" in msg:raise GitWorkspaceError("Enter a valid commit message.")
                self._hooks(target,("pre-commit","prepare-commit-msg","commit-msg","post-commit","post-index-change"))
                self._run(target,"commit","-m",msg,write=True,timeout=60)
                return self._status(target)
            if act=="push":
                self._confirm(body);state=self._status(target)
                branch=self._ref(target,body.get("branch"))
                remote=body.get("remote")
                if not isinstance(remote,str) or not _SAFE_NAME.fullmatch(remote) or remote not in state["remotes"]:raise GitWorkspaceError("Select a configured remote.")
                if branch!=state["branch"]:raise GitWorkspaceError("Push is limited to the current branch.")
                _,raw,_=self._run(target,"remote","get-url","--push","--all",remote)
                for url in os.fsdecode(raw).splitlines():
                    if not re.match(r"^(https://[^\s]+|ssh://[^\s]+|[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:[^\s]+)$",url):
                        raise GitWorkspaceError("Only configured HTTPS/SSH push destinations are supported.")
                self._hooks(target,("pre-push",))
                self._run(target,"-c","protocol.ext.allow=never","-c","protocol.file.allow=never","push","--porcelain",remote,"HEAD:refs/heads/"+branch,write=True,timeout=120)
                return self._status(target)
            if act=="worktree-create":
                self._confirm(body);name=self._name(body.get("name"));branch=self._ref(root,body.get("branch") or name)
                base=self._base(root,create=True);path=base/name
                if path.exists() or path.is_symlink():raise GitWorkspaceError("Worktree name already exists.")
                self._hooks(root,("post-checkout",))
                start=branch if body.get("existing") is True else body.get("base") or "HEAD"
                self._ref(root,start,"base")
                _,out,_=self._run(root,"rev-parse","--verify","--end-of-options",start+"^{commit}")
                oid=os.fsdecode(out).strip()
                if not re.fullmatch(r"[0-9a-f]{40,64}",oid):raise GitWorkspaceError("Invalid base commit.")
                self._checkout_filters(root,oid)
                if body.get("existing") is True:
                    self._run(root,"worktree","add",str(path),branch,write=True,timeout=120)
                else:
                    self._run(root,"worktree","add","-b",branch,str(path),oid,write=True,timeout=120)
                return self.worktrees(project_id)
            if act=="worktree-remove":
                self._confirm(body);name=self._name(body.get("name"));path=self._target(root,name)
                row=next((r for r in self._raw_worktrees(root) if Path(str(r.get("worktree",""))).resolve()==path),{})
                if row.get("locked"):raise GitWorkspaceError("Worktree is locked.")
                _,raw,trunc=self._run(path,"status","--porcelain=v1","-z","--untracked-files=all","--ignored=matching")
                if raw or trunc:raise GitWorkspaceError("Worktree contains tracked, untracked or ignored changes. Preserve them before removing.")
                self._run(root,"worktree","remove",str(path),write=True,timeout=120)
                return self.worktrees(project_id)
            raise GitWorkspaceError("Unknown Git action.")
