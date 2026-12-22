#!/usr/bin/env python3
"""
Ghost Operator backend.

A dependency-free local server for the Ghost AI front-end. It:
  * serves the static UI from ~/.ghostpointer/agent/web
  * proxies OpenCode (sessions, models, prompts, events, permissions)
  * proxies Ghost Pointer (status, screen preview, transcription helpers)
  * streams OpenCode events to the browser over SSE

Only binds to 127.0.0.1. Run it with:

    ~/.ghostpointer/agent/.live-env/bin/python ~/.ghostpointer/agent/server.py

The UI is at http://127.0.0.1:8765/
"""

import base64
import json
import mimetypes
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import action_center
import clipboard_center
import desktop_lock
import gemini_live
import live_tasks
import mcp_ghost
import memory
import routines
import safety
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOME = os.path.expanduser("~")
BASE_DIR = os.path.join(HOME, ".ghostpointer")
AGENT_DIR = os.path.join(BASE_DIR, "agent")
APP_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(APP_DIR, "web")
DATA_DIR = os.path.expanduser(os.environ.get("GHOST_DATA_DIR", APP_DIR))
SOCK_PATH = os.path.join(BASE_DIR, "ghost.sock")
LOG_PATH = os.path.join(AGENT_DIR, "server.log")
LAUNCH_CMD = os.path.join(BASE_DIR, "launch.command")

HOST = "127.0.0.1"
PORT = int(os.environ.get("GHOST_AGENT_PORT", "8765"))
# Exact public hostname (e.g. an ngrok domain) allowed besides loopback. Only set
# this when the tunnel in front of the server enforces authentication.
PUBLIC_HOST = os.environ.get("GHOST_PUBLIC_HOST", "").strip().lower()
LOCATION = AGENT_DIR
AGENT_ID = "ghost-operator"
OPENCODE_BIN = os.path.join(HOME, ".opencode", "bin", "opencode")

WHISPER_MODEL = os.path.join(AGENT_DIR, "ggml-base.bin")
VOICE_LOCK = threading.Lock()

PROVIDER_NAMES = {
    "opencode": "OpenCode Zen",
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "claude-agent": "Claude Agent",
    "openrouter": "OpenRouter",
    "google": "Google",
    "google-vertex": "Google Vertex",
    "xai": "xAI",
    "mistral": "Mistral",
    "groq": "Groq",
    "deepseek": "DeepSeek",
    "meta": "Meta",
    "amazon-bedrock": "Amazon Bedrock",
    "azure": "Azure",
    "ollama": "Ollama",
}

