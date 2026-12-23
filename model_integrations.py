"""Account integrations using OpenCode's own authentication API.

Only local Max UI may start or manipulate authentication attempts. The public
gateway separately blocks these routes; the public status endpoint is sanitized.
No provider credentials are read, exported, logged or stored by Max.
"""
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.parse
import shutil

class IntegrationError(Exception):
    pass

class ModelIntegrations:
    def __init__(self, request, location, catalog, invalidate, data_dir):
        self.request, self.location, self.catalog = request, location, catalog
        self.invalidate, self.data_dir = invalidate, data_dir
        self.lock = threading.RLock()
        self.attempt = None
        self.claude_attempt = None

    def call(self, method, path, body=None):
        try:
            return self.request(method, self.location(path), body=body, timeout=15)
        except Exception:
            raise IntegrationError("OpenCode authentication service is unavailable. Try again on the Mac.") from None

    def status(self):
        rows = self.call("GET", "/api/integration").get("data", [])
        data = self.catalog().get("data", [])
        result = []
        for ident, label, method in (("openai", "ChatGPT", "oauth"), ("claude-agent", "Claude", "external")):
            row = next((x for x in rows if x.get("id") == ident), {})
            conns = row.get("connections") or []
            signed_in = any(x.get("type") == "credential" and x.get("method") == method and
                            not x.get("status") for x in conns)
            result.append({"id":ident, "name":label, "connected":signed_in,
              "models":sum(1 for x in data if x.get("providerID")==ident),
              "supported":any(x.get("type")==method for x in row.get("methods", []))})
        return {"ok":True,"integrations":result}

    def _path(self, ident):
        if not isinstance(ident,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}",ident):
            raise IntegrationError("Invalid authentication attempt.")
        return "/api/integration/openai/connect/oauth/" + urllib.parse.quote(ident, safe="")

    def start_chatgpt(self):
        with self.lock:
            if self.attempt:
                try: self.call("DELETE", self._path(self.attempt["id"]))
                except IntegrationError: pass
                self.attempt=None
            data=self.call("POST","/api/integration/openai/connect/oauth",{"methodID":"chatgpt-token-sharing"}).get("data",{})
            ident=data.get("attemptID")
            path=self._path(ident)
            url=data.get("url","")
            parsed=urllib.parse.urlsplit(url)
            if parsed.scheme!="https" or parsed.hostname not in {"auth.openai.com","chatgpt.com","auth.chatgpt.com","openai.com"} or parsed.username or parsed.password:
                try:self.call("DELETE",path)
                except IntegrationError:pass
                raise IntegrationError("OpenCode returned an unexpected authorization address.")
            mode=data.get("mode")
            if mode not in ("auto","code"):
                try:self.call("DELETE",path)
                except IntegrationError:pass
                raise IntegrationError("Unsupported authentication flow.")
            self.attempt={"id":ident,"mode":mode,"started":time.monotonic()}
            return {"ok":True,"url":url,"mode":mode}

    def chatgpt_status(self):
        with self.lock:
            if not self.attempt:return {"ok":True,"status":"idle"}
            path=self._path(self.attempt["id"])
            if time.monotonic()-self.attempt["started"]>900:
                self.call("DELETE",path);self.attempt=None
                return {"ok":True,"status":"expired"}
            status=self.call("GET",path).get("data",{}).get("status")
            if status=="complete":
                self.attempt=None;self.invalidate()
            elif status in ("expired","failed"):
                self.attempt=None
            elif status!="pending":status="unknown"
            return {"ok":True,"status":status}

    def complete_chatgpt(self, code):
        with self.lock:
            if not self.attempt or self.attempt["mode"]!="code":
                raise IntegrationError("There is no code-based authentication attempt.")
            if not isinstance(code,str) or not code.strip() or len(code)>4096:
                raise IntegrationError("Enter the authorization code shown by OpenAI.")
            self.call("POST",self._path(self.attempt["id"])+"/complete",{"code":code.strip()})
            self.invalidate()
            return {"ok":True}

    def cancel_chatgpt(self):
        with self.lock:
            if self.attempt:
                try:self.call("DELETE",self._path(self.attempt["id"]))
                finally:self.attempt=None
            return {"ok":True}

    @staticmethod
    def claude_binary():
        candidates=[os.path.expanduser("~/.local/bin/claude"),"/opt/homebrew/bin/claude",shutil.which("claude")]
        return next((p for p in candidates if p and os.path.isfile(p) and os.access(p,os.X_OK)),None)

    def start_claude(self):
        binary=self.claude_binary()
        if not binary:raise IntegrationError("Install Claude Code on this Mac first.")
        # Claude owns the browser login, callback and credential storage. A visible
        # Terminal allows its official authorization-code prompt if necessary.
        import shlex
        directory=os.path.join(self.data_dir,"model-auth")
        os.makedirs(directory,mode=0o700,exist_ok=True)
        fd,path=tempfile.mkstemp(prefix="claude-login-",suffix=".command",dir=directory)
        marker=path+".status"
        with self.lock:self.claude_attempt={"marker":marker,"started":time.monotonic()}
        with open(marker,"x") as f:f.write("pending")
        os.chmod(marker,0o600)
        try:
            os.fchmod(fd,0o700)
            with os.fdopen(fd,"w") as f:
                f.write("#!/bin/bash\nrm -f -- "+shlex.quote(path)+"\n"+shlex.quote(binary)+" auth login --claudeai\nrc=$?\nprintf '%s\\n' \"$rc\" > "+shlex.quote(marker)+"\nexit \"$rc\"\n")
            subprocess.run(["/usr/bin/open","-a","Terminal",path],check=True,timeout=8,
                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        except Exception:
            try:os.unlink(path)
            except OSError:pass
            try:os.unlink(marker)
            except OSError:pass
            with self.lock:self.claude_attempt=None
            raise IntegrationError("Could not open Claude Code's official sign-in on the Mac.") from None
        return {"ok":True}

    def connect_claude(self):
        with self.lock:
            attempt=self.claude_attempt
            if attempt:
                try:
                    with open(attempt["marker"]) as f:outcome=f.read().strip()
                except OSError:outcome="pending"
                if outcome=="pending" and time.monotonic()-attempt["started"]<900:
                    raise IntegrationError("Finish the Claude Code account sign-in first.")
                self.claude_attempt=None
                try:os.unlink(attempt["marker"])
                except OSError:pass
                if outcome!="0":raise IntegrationError("Claude sign-in ended before authorization was verified.")
        binary=self.claude_binary()
        if not binary:raise IntegrationError("Install Claude Code on this Mac first.")
        try:
            proc=subprocess.run([binary,"auth","status","--json"],capture_output=True,text=True,timeout=10)
            logged=proc.returncode==0 and json.loads(proc.stdout).get("loggedIn") is True
        except Exception:logged=False
        if not logged:raise IntegrationError("Finish the Claude Code account sign-in first.")
        self.call("POST","/api/integration/claude-agent/connect/external",{"methodID":"claude-login"})
        self.invalidate()
        return {"ok":True}

    def refresh(self):
        self.invalidate()
        return self.status()
