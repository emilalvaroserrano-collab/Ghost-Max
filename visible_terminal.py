"""Show the actual OpenCode session in macOS Terminal, without sending a second prompt.
The Terminal view attaches to the already-created local service session; it never
fabricates activity. Background tasks don't take the foreground from Ghost Max.
"""
import os
import re
import shlex
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

_LOCK = threading.Lock()
_RECENT = {}
_SESSION = re.compile(r"^[A-Za-z0-9_-]{1,160}$")

def terminal_command(workspace, session_id, binary=None, model=None, full_tui=False):
    if not isinstance(session_id, str) or not _SESSION.fullmatch(session_id):
        raise ValueError("invalid OpenCode session ID")
    workspace = os.path.realpath(os.path.expanduser(workspace))
    if not os.path.isdir(workspace):
        raise ValueError("workspace is unavailable")
    binary = str(binary or Path.home()/".opencode/bin/opencode")
    if not os.path.isfile(binary):
        raise ValueError("OpenCode CLI is unavailable")
    command = "cd " + shlex.quote(workspace) + " && exec " + " ".join(
        shlex.quote(x) for x in [binary, "mini", "--session", session_id, "--replay"])
    if full_tui:
        # Read service credentials only inside the local launcher, never in shell
        # arguments or the printed command. Attach to the exact existing session.
        code = ("import json,os,sys,pathlib,urllib.parse; "
                "c=json.loads((pathlib.Path.home()/'.local/state/opencode/service.json').read_text()); "
                "u=c['url']; assert urllib.parse.urlsplit(u).hostname in ('127.0.0.1','localhost','::1'); "
                "os.environ['OPENCODE_SERVER_PASSWORD']=c['password']; "
                "os.environ['OPENCODE_SERVER_USERNAME']='opencode'; "
                "os.execv(sys.argv[1],[sys.argv[1],'attach',u,'--dir',sys.argv[2],'--session',sys.argv[3]])")
        command="cd "+shlex.quote(workspace)+" && exec /usr/bin/python3 -c "+shlex.quote(code)+" "+" ".join(shlex.quote(x) for x in (binary,workspace,session_id))
    if model:
        # The already-created service session carries the exact provider/model/variant.
        # The attached viewer must NOT overwrite it with a CLI default or duplicate prompt.
        label = str(model["providerID"]) + "/" + str(model["id"])
        if model.get("variant"): label += " (" + str(model["variant"]) + ")"
        command = "printf '%s\n' " + shlex.quote("Max selected OpenCode operator: " + label) + "\n" + command
    return command

def _already_visible(session_id, binary):
    try:
        r = subprocess.run(["/bin/ps","-axo","tty=,command="],capture_output=True,text=True,timeout=3)
        pattern = re.compile(r"\b(?:mini|attach)\b[^\n]*?--session\s+"+re.escape(session_id)+r"(?:\s|$)")
        return any(line.strip().startswith("ttys") and binary in line and pattern.search(line)
                   for line in r.stdout.splitlines())
    except (OSError,subprocess.SubprocessError):
        return False

def show_session(workspace, session_id, *, front=True, binary=None, root=None, model=None, full_tui=False):
    if os.environ.get("MAX_VISIBLE_TERMINAL","1") == "0":
        return {"ok":True,"state":"disabled"}
    binary = str(binary or Path.home()/".opencode/bin/opencode")
    try:
        command = terminal_command(workspace, session_id,binary,model,full_tui)
        # Never seize the shared pointer/keyboard when the user or Ghost owns it.
        import control_hold
        if control_hold.held() or control_hold.foreground_active():
            front=False
        with _LOCK:
            if _already_visible(session_id,binary) or time.monotonic()-_RECENT.get(session_id,-1e9)<8:
                return {"ok":True,"state":"attached"}
            root=Path(root or Path.home()/".ghostpointer"/"terminal-sessions")
            root.mkdir(mode=0o700,parents=True,exist_ok=True)
            if root.is_symlink():raise ValueError("unsafe Terminal session directory")
            fd,path=tempfile.mkstemp(prefix="max-",suffix=".command",dir=root)
            try:
                os.fchmod(fd,0o700)
                with os.fdopen(fd,"w") as f:
                    # Remove the launcher after opening; no objective or credentials are put in it.
                    f.write("#!/bin/zsh\nrm -f -- \"$0\"\n"+command+"\n")
                args=["/usr/bin/open"]
                if not front:args.append("-g")
                args.extend(["-a","Terminal",path])
                p=subprocess.run(args,capture_output=True,text=True,timeout=5)
                if p.returncode:
                    Path(path).unlink(missing_ok=True)
                    return {"ok":False,"state":"unavailable","error":"Terminal could not open the OpenCode session."}
            except BaseException:
                Path(path).unlink(missing_ok=True)
                raise
            _RECENT[session_id]=time.monotonic()
            for key,stamp in list(_RECENT.items()):
                if time.monotonic()-stamp>300:_RECENT.pop(key,None)
            return {"ok":True,"state":"opened","foreground":front}
    except (OSError,ValueError,subprocess.SubprocessError) as exc:
        return {"ok":False,"state":"unavailable","error":str(exc)[:200]}

def close_session(session_id,binary=None):
    """End only the viewer for the cancelled job; never close unrelated terminal sessions."""
    if not isinstance(session_id,str) or not _SESSION.fullmatch(session_id):return False
    binary=str(binary or Path.home()/".opencode/bin/opencode")
    try:
        listing=subprocess.run(["/bin/ps","-axo","pid=,tty=,command="],capture_output=True,text=True,timeout=3).stdout
        pattern=re.compile(r"\b(?:mini|attach)\b[^\n]*?--session\s+"+re.escape(session_id)+r"(?:\s|$)")
        closed=False
        for line in listing.splitlines():
            parts=line.split(None,2)
            if len(parts)==3 and parts[1].startswith("ttys") and binary in parts[2] and pattern.search(parts[2]):
                try:os.kill(int(parts[0]),signal.SIGTERM);closed=True
                except (ProcessLookupError,PermissionError):pass
        return closed
    except (OSError,subprocess.SubprocessError,ValueError):return False