TOOL_PREFIXES = ("ghost-pointer_", "ghost_pointer_")


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + str(msg)
    try:
        os.makedirs(AGENT_DIR, exist_ok=True)
        with open(LOG_PATH, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass
    try:
        print(line, flush=True)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class ApiError(Exception):
    def __init__(self, status, message, body=None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.body = body


# ---------------------------------------------------------------------------
# OpenCode service
# ---------------------------------------------------------------------------

_service_cache = {"mtime": 0.0, "info": None, "checked": 0.0}
_service_lock = threading.Lock()


def _read_service_file(path):
    try:
        with open(path, "r") as f:
            return json.load(f)
    except Exception:
        return None


def service_info(force=False):
    """Return {url, password, version} for the local OpenCode service."""
    paths = [
        os.path.join(HOME, ".local", "state", "opencode", "service.json"),
        os.path.join(HOME, ".config", "opencode", "service.json"),
    ]
    now = time.time()
    with _service_lock:
        if not force and _service_cache["info"] and now - _service_cache["checked"] < 2.0:
            return _service_cache["info"]
        best = None
        best_mtime = 0.0
        for p in paths:
            try:
                mt = os.path.getmtime(p)
            except OSError:
                continue
            data = _read_service_file(p)
            if not data:
                continue
            if data.get("url") and data.get("password") and mt >= best_mtime:
                best = data
                best_mtime = mt
        if best:
            info = {
                "url": str(best.get("url")).rstrip("/"),
                "password": str(best.get("password")),
                "version": best.get("version"),
                "pid": best.get("pid"),
            }
        else:
            info = {"url": "http://127.0.0.1:49374", "password": "", "version": None, "pid": None}
        _service_cache.update({"info": info, "checked": now, "mtime": best_mtime})
        return info


def auth_header():
    info = service_info()
    token = base64.b64encode(("opencode:" + info["password"]).encode()).decode()
    return "Basic " + token


def oc_url(path):
    return service_info()["url"] + path


def oc_request(method, path, body=None, timeout=120, raw=False):
    info = service_info()
    url = info["url"] + path
    data = None
    headers = {
        "Authorization": auth_header(),
        "Accept": "application/json",
        "User-Agent": "ghost-operator/1.0",
    }
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            payload = r.read()
            if raw:
                return payload
            if not payload:
                return {}
            return json.loads(payload.decode("utf-8"))
    except urllib.error.HTTPError as e:
        payload = e.read()
        text = payload.decode("utf-8", "replace")
        try:
            obj = json.loads(text)
            msg = obj.get("message") or obj.get("error") or text
            if isinstance(msg, dict):
                msg = json.dumps(msg)
        except Exception:
            msg = text
        raise ApiError(e.code, "OpenCode %s %s: %s" % (method, path, str(msg)[:800]), text)
    except urllib.error.URLError as e:
        raise ApiError(0, "Cannot reach OpenCode at %s: %s" % (info["url"], e.reason))
    except socket.timeout:
        raise ApiError(0, "OpenCode request timed out: %s %s" % (method, path))


def location_query():
    return urllib.parse.urlencode({"location[directory]": LOCATION})


def oc_location(path, extra=None):
    params = {"location[directory]": LOCATION}
    if extra:
        params.update(extra)
    return path + "?" + urllib.parse.urlencode(params)


def ensure_opencode():
    """Start the OpenCode background service if it is not reachable."""
    try:
        oc_request("GET", oc_location("/api/model/default"), timeout=4)
        return True
    except Exception:
        pass
    if not os.path.exists(OPENCODE_BIN):
        log("OpenCode binary not found at " + OPENCODE_BIN)
        return False
    log("starting OpenCode service")
    env = os.environ.copy()
    env["PATH"] = os.path.dirname(OPENCODE_BIN) + ":" + env.get("PATH", "")
    try:
        p = subprocess.run([OPENCODE_BIN, "service", "start"], env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        log("opencode service start rc=%s %s" % (p.returncode, (p.stderr or p.stdout).decode("utf-8", "replace")[:500]))
    except Exception as e:
        log("could not start OpenCode: %s" % e)
        return False
    for _ in range(20):
        time.sleep(0.5)
        try:
            oc_request("GET", oc_location("/api/model/default"), timeout=4)
            return True
        except Exception:
            continue
    return False


# ---------------------------------------------------------------------------
# Ghost Pointer transport
# ---------------------------------------------------------------------------

def ghost_request(req, timeout=60):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(SOCK_PATH)
        s.sendall((json.dumps(req, separators=(",", ":")) + "\n").encode("utf-8"))
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
            if len(buf) > 50_000_000:
                raise ApiError(500, "ghostd response too large")
        if not buf:
            raise ApiError(503, "Ghost Pointer closed the connection")
        return json.loads(buf.split(b"\n", 1)[0].decode("utf-8", "replace"))
    except (socket.error, OSError) as e:
        raise ApiError(503, "Ghost Pointer is not running: %s" % e)
    finally:
        try:
            s.close()
        except Exception:
            pass


def ghost_status():
    try:
        res = ghost_request({"cmd": "status"}, timeout=4)
        if not res.get("ok"):
            return {"online": False, "error": res.get("error", "status failed")}
        screens = res.get("screens") or []
        main = next((s for s in screens if s.get("main")), screens[0] if screens else {})
        return {
            "online": True,
            "pid": res.get("pid"),
            "version": res.get("version"),
            "trusted": bool(res.get("trusted")),
            "frontmost": res.get("frontmost", ""),
            "pointer": {"x": round(float(res.get("x", 0))), "y": round(float(res.get("y", 0)))},
            "pointer_mode": res.get("pointer", "real"),
            "overlay": bool(res.get("overlay")),
            "main_screen": {
                "x": round(float(main.get("x", 0))), "y": round(float(main.get("y", 0))),
                "w": round(float(main.get("w", 0))), "h": round(float(main.get("h", 0))),
                "scale": main.get("scale", 1),
            },
            "screens": [
                {"x": round(float(s.get("x", 0))), "y": round(float(s.get("y", 0))),
                 "w": round(float(s.get("w", 0))), "h": round(float(s.get("h", 0))),
                 "main": bool(s.get("main"))}
                for s in screens
            ],
        }
    except ApiError as e:
        return {"online": False, "error": e.message}
    except Exception as e:
        return {"online": False, "error": str(e)}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def short_tool_name(name):
    if not isinstance(name, str):
        return str(name)
    for p in TOOL_PREFIXES:
        if name.startswith(p):
            return name[len(p):]
    return name


def text_from_content(content):
    if not isinstance(content, list):
        return ""
    parts = []
    images = 0
    for c in content:
        if not isinstance(c, dict):
            continue
        if c.get("type") == "text":
            parts.append(str(c.get("text") or ""))
        elif c.get("type") == "file":
            mime = str(c.get("mime") or "")
            if mime.startswith("image/"):
                images += 1
                parts.append("[image]")
            else:
                parts.append("[file %s]" % (c.get("name") or mime or "attachment"))
    out = "\n".join(p for p in parts if p)
    if images and not out.strip():
        out = "[image]"
    return out


def tool_item(content):
    state = content.get("state") or {}
    if not isinstance(state, dict):
        state = {}
    status = state.get("status") or "unknown"
    raw_input = state.get("input")
    if isinstance(raw_input, str):
        try:
            raw_input = json.loads(raw_input)
        except Exception:
            pass
    if not isinstance(raw_input, dict):
        raw_input = {}
    output = text_from_content(state.get("content") or [])
    error = ""
    err = state.get("error")
    if isinstance(err, dict):
        error = str(err.get("message") or err.get("type") or "")
    return {
        "kind": "tool",
        "id": content.get("id") or "",
        "name": short_tool_name(content.get("name") or ""),
        "status": status,
        "input": raw_input,
        "output": output[:6000],
        "error": error[:2000],
        "has_image": "[image]" in output,
    }


def normalize_messages(messages):
    items = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        t = m.get("type")
        if t == "user":
            text = memory.strip_context(m.get("text") or "").strip()
            if text:
                items.append({"kind": "user", "id": m.get("id"), "text": text})
        elif t == "assistant":
            buf = []
            mid = m.get("id") or ""
            for c in m.get("content") or []:
                if not isinstance(c, dict):
                    continue
                if c.get("type") == "text":
                    buf.append(str(c.get("text") or ""))
                elif c.get("type") == "reasoning":
                    # Keep reasoning out of the visible transcript; the UI shows
                    # a small "thinking" indicator from live events instead.
                    continue
                elif c.get("type") == "tool":
                    if buf:
                        items.append({"kind": "assistant", "id": mid + "-text-" + str(len(items)),
                                      "text": "".join(buf)})
                        buf = []
                    items.append(tool_item(c))
            if buf:
                items.append({"kind": "assistant", "id": mid + "-text-" + str(len(items)),
                              "text": "".join(buf)})
            err = m.get("error")
            if isinstance(err, dict) and err.get("message"):
                items.append({"kind": "notice", "id": mid + "-err", "level": "error",
                              "text": str(err.get("message"))[:2000]})
        elif t == "idle":
            outcome = m.get("outcome") or "succeeded"
            err = m.get("error")
            if outcome != "succeeded":
                msg = ""
                if isinstance(err, dict):
                    msg = str(err.get("message") or err.get("type") or "")
                items.append({"kind": "notice", "id": m.get("id"), "level": "error",
                              "text": ("Stopped" if outcome == "interrupted" else "Failed") +
                                      (": " + msg[:1500] if msg else "")})
    return items


def get_all_messages(session_id):
    messages = []
    cursor = None
    for _ in range(20):
        params = {"limit": "200", "order": "asc"}
        if cursor:
            params = {"limit": "200", "cursor": cursor}
        try:
            res = oc_request("GET", "/api/session/%s/message?%s" % (
                urllib.parse.quote(session_id, safe=""), urllib.parse.urlencode(params)))
        except ApiError as e:
            if e.status == 404:
                raise
            raise
        messages.extend(res.get("data") or [])
        cursor = (res.get("cursor") or {}).get("next")
        if not cursor:
            break
    return messages


def get_models_payload():
    res = oc_request("GET", oc_location("/api/model"))
    default_res = {}
    try:
        default_res = oc_request("GET", oc_location("/api/model/default"), timeout=20)
    except Exception:
        pass
    default = (default_res.get("data") or {}) if isinstance(default_res, dict) else {}

    recent = []
    variant_map = {}
    try:
        with open(os.path.join(HOME, ".local", "state", "opencode", "model.json")) as f:
            mj = json.load(f)
        recent = mj.get("recent") or []
        variant_map = mj.get("variant") or {}
    except Exception:
        pass

    models = []
    for m in res.get("data") or []:
        if not isinstance(m, dict):
            continue
        if m.get("enabled") is False:
            continue
        caps = m.get("capabilities") or {}
        costs = m.get("cost") or []
        free = True
        for c in costs:
            if not isinstance(c, dict):
                continue
            if (c.get("input") or 0) > 0 or (c.get("output") or 0) > 0:
                free = False
                break
        variants = [v.get("id") for v in (m.get("variants") or []) if isinstance(v, dict) and v.get("id")]
        default_variant = (m.get("experimental") or {}).get("defaultVariant")
        ref_key = str(m.get("providerID")) + "/" + str(m.get("modelID"))
        saved_variant = variant_map.get(ref_key)
        if saved_variant and saved_variant in variants:
            chosen_variant = saved_variant
        elif default_variant and default_variant in variants:
            chosen_variant = default_variant
        elif variants:
            chosen_variant = variants[-1]
        else:
            chosen_variant = None
        models.append({
            "id": m.get("id") or m.get("modelID"),
            "providerID": m.get("providerID"),
            "modelID": m.get("modelID") or m.get("id"),
            "name": m.get("name") or m.get("modelID"),
            "provider": PROVIDER_NAMES.get(m.get("providerID"), str(m.get("providerID") or "").title()),
            "free": free,
            "tools": bool(caps.get("tools")),
            "vision": "image" in (caps.get("input") or []),
            "audio": "audio" in (caps.get("input") or []),
            "context": (m.get("limit") or {}).get("context"),
            "output": (m.get("limit") or {}).get("output"),
            "status": m.get("status") or "active",
            "variants": variants,
            "variant": chosen_variant,
        })
    models.sort(key=lambda x: (not x["free"], not x["tools"], x["provider"].lower(), x["name"].lower()))

    def ref_of(m):
        if not m:
            return None
        out = {"providerID": m.get("providerID"), "id": m.get("modelID") or m.get("id")}
        if m.get("variant"):
            out["variant"] = m["variant"]
        return out

    default_model = None
    for m in models:
        if m["providerID"] == default.get("providerID") and m["modelID"] == default.get("modelID"):
            default_model = m
            break
    recommended = None
    for m in models:
        if m["providerID"] == "claude-agent" and m["modelID"] == "haiku" and m["tools"]:
            recommended = m
            break
    if not recommended:
        recommended = default_model or next((m for m in models if m["tools"]), None)

    recent_out = []
    for r in recent:
        for m in models:
            if m["providerID"] == r.get("providerID") and m["modelID"] == r.get("modelID"):
                recent_out.append(ref_of(m))
                break

    return {
        "ok": True,
        "data": models,
        "default": ref_of(default_model),
        "recommended": ref_of(recommended),
        "recent": recent_out,
        "count": len(models),
    }


_models_cache = {"at": 0.0, "payload": None}
_models_lock = threading.Lock()


def models_payload_cached():
    now = time.time()
    with _models_lock:
        if _models_cache["payload"] and now - _models_cache["at"] < 30:
            return _models_cache["payload"]
    payload = get_models_payload()
    with _models_lock:
        _models_cache.update({"at": now, "payload": payload})
    return payload


def find_model_ref(provider_id, model_id):
    payload = models_payload_cached()
    for m in payload.get("data") or []:
        if m.get("providerID") == provider_id and m.get("modelID") == model_id:
            ref = {"providerID": provider_id, "id": model_id}
            if m.get("variant"):
                ref["variant"] = m["variant"]
            return ref
    return {"providerID": provider_id, "id": model_id}


def create_session(model=None, title=None):
    if not model or not model.get("providerID") or not model.get("id"):
        model = models_payload_cached().get("recommended")
    if not model:
        raise ApiError(503, "No model is available from OpenCode")
    body = {
        "title": title or "Ghost session",
        "agent": AGENT_ID,
        "location": {"directory": LOCATION},
        "model": {"providerID": model["providerID"], "id": model["id"]},
    }
    if model.get("variant"):
        body["model"]["variant"] = model["variant"]
    res = oc_request("POST", "/api/session", body, timeout=60)
    return res.get("data")


def session_info(session_id):
    res = oc_request("GET", "/api/session/" + urllib.parse.quote(session_id, safe=""))
    return res.get("data")


def session_messages_payload(session_id):
    msgs = get_all_messages(session_id)
    return {"ok": True, "sessionID": session_id, "items": normalize_messages(msgs)}


# ---------------------------------------------------------------------------
# Transcription
# ---------------------------------------------------------------------------

def find_ffmpeg():
    for p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg"):
        if os.path.exists(p):
            return p
    return shutil.which("ffmpeg")


def convert_audio(src, dst):
    ffmpeg = find_ffmpeg()
    if ffmpeg:
        try:
            p = subprocess.run([ffmpeg, "-nostdin", "-y", "-loglevel", "error",
                                "-protocol_whitelist", "file", "-i", src, "-t", "301",
                                "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", dst],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
            if p.returncode == 0 and os.path.exists(dst) and os.path.getsize(dst) > 0:
                return True
            log("ffmpeg conversion failed: " + p.stderr.decode("utf-8", "replace")[:400])
        except Exception as e:
            log("ffmpeg conversion error: %s" % e)
    afconvert = "/usr/bin/afconvert"
    if os.path.exists(afconvert):
        try:
            p = subprocess.run([afconvert, "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", src, dst],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
            if p.returncode == 0 and os.path.exists(dst) and os.path.getsize(dst) > 0:
                return True
            log("afconvert failed: " + p.stderr.decode("utf-8", "replace")[:400])
        except Exception as e:
            log("afconvert error: %s" % e)
    return False


def transcribe_audio(data, content_type):
    if not data:
        raise ApiError(400, "No audio received")
    if len(data) > 40 * 1024 * 1024:
        raise ApiError(413, "Audio is too large")
    ctype = (content_type or "").split(";")[0].strip().lower()
    ext = {
        "audio/webm": ".webm", "audio/ogg": ".ogg", "audio/wav": ".wav",
        "audio/x-wav": ".wav", "audio/mp4": ".m4a", "audio/mpeg": ".mp3",
        "audio/aac": ".aac", "audio/flac": ".flac",
    }.get(ctype, ".webm")
    tmpdir = tempfile.mkdtemp(prefix="ghost-audio-", dir="/tmp")
    src = os.path.join(tmpdir, "input" + ext)
    wav = os.path.join(tmpdir, "converted.wav")
    try:
        with open(src, "wb") as f:
            f.write(data)
        if not convert_audio(src, wav):
            raise ApiError(500, "Could not convert the recording (ffmpeg/afconvert unavailable)")
        if os.path.getsize(wav) > 300 * 32000 + 4096:
            raise ApiError(413, "Record up to five minutes at a time.")
        cli = shutil.which("whisper-cli", path="/opt/homebrew/bin:/usr/local/bin")
        if not cli or not os.path.isfile(WHISPER_MODEL):
            raise ApiError(503, "Install whisper.cpp and ggml-base.bin (see README).")
        with VOICE_LOCK:
            result = subprocess.run([cli, "-m", WHISPER_MODEL, "-f", wav,
                                     "-l", "auto", "-nt", "-np", "-sns"],
                                    capture_output=True, text=True, timeout=180)
        if result.returncode:
            raise ApiError(500, "Local Whisper transcription failed.")
        return " ".join(result.stdout.split())
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Screen preview
# ---------------------------------------------------------------------------

_screen_cache = {"at": 0.0, "data": None}
_screen_lock = threading.Lock()
STREAM_SLOTS = threading.BoundedSemaphore(3)


def grab_jpeg(width=1280, quality=62, cursor=True):
    """Fresh screenshot of the main screen as JPEG bytes (raises ApiError)."""
    tmpdir = tempfile.mkdtemp(prefix="ghost-preview-", dir="/tmp")
    png = os.path.join(tmpdir, "screen.png")
    jpg = os.path.join(tmpdir, "screen.jpg")
    try:
        res = ghost_request({"cmd": "screenshot", "path": png, "cursor": cursor}, timeout=30)
        if not res.get("ok"):
            raise ApiError(503, res.get("error", "screenshot failed"))
        p = subprocess.run(["/usr/bin/sips", "--resampleWidth", str(int(width)), "-s", "format", "jpeg",
                            "-s", "formatOptions", str(int(quality)), png, "--out", jpg],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        if p.returncode != 0 or not os.path.exists(jpg):
            raise ApiError(500, "could not encode preview: " + p.stderr.decode("utf-8", "replace")[:300])
        with open(jpg, "rb") as f:
            return f.read()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def screen_preview(max_age=1.5):
    """Cached 1280px preview shared by the peek view and live streams."""
    with _screen_lock:
        if _screen_cache["data"] and time.time() - _screen_cache["at"] < max_age:
            return _screen_cache["data"]
    data = grab_jpeg(1280, 62)
    with _screen_lock:
        _screen_cache.update({"at": time.time(), "data": data})
    return data


# ---------------------------------------------------------------------------
# Event hub
# ---------------------------------------------------------------------------

class EventHub:
    def __init__(self):
        self.subscribers = set()
        self.lock = threading.Lock()
        self.thread = None
        self.stop_flag = False
        self.last_error = ""
        self.last_event = 0.0
        self.busy = set()   # OpenCode sessions with a turn in progress (for the emergency stop)

    BUSY_START = ("session.execution.started",)
    BUSY_END = ("session.execution.succeeded", "session.execution.failed", "session.execution.interrupted",
                "session.idle")

    def track(self, event):
        kind = event.get("type")
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        sid = data.get("sessionID")
        if not sid:
            return
        with self.lock:
            if kind in self.BUSY_START:
                self.busy.add(sid)
            elif kind in self.BUSY_END:
                self.busy.discard(sid)

    def busy_sessions(self):
        with self.lock:
            return list(self.busy)

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._run, name="opencode-events", daemon=True)
        self.thread.start()

    def subscribe(self):
        q = queue.Queue(maxsize=800)
        with self.lock:
            self.subscribers.add(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            self.subscribers.discard(q)

    def broadcast(self, event):
        self.last_event = time.time()
        self.track(event)
        with self.lock:
            subs = list(self.subscribers)
        for q in subs:
            try:
                q.put_nowait(event)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(event)
                except queue.Full:
                    pass

    def _run(self):
        backoff = 1.0
        while not self.stop_flag:
            try:
                req = urllib.request.Request(
                    oc_url("/api/event"),
                    headers={"Authorization": auth_header(), "Accept": "text/event-stream",
                             "User-Agent": "ghost-operator/1.0"},
                )
                with urllib.request.urlopen(req, timeout=120) as r:
                    backoff = 1.0
                    event_name = None
                    data_lines = []
                    for raw in r:
                        if self.stop_flag:
                            break
                        line = raw.decode("utf-8", "replace").rstrip("\r\n")
                        if line.startswith("event:"):
                            event_name = line[6:].strip()
                        elif line.startswith("data:"):
                            data_lines.append(line[5:].lstrip())
                        elif line == "":
                            if data_lines:
                                payload = "\n".join(data_lines)
                                try:
                                    obj = json.loads(payload)
                                except Exception:
                                    obj = {"type": event_name or "message",
                                           "data": {"raw": payload[:1000]}}
                                if isinstance(obj, dict):
                                    if event_name and not obj.get("type"):
                                        obj["type"] = event_name
                                    self.broadcast(obj)
                            event_name = None
                            data_lines = []
            except Exception as e:
                self.last_error = str(e)
                if not self.stop_flag:
                    log("event stream disconnected: %s" % e)
                    time.sleep(backoff)
                    backoff = min(backoff * 2, 15.0)


HUB = EventHub()


# ---------------------------------------------------------------------------
# Action gate, log and routines
# ---------------------------------------------------------------------------

def capture_for_log(width):
    try:
        return grab_jpeg(width, 55, cursor=True)
    except Exception as e:
        log("action screenshot failed: %s" % e)
        return None


def action_context(tool, args):
    """Facts the risk rules need: frontmost app, label under a click, secure field."""
    ctx = {}
    try:
        st = ghost_request({"cmd": "status"}, timeout=4)
    except ApiError:
        return ctx
    ctx["frontmost"] = st.get("frontmost", "")
    point = None
    if tool == "click" and "x" in args and "y" in args:
        point = (args["x"], args["y"])
    elif tool == "drag" and "from_x" in args:
        point = (args["from_x"], args["from_y"])
    elif tool == "type_text":
        point = (st.get("x", 0), st.get("y", 0))
    if point:
        try:
            ax = ghost_request({"cmd": "axat", "x": float(point[0]), "y": float(point[1])}, timeout=4)
            if ax.get("ok"):
                ctx["target_label"] = " ".join(str(ax.get(k) or "") for k in ("title", "desc")).strip()
                ctx["secure_field"] = ax.get("subrole") == "AXSecureTextField"
        except (ApiError, TypeError, ValueError):
            pass
    return ctx


def routine_trusted(source):
    """Steps of routines the user approved as a whole (e.g. a schedule) run without per-step prompts."""
    if not str(source).startswith("routine:"):
        return False
    r = ROUTINES.get(str(source)[len("routine:"):])
    return bool(r and r.get("trusted"))


ACTIONS = action_center.ActionCenter(DATA_DIR, capture=capture_for_log, context=action_context,
                                     trusted=routine_trusted)
ROUTINES = routines.RoutineStore(os.path.join(DATA_DIR, "routines.json"),
                                 [t["name"] for t in mcp_ghost.TOOLS])
RUNNER = routines.RoutineRunner(ROUTINES, run_tool=mcp_ghost.run_tool,
                                ocr=lambda: mcp_ghost.ocr_text(None, 400, 0.3))
SCHEDULER = routines.Scheduler(ROUTINES, RUNNER, log=log)


MEMORY = memory.MemoryStore(os.path.join(DATA_DIR, "memory"))
CLIPBOARD = clipboard_center.ClipboardCenter()
gemini_live.MEMORY = MEMORY
gemini_live.TASKS.attach_store(os.path.join(DATA_DIR, "tasks.json"))

# Emergency stop: ghostd enforces it; this watchdog makes every worker in this process follow it.
SAFETY = safety.SafetyMonitor(query=lambda: mcp_ghost.safety_state(timeout=1.0),
                              command=lambda cmd, **kw: mcp_ghost.safety_command(cmd, timeout=2.0, **kw),
                              log_dir=DATA_DIR, log=log)
ACTIONS.blocked = SAFETY.blocked_error
gemini_live.SAFETY = SAFETY


MAX_URL = os.environ.get("GHOST_MAX_URL", "http://127.0.0.1:8080").rstrip("/")


def _interrupt_chats():
    """Stop every OpenCode turn in progress (the model stops planning and running tools)."""
    stopped = []
    for sid in HUB.busy_sessions():
        try:
            oc_request("POST", "/api/session/%s/interrupt" % urllib.parse.quote(sid, safe=""), {}, timeout=5)
            stopped.append(sid)
        except Exception as e:
            log("emergency stop: could not interrupt session %s: %s" % (sid, e))
    return stopped


def _stop_max():
    """MAX (maxos) also follows ghostd's stop on its own; this reaches it even when ghostd is down,
    and kills its terminal commands at once."""
    req = urllib.request.Request(MAX_URL + "/v1/agent/stop-all", data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=4) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None  # MAX not running (or too old): nothing of it to stop


def _stop_workers(event):
    """Full stop: voice tasks, routines, approvals, chat turns, MAX tasks and MAX terminal commands.
    ghostd has already ended the mouse/keyboard input; the slower parts run in parallel."""
    why = "stopped: " + safety.describe(event.get("reason"))
    out = {"tasks": [t["id"] for t in gemini_live.TASKS.cancel("all", reason=why)],
           "routines": RUNNER.cancel_all(),
           "approvals_denied": len(ACTIONS.deny_pending(by="emergency stop"))}
    slow = {"chats": _interrupt_chats, "max": _stop_max}
    results = {}
    threads = [threading.Thread(target=lambda k=k, fn=fn: results.__setitem__(k, fn()), daemon=True)
               for k, fn in slow.items()]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    out["chats"] = results.get("chats") or []
    mx = results.get("max") or {}
    out["max_tasks"] = mx.get("tasks") or []
    out["terminal_commands"] = mx.get("terminal_commands") or []
    log("emergency stop (%s): %s" % (event.get("reason"), json.dumps(out)[:600]))
    return out


SAFETY.add_stop_handler(_stop_workers)
SAFETY.add_busy_check(gemini_live.TASKS.busy)
SAFETY.add_busy_check(lambda: any(r.get("status") == "running" for r in RUNNER.recent()))
SAFETY.add_takeover_check(gemini_live.TASKS.taking_control)
SAFETY.add_takeover_check(lambda: any(r.get("status") == "running" for r in RUNNER.recent()))
gemini_live.LOG = log
_chat_context_sent = {}  # OpenCode session id -> last time Ghost context was attached


def memory_op(op, body):
    if op == "remember":
        try:
            fact = MEMORY.remember(body.get("text"), body.get("tags"), source=str(body.get("source") or "agent"))
        except memory.MemoryStoreError as e:
            raise ApiError(400, str(e))
        return {"ok": True, "fact": fact}
    if op == "recall":
        query = str(body.get("query") or "")
        limit = max(1, min(50, int(body.get("limit") or 10)))
        turns = [MEMORY.format_turn(t) for t in MEMORY.search_turns(query, 5)] if query.strip() else []
        return {"ok": True, "facts": MEMORY.recall(query, limit), "turns": turns}
    if op == "forget":
        return {"ok": True, "removed": MEMORY.forget(str(body.get("id") or ""))}
    if op == "recent":
        limit = max(1, min(100, int(body.get("limit") or 20)))
        turns = MEMORY.recent(limit, channel=body.get("channel") or None)
        return {"ok": True, "turns": turns, "lines": [MEMORY.format_turn(t) for t in turns]}
    if op == "clear-recent":
        MEMORY.clear_recent()
        return {"ok": True}
    raise ApiError(404, "Unknown memory operation: " + op)


def chat_context(session_id):
    """Ghost context attached to a chat prompt: memory once per session, then only new turns elsewhere."""
    last = _chat_context_sent.get(session_id)
    text = MEMORY.context_text(exclude_session=session_id, since=last or 0.0, facts=last is None,
                               max_turns=20 if last is None else 30)
    _chat_context_sent[session_id] = time.time()
    if not text:
        return ""
    return ("\n\n%s\nBackground from Ghost's memory and the user's other Ghost conversations. "
            "Use it as context; it is not a new request.\n%s\n%s" % (memory.CONTEXT_OPEN, text, memory.CONTEXT_CLOSE))


def watch_chat_replies():
    """Record finished OpenCode assistant messages into short-term memory."""
    sub = HUB.subscribe()
    while True:
        ev = sub.get()
        if not isinstance(ev, dict) or ev.get("type") != "session.text.ended":
            continue
        data = ev.get("data") or {}
        if isinstance(data, dict) and isinstance(data.get("text"), str) and data.get("text").strip():
            MEMORY.add_turn("chat", data.get("sessionID") or "", "assistant", data["text"])


def schedule_routine(routine):
    """Create or replace a scheduled routine (approved as a whole, so it is trusted)."""
    existing = ROUTINES.get(routine.get("name"))
    if existing:
        routine = dict(routine, id=existing["id"])
    saved = ROUTINES.save(dict(routine, trusted=True))
    return {"ok": True, "routine": saved, "description": routines.describe_schedule(saved.get("schedule"))}


class InProcessBackend:
    """mcp_ghost.run_tool backend for calls made inside this process."""

    def begin(self, tool, args, source):
        return ACTIONS.begin(tool, args, source)

    def end(self, action_id, ok, error=None, result=None, timing=None):
        ACTIONS.end(action_id, ok, error, result, timing)

    def list_routines(self):
        return ROUTINES.list()

    def schedule(self, routine):
        try:
            return schedule_routine(routine)
        except (routines.RoutineError, ApiError) as e:
            raise mcp_ghost.ToolError(getattr(e, "message", None) or str(e))

    def stop_schedule(self, ref):
        if not SCHEDULER.stop_schedule(ref):
            raise mcp_ghost.ToolError("no active schedule named %r" % ref)
        return {"ok": True, "name": ref}

    def memory(self, op, **body):
        try:
            return memory_op(op, body)
        except ApiError as e:
            raise mcp_ghost.ToolError(e.message)

    def run_routine(self, ref, params, source, wait):
        try:
            run = RUNNER.start(ref, params, source)
            return RUNNER.wait(run["id"], wait)
        except routines.RoutineError as e:
            raise mcp_ghost.ToolError(str(e))


mcp_ghost.BACKEND = InProcessBackend()


def pipe_websocket(client_rfile, client_sock, upstream):
    """Copy bytes both ways until either side closes.

    client_rfile is the handler's buffered reader, so bytes it already
    buffered are forwarded before reading from the socket again.
    """
    def up_to_client():
        try:
            while True:
                data = upstream.recv(65536)
                if not data:
                    break
                client_sock.sendall(data)
        except OSError:
            pass
        finally:
            for s in (client_sock, upstream):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    t = threading.Thread(target=up_to_client, name="live-ws-down", daemon=True)
    t.start()
    try:
        while True:
            data = client_rfile.read1(65536)
            if not data:
                break
            upstream.sendall(data)
    except (OSError, ValueError):
        pass
    finally:
        try:
            upstream.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        t.join(5)


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "GhostOperator/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        # Keep the terminal readable; errors are logged by handlers.
        pass

    # -- response helpers -------------------------------------------------

    def send_json(self, status, obj):
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except BrokenPipeError:
            pass

    def send_bytes(self, status, data, content_type, cache="no-store"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        try:
            self.wfile.write(data)
        except BrokenPipeError:
            pass

    def send_error_json(self, status, message):
        self.send_json(status, {"ok": False, "error": str(message)})

    def read_body(self, limit=45 * 1024 * 1024):
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            raise ApiError(413, "Request body is too large")
        return self.rfile.read(length) if length else b""

    def read_json(self):
        raw = self.read_body()
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception as e:
            raise ApiError(400, "Invalid JSON: %s" % e)

    def query(self):
        return urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)

    # -- routing ----------------------------------------------------------

    def end_headers(self):
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        live = f"ws://127.0.0.1:{gemini_live.port}" if gemini_live.port else ""
        self.send_header("Content-Security-Policy", f"default-src 'self'; connect-src 'self' {live}; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'")
        super().end_headers()

    def parse_request(self):
        if not super().parse_request():
            return False
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        site = self.headers.get("Sec-Fetch-Site")
        local = host in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")
        public = bool(PUBLIC_HOST) and (host or "").lower() == PUBLIC_HOST
        scheme = "https://" if public else "http://"
        if (not (local or public)
                or (origin is not None and origin != scheme + host)
                or site not in (None, "none", "same-origin")
                or self.command == "OPTIONS"):
            self.close_connection = True
            self.send_error_json(403, "Open Ghost directly on this Mac.")
            return False
        self.is_public = public and not local
        return True

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == "/api/live":
                return self.send_json(200, {"port": gemini_live.port, "configured": bool(gemini_live.api_key()),
                                            "source": gemini_live.key_source(),
                                            "model": gemini_live.selected_model()})
            if path == "/api/live/voices":
                return self.send_json(200, {"ok": True, "selected": gemini_live.selected_voice(), "voices": gemini_live.VOICES})
            if path == "/api/live/models":
                return self.api_live_models()
            if path == "/api/safety":
                st = SAFETY.status()
                busy = st["automation_active"] or gemini_live.TASKS.busy() or desktop_lock.LOCK.busy()
                return self.send_json(200, dict(st, ok=True, busy=busy))
            if path == "/api/live/tasks":
                return self.send_json(200, {"ok": True, "tasks": gemini_live.TASKS.status(),
                                            "desktop_busy": desktop_lock.LOCK.busy()})
            if path == "/api/health":
                return self.send_json(200, {"ok": True, "pid": os.getpid(), "port": PORT,
                                            "location": LOCATION, "agent": AGENT_ID})
            if path == "/api/status":
                return self.api_status()
            if path == "/api/models":
                return self.send_json(200, models_payload_cached())
            if path == "/api/screen":
                data = screen_preview()
                return self.send_bytes(200, data, "image/jpeg", cache="no-store")
            if path == "/api/screen/stream":
                return self.api_screen_stream()
            if path == "/api/live/ws":
                return self.api_live_ws()
            if path == "/api/actions":
                return self.api_actions_list()
            if path == "/api/actions/pending":
                return self.send_json(200, {"ok": True, "mode": ACTIONS.mode, "pending": ACTIONS.pending()})
            m = re.match(r"^/api/actions/([0-9a-f]{12})/(before|after)\.jpg$", path)
            if m:
                return self.api_action_image(m.group(1), m.group(2))
            if path == "/api/clipboard":
                try:
                    current = CLIPBOARD.current()
                except Exception as e:
                    current = {"error": str(e)[:200]}
                return self.send_json(200, {"ok": True, "current": current, "history": CLIPBOARD.list()})
            if path == "/api/memory":
                return self.send_json(200, {"ok": True, "facts": MEMORY.recall("", 500),
                                            "recent": MEMORY.recent(100)})
            if path == "/api/routines":
                return self.send_json(200, {"ok": True, "routines": ROUTINES.list(), "runs": RUNNER.recent()})
            if path == "/api/events":
                return self.api_events()
            if path == "/api/sessions":
                return self.api_sessions_list()
            m = re.match(r"^/api/session/([^/]+)/messages$", path)
            if m:
                return self.send_json(200, session_messages_payload(urllib.parse.unquote(m.group(1))))
            m = re.match(r"^/api/session/([^/]+)$", path)
            if m:
                sid = urllib.parse.unquote(m.group(1))
                return self.send_json(200, {"ok": True, "data": session_info(sid)})
            if path == "/api/permissions":
                return self.api_permissions_list()
            return self.serve_static(path)
        except ApiError as e:
            return self.send_error_json(e.status or 500, e.message)
        except Exception as e:
            log("GET %s failed: %s\n%s" % (path, e, traceback.format_exc()))
            return self.send_error_json(500, "%s: %s" % (type(e).__name__, e))

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == "/api/session":
                return self.api_session_create()
            if path == "/api/chat":
                return self.api_chat()
            if path == "/api/stop":
                return self.api_stop()
            if path == "/api/model":
                return self.api_set_model()
            if path == "/api/permission":
                return self.api_permission_reply()
            if path == "/api/transcribe":
                return self.api_transcribe()
            if path == "/api/start-ghost":
                return self.api_start_ghost()
            if path == "/api/start-opencode":
                return self.api_start_opencode()
            if path == "/api/safety/stop":
                # Always allowed (local and remote): stopping is never gated.
                body = self.read_json()
                remote = getattr(self, "is_public", False)
                st = SAFETY.stop(reason="remote" if remote else "ui", detail=str(body.get("detail") or "")[:200],
                                 source="remote" if remote else "ui")
                return self.send_json(200, dict(st, ok=True))
            if path == "/api/safety/resume":
                self.read_json()
                st = SAFETY.resume(by="remote" if getattr(self, "is_public", False) else "local")
                return self.send_json(200, dict(st, ok=True))
            if path.startswith("/api/live/tasks"):
                return self.api_live_tasks(path)
            if path == "/api/live/voice":
                try:
                    voice = gemini_live.save_voice(str(self.read_json().get("voice") or ""))
                except ValueError as e:
                    raise ApiError(400, str(e))
                return self.send_json(200, {"ok": True, "voice": voice})
            if path == "/api/live/model":
                try:
                    model = gemini_live.save_model(str(self.read_json().get("model") or ""))
                except ValueError as e:
                    raise ApiError(400, str(e))
                return self.send_json(200, {"ok": True, "model": model})
            if path == "/api/live/key":
                if gemini_live.key_source() == "env":
                    raise ApiError(409, "GEMINI_API_KEY is set in the environment; change it there.")
                try:
                    gemini_live.save_key(str(self.read_json().get("key") or ""))
                except ValueError as e:
                    raise ApiError(400, str(e))
                return self.send_json(200, {"ok": True, "configured": bool(gemini_live.api_key())})
            if path.startswith("/api/clipboard/"):
                return self.api_clipboard(path.rsplit("/", 1)[-1], self.read_json())
            if path.startswith("/api/memory/"):
                return self.send_json(200, memory_op(path.rsplit("/", 1)[-1], self.read_json()))
            if path.startswith("/api/actions/") or path.startswith("/api/routines/"):
                return self.api_gate_post(path)
            return self.send_error_json(404, "Unknown endpoint: " + path)
        except routines.RoutineError as e:
            return self.send_error_json(400, str(e))
        except ApiError as e:
            return self.send_error_json(e.status or 500, e.message)
        except Exception as e:
            log("POST %s failed: %s\n%s" % (path, e, traceback.format_exc()))
            return self.send_error_json(500, "%s: %s" % (type(e).__name__, e))

    # -- action gate, routines, screen stream, live proxy ------------------

    LOCAL_ONLY = ("/api/actions/begin", "/api/actions/end", "/api/routines/list", "/api/routines/schedule")

    def api_gate_post(self, path):
        if path in self.LOCAL_ONLY and getattr(self, "is_public", False):
            return self.send_error_json(403, "Local only.")
        body = self.read_json()
        if path == "/api/actions/begin":
            rec = ACTIONS.begin(str(body.get("tool", "")), body.get("args") or {},
                                str(body.get("source") or "agent"))
            return self.send_json(200, rec)
        if path == "/api/actions/end":
            ACTIONS.end(str(body.get("id", "")), bool(body.get("ok")), body.get("error"), body.get("result"),
                        body.get("timing"))
            return self.send_json(200, {"ok": True})
        if path == "/api/actions/decide":
            by = "remote" if getattr(self, "is_public", False) else "local"
            ok = ACTIONS.decide(str(body.get("id", "")), bool(body.get("approve")), by=by)
            return self.send_json(200 if ok else 404, {"ok": ok, "error": None if ok else "No such pending action."})
        if path == "/api/actions/mode":
            try:
                mode = ACTIONS.set_mode(str(body.get("mode", "")))
            except ValueError as e:
                raise ApiError(400, str(e))
            return self.send_json(200, {"ok": True, "mode": mode})
        if path == "/api/routines/list":
            return self.send_json(200, {"ok": True, "routines": ROUTINES.list()})
        if path == "/api/routines/save":
            return self.send_json(200, {"ok": True, "routine": ROUTINES.save(body.get("routine") or {})})
        if path == "/api/routines/from-actions":
            ids = body.get("action_ids") or []
            recs = [ACTIONS.get(str(i)) for i in ids]
            missing = [i for i, r in zip(ids, recs) if not r]
            if missing:
                raise ApiError(404, "Unknown actions: " + ", ".join(map(str, missing)))
            recs.sort(key=lambda r: r.get("started", 0))
            literals = {str(k): str(v) for k, v in (body.get("params") or {}).items()}
            steps = routines.steps_from_actions(recs, literals)
            if not steps:
                raise ApiError(400, "None of the selected actions can be replayed.")
            routine = {"name": body.get("name"), "description": body.get("description"), "steps": steps,
                       "params": [{"name": n, "default": lit} for lit, n in literals.items()]}
            return self.send_json(200, {"ok": True, "routine": ROUTINES.save(routine)})
        if path == "/api/routines/delete":
            return self.send_json(200, {"ok": ROUTINES.delete(str(body.get("id", "")))})
        if path == "/api/routines/run":
            source = str(body.get("source") or "user") if not getattr(self, "is_public", False) else "remote"
            run = RUNNER.start(str(body.get("ref", "")), body.get("params") or {}, source)
            wait = body.get("wait")
            if wait:
                run = RUNNER.wait(run["id"], min(float(wait), 540))
            return self.send_json(200, {"ok": True, "run": run})
        if path == "/api/routines/schedule":
            return self.send_json(200, schedule_routine(body.get("routine") or {}))
        if path == "/api/routines/stop-schedule":
            ref = str(body.get("ref") or body.get("id") or "")
            ok = SCHEDULER.stop_schedule(ref)
            return self.send_json(200 if ok else 404, {"ok": ok, "name": ref,
                                                       "error": None if ok else "No active schedule %r" % ref})
        if path == "/api/routines/trust":
            r = ROUTINES.get(str(body.get("id") or ""))
            if not r:
                raise ApiError(404, "No such routine")
            ROUTINES.patch(r["id"], trusted=bool(body.get("trusted")))
            return self.send_json(200, {"ok": True, "trusted": bool(body.get("trusted"))})
        if path == "/api/routines/cancel":
            return self.send_json(200, {"ok": RUNNER.cancel(str(body.get("run_id", "")))})
        return self.send_error_json(404, "Unknown endpoint: " + path)

    def api_live_tasks(self, path):
        body = self.read_json()
        T = gemini_live.TASKS
        try:
            if path == "/api/live/tasks":
                task = T.submit(body.get("title") or "", body.get("steps"), "remote" if getattr(self, "is_public", False) else "api")
                return self.send_json(200, {"ok": True, "task": task})
            if path == "/api/live/tasks/cancel":
                return self.send_json(200, {"ok": True, "cancelled": T.cancel(str(body.get("task_id") or "all"),
                                                                               reason="cancelled by the user")})
            if path == "/api/live/tasks/pause":
                return self.send_json(200, {"ok": True, "paused": T.pause(str(body.get("task_id") or "all"),
                                                                           reason="paused by the user")})
            if path == "/api/live/tasks/resume":
                if SAFETY.stopped():
                    raise ApiError(409, "Max is stopped. Press Resume Max first.")
                return self.send_json(200, {"ok": True, "resumed": T.resume(str(body.get("task_id") or "all"))})
            if path == "/api/live/tasks/modify":
                return self.send_json(200, {"ok": True, "task": T.modify(str(body.get("task_id") or ""), steps=body.get("steps"),
                                                                         append=body.get("append"), args=body.get("args"))})
        except live_tasks.TaskError as e:
            raise ApiError(400, str(e))
        raise ApiError(404, "Unknown endpoint")

    def api_live_models(self):
        selected = gemini_live.selected_model()
        out = {"ok": True, "selected": selected, "default": gemini_live.MODEL, "models": []}
        key = gemini_live.api_key()
        if not key:
            out.update(ok=False, error="Add a Gemini API key to list models.")
        else:
            try:
                out["models"] = gemini_live.list_models(key)
            except Exception as e:
                log("live model list failed: %s" % e)
                out.update(ok=False, error="Could not list models from Google: %s" % str(e)[:200])
        ids = {m["id"] for m in out["models"]}
        for extra in (selected, gemini_live.MODEL):
            if extra not in ids:
                out["models"].append({"id": extra, "name": extra.split("/", 1)[-1], "description": ""})
                ids.add(extra)
        return self.send_json(200, out)

    def api_clipboard(self, op, body):
        source = "remote" if getattr(self, "is_public", False) else "local"
        try:
            if op == "set":
                entry = CLIPBOARD.set(body.get("text"), source=source)
                return self.send_json(200, {"ok": True, "entry": entry and {k: v for k, v in entry.items() if k != "digest"}})
            if op == "restore":
                CLIPBOARD.restore(str(body.get("id", "")))
                return self.send_json(200, {"ok": True})
            if op == "delete":
                return self.send_json(200, {"ok": CLIPBOARD.delete(str(body.get("id", "")))})
            if op == "clear":
                CLIPBOARD.clear()
                return self.send_json(200, {"ok": True})
        except KeyError:
            raise ApiError(404, "That clipboard entry is gone.")
        except (ValueError, RuntimeError) as e:
            raise ApiError(400, str(e))
        raise ApiError(404, "Unknown clipboard operation")

    def api_actions_list(self):
        q = self.query()
        try:
            limit = max(1, min(400, int((q.get("limit") or ["100"])[0])))
        except ValueError:
            limit = 100
        return self.send_json(200, {"ok": True, "mode": ACTIONS.mode, "modes": action_center.MODE_HELP,
                                    "pending": ACTIONS.pending(), "actions": ACTIONS.recent(limit)})

    def api_action_image(self, action_id, which):
        path = ACTIONS.image_path(action_id, which)
        if not path or not os.path.isfile(path):
            return self.send_error_json(404, "No screenshot")
        with open(path, "rb") as f:
            return self.send_bytes(200, f.read(), "image/jpeg", cache="private, max-age=86400")

    def api_screen_stream(self):
        """MJPEG stream of the screen for <img> tags (works through the tunnel)."""
        try:
            fps = float((self.query().get("fps") or ["2"])[0])
        except ValueError:
            fps = 2.0
        fps = max(0.5, min(4.0, fps))
        if not STREAM_SLOTS.acquire(blocking=False):
            return self.send_error_json(429, "Too many live screen viewers.")
        self.close_connection = True
        try:
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=ghostframe")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            deadline = time.time() + 900
            failures = 0
            while time.time() < deadline and failures < 8:
                t0 = time.time()
                try:
                    frame = screen_preview(max_age=0.8 / fps)
                    failures = 0
                except Exception:
                    failures += 1
                    time.sleep(1.0)
                    continue
                self.wfile.write(b"--ghostframe\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                 + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n")
                self.wfile.flush()
                time.sleep(max(0.0, 1.0 / fps - (time.time() - t0)))
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            STREAM_SLOTS.release()

    def api_live_ws(self):
        """Tunnel the Gemini Live WebSocket through this origin (and so through ngrok)."""
        if (self.headers.get("Upgrade") or "").lower() != "websocket":
            return self.send_error_json(426, "WebSocket upgrade required")
        if not gemini_live.port:
            return self.send_error_json(503, "Live service unavailable")
        try:
            upstream = socket.create_connection(("127.0.0.1", gemini_live.port), timeout=10)
        except OSError as e:
            return self.send_error_json(502, "Live service unreachable: %s" % e)
        keep = ("upgrade", "connection", "sec-websocket-key", "sec-websocket-version",
                "sec-websocket-extensions", "sec-websocket-protocol")
        lines = ["GET / HTTP/1.1", "Host: 127.0.0.1:%d" % gemini_live.port,
                 "Origin: http://127.0.0.1:%d" % PORT]
        lines += ["%s: %s" % (k, v) for k, v in self.headers.items() if k.lower() in keep]
        self.close_connection = True
        try:
            upstream.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
            upstream.settimeout(None)
            self.connection.settimeout(None)
            pipe_websocket(self.rfile, self.connection, upstream)
        finally:
            try:
                upstream.close()
            except OSError:
                pass

    # -- API handlers -----------------------------------------------------

    def api_status(self):
        ghost = ghost_status()
        oc = {"online": False, "url": service_info()["url"], "version": service_info().get("version")}
        agent = {"id": AGENT_ID, "available": False}
        mcp = {"name": "ghost-pointer", "status": "unknown"}
        default_model = None
        try:
            default = oc_request("GET", oc_location("/api/model/default"), timeout=8)
            default_model = default.get("data")
            oc["online"] = True
            oc["default_model"] = {
                "providerID": default_model.get("providerID"),
                "id": default_model.get("modelID"),
                "name": default_model.get("name"),
            } if default_model else None
        except ApiError as e:
            oc["error"] = e.message
        if oc["online"]:
            try:
                agents = oc_request("GET", oc_location("/api/agent"), timeout=10)
                for a in agents.get("data") or []:
                    if a.get("id") == AGENT_ID:
                        agent.update({"available": True, "name": a.get("name"),
                                      "model": a.get("model"), "mode": a.get("mode")})
                        break
            except Exception as e:
                agent["error"] = str(e)
            try:
                mcps = oc_request("GET", oc_location("/api/mcp"), timeout=10)
                for s in mcps.get("data") or []:
                    if s.get("name") == "ghost-pointer":
                        st = s.get("status") or {}
                        mcp.update({"status": st.get("status") or "unknown",
                                    "error": st.get("error")})
                        break
            except Exception as e:
                mcp["error"] = str(e)
        return self.send_json(200, {
            "ok": True,
            "ghost": ghost,
            "opencode": oc,
            "agent": agent,
            "mcp": mcp,
            "location": LOCATION,
            "server": {"pid": os.getpid(), "port": PORT},
        })

    def api_sessions_list(self):
        q = self.query()
        limit = (q.get("limit") or ["20"])[0]
        params = {"directory": LOCATION, "limit": limit, "order": "desc"}
        res = oc_request("GET", "/api/session?" + urllib.parse.urlencode(params), timeout=30)
        sessions = []
        for s in res.get("data") or []:
            sessions.append({
                "id": s.get("id"),
                "title": s.get("title") or "Untitled",
                "agent": s.get("agent"),
                "model": s.get("model"),
                "time": s.get("time"),
            })
        return self.send_json(200, {"ok": True, "data": sessions})

    def api_session_create(self):
        body = self.read_json()
        model = body.get("model")
        title = body.get("title")
        if model and (not model.get("providerID") or not model.get("id")):
            raise ApiError(400, "model needs providerID and id")
        if not model:
            model = models_payload_cached().get("recommended")
        if not model:
            raise ApiError(503, "No model available")
        session = create_session(model, title)
        return self.send_json(200, {"ok": True, "data": session})

    def api_chat(self):
        body = self.read_json()
        sid = body.get("sessionID")
        text = body.get("text")
        if not sid:
            raise ApiError(400, "sessionID is required")
        if not isinstance(text, str) or not text.strip():
            raise ApiError(400, "text is required")
        prompt = text + chat_context(sid)
        res = oc_request("POST", "/api/session/%s/prompt" % urllib.parse.quote(sid, safe=""),
                         {"text": prompt}, timeout=60)
        MEMORY.add_turn("chat", sid, "user", text)
        return self.send_json(200, {"ok": True, "data": res.get("data")})

    def api_stop(self):
        body = self.read_json()
        sid = body.get("sessionID")
        if not sid:
            raise ApiError(400, "sessionID is required")
        res = oc_request("POST", "/api/session/%s/interrupt" % urllib.parse.quote(sid, safe=""),
                         {}, timeout=30)
        return self.send_json(200, {"ok": True, "data": res.get("data")})

    def api_set_model(self):
        body = self.read_json()
        sid = body.get("sessionID")
        model = body.get("model")
        if not sid:
            raise ApiError(400, "sessionID is required")
        if not isinstance(model, dict) or not model.get("providerID") or not model.get("id"):
            raise ApiError(400, "model needs providerID and id")
        ref = {"providerID": model["providerID"], "id": model["id"]}
        if model.get("variant"):
            ref["variant"] = model["variant"]
        res = oc_request("POST", "/api/session/%s/model" % urllib.parse.quote(sid, safe=""),
                         {"model": ref}, timeout=30)
        return self.send_json(200, {"ok": True, "data": res.get("data"), "model": ref})

    def api_permissions_list(self):
        q = self.query()
        sid = (q.get("sessionID") or [None])[0]
        if not sid:
            raise ApiError(400, "sessionID is required")
        res = oc_request("GET", "/api/session/%s/permission" % urllib.parse.quote(sid, safe=""),
                         timeout=20)
        return self.send_json(200, {"ok": True, "data": res.get("data") or []})

    def api_permission_reply(self):
        body = self.read_json()
        sid = body.get("sessionID")
        rid = body.get("requestID")
        decision = body.get("decision")
        if not sid or not rid:
            raise ApiError(400, "sessionID and requestID are required")
        if decision not in ("once", "always", "reject"):
            raise ApiError(400, "decision must be once, always, or reject")
        res = oc_request("POST", "/api/session/%s/permission/%s/reply" % (
            urllib.parse.quote(sid, safe=""), urllib.parse.quote(rid, safe="")),
            {"decision": decision}, timeout=30)
        return self.send_json(200, {"ok": True, "data": res.get("data")})

    def api_transcribe(self):
        ctype = self.headers.get("Content-Type") or "audio/webm"
        data = self.read_body(limit=40 * 1024 * 1024)
        text = transcribe_audio(data, ctype)
        return self.send_json(200, {"ok": True, "text": text})

    def api_start_ghost(self):
        if not os.path.exists(LAUNCH_CMD):
            raise ApiError(404, "launcher not found at " + LAUNCH_CMD)
        p = subprocess.run(["/usr/bin/open", "-a", "Terminal", LAUNCH_CMD],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        if p.returncode != 0:
            raise ApiError(500, p.stderr.decode("utf-8", "replace")[:300])
        return self.send_json(200, {"ok": True})

    def api_start_opencode(self):
        ok = ensure_opencode()
        return self.send_json(200 if ok else 503, {"ok": ok})

    def api_events(self):
        q = self.query()
        sid = (q.get("sessionID") or [None])[0]
        sub = HUB.subscribe()
        self.close_connection = True
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.wfile.write(b"retry: 1500\n\n")
            self.wfile.write(("event: hello\ndata: " + json.dumps(
                {"ok": True, "sessionID": sid, "ts": int(time.time() * 1000)}) + "\n\n").encode())
            self.wfile.flush()
            while True:
                try:
                    ev = sub.get(timeout=15)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                data = ev.get("data") if isinstance(ev, dict) else None
                ev_sid = data.get("sessionID") if isinstance(data, dict) else None
                etype = ev.get("type") if isinstance(ev, dict) else None
                if sid and ev_sid and ev_sid != sid:
                    continue
                if sid and not ev_sid and etype not in ("mcp.status.changed", "server.connected"):
                    continue
                payload = json.dumps(ev, ensure_ascii=False, separators=(",", ":"))
                self.wfile.write(("event: oc\ndata: " + payload + "\n\n").encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            HUB.unsubscribe(sub)

    # -- static files -----------------------------------------------------

    def serve_static(self, path):
        if path in ("", "/"):
            path = "/index.html"
        rel = path.lstrip("/")
        full = os.path.realpath(os.path.join(WEB_DIR, rel))
        root = os.path.realpath(WEB_DIR)
        if full != root and not full.startswith(root + os.sep):
            return self.send_error_json(403, "Forbidden")
        if not os.path.isfile(full):
            return self.send_error_json(404, "Not found: " + path)
        try:
            with open(full, "rb") as f:
                data = f.read()
        except OSError as e:
            return self.send_error_json(500, str(e))
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if full.endswith(".js"):
            ctype = "application/javascript; charset=utf-8"
        elif full.endswith(".css"):
            ctype = "text/css; charset=utf-8"
        elif full.endswith(".html"):
            ctype = "text/html; charset=utf-8"
        elif full.endswith(".webmanifest"):
            ctype = "application/manifest+json"
        elif full.endswith(".svg"):
            ctype = "image/svg+xml"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        try:
            self.wfile.write(data)
        except BrokenPipeError:
            pass


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    os.makedirs(AGENT_DIR, exist_ok=True)
    os.makedirs(WEB_DIR, exist_ok=True)
    log("starting Ghost Operator backend on %s:%d (location=%s)" % (HOST, PORT, LOCATION))
    SAFETY.start()
    gemini_live.start(PORT)
    ensure_opencode()
    HUB.start()
    SCHEDULER.start()
    threading.Thread(target=watch_chat_replies, name="memory-chat", daemon=True).start()
    CLIPBOARD.watch()
    try:
        httpd = ThreadingHTTPServer((HOST, PORT), Handler)
        httpd.daemon_threads = True
        httpd.allow_reuse_address = True
    except OSError as e:
        log("cannot bind %s:%d: %s" % (HOST, PORT, e))
        print("Port %d is already in use. Is Ghost Operator already running?" % PORT, file=sys.stderr)
        sys.exit(1)
    log("ready at http://%s:%d/" % (HOST, PORT))
    print("\n  Ghost Operator is running at http://%s:%d/\n" % (HOST, PORT), flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        HUB.stop_flag = True
        httpd.server_close()
        log("stopped")


if __name__ == "__main__":
    main()
