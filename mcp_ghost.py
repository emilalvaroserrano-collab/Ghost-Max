#!/usr/bin/env python3
"""
Ghost Pointer MCP server for OpenCode.

A small, dependency-free MCP stdio server that exposes the macOS Ghost Pointer
daemon (mouse, keyboard, scroll, OCR, screenshots, windows) as structured tools.
It runs locally on the Mac and talks to ghostd over ~/.ghostpointer/ghost.sock.

Protocol: MCP JSON-RPC 2.0 over stdio (newline-delimited JSON; Content-Length
framing is also accepted for compatibility).
"""

import base64
import hashlib
import json
import os
import re
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

HOME = os.path.expanduser("~")
BASE = os.path.join(HOME, ".ghostpointer")
SOCK = os.path.join(BASE, "ghost.sock")
LOG = os.path.join(BASE, "agent", "mcp.log")
SIPS = "/usr/bin/sips"
OPEN = "/usr/bin/open"
FFMPEG_CANDIDATES = [
    "/opt/homebrew/bin/ffmpeg",
    "/usr/local/bin/ffmpeg",
    "ffmpeg",
]


def log(msg):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + str(msg) + "\n")
    except Exception:
        pass


class ToolError(Exception):
    pass


class InputHalted(ToolError):
    """ghostd stopped or refused input: the user pressed Escape / the stop button, took over the
    mouse or keyboard, focus left the target window, or the task was cancelled. The task must end;
    never retry it automatically."""
    halt = True

    def __init__(self, res):
        res = res if isinstance(res, dict) else {}
        super().__init__(res.get("error") or "Max is stopped.")
        self.reason = res.get("reason") or "stopped"
        self.latched = bool(res.get("stopped"))
        self.typed = res.get("typed")


# ---------------------------------------------------------------------------
# ghostd transport
# ---------------------------------------------------------------------------

def daemon(req, timeout=180):
    """Send one JSON command to ghostd and return its JSON reply."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(SOCK)
        s.sendall((json.dumps(req, separators=(",", ":")) + "\n").encode("utf-8"))
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
            if len(buf) > 50_000_000:
                raise ToolError("ghostd response too large")
        if not buf:
            raise ToolError("ghostd closed the connection")
        line = buf.split(b"\n", 1)[0].decode("utf-8", "replace")
        res = json.loads(line)
        if isinstance(res, dict) and not res.get("ok") and (res.get("stopped") or res.get("aborted")):
            raise InputHalted(res)
        return res
    except (socket.error, OSError) as e:
        raise ToolError("ghostd is not running (cannot connect to %s): %s" % (SOCK, e))
    finally:
        try:
            s.close()
        except Exception:
            pass


def safety_state(timeout=2.0):
    """ghostd's safety state ({"stopped", "reason", "stop_seq", "running", ...}), or None when ghostd
    is unreachable or too old to have one."""
    try:
        res = daemon({"cmd": "safety"}, timeout=timeout)
    except ToolError:
        return None
    return res.get("safety") if isinstance(res, dict) and res.get("ok") else None


def safety_command(cmd, timeout=3.0, **kw):
    """estop / arm / abort / busy. Returns the reply or None when ghostd is unreachable."""
    try:
        return daemon(dict(kw, cmd=cmd), timeout=timeout)
    except ToolError:
        return None


def abort_input(reason="cancelled"):
    """End the desktop command in progress (no latch): used when a task is cancelled."""
    return safety_command("abort", reason=reason)


def need_ok(res, context):
    if not isinstance(res, dict) or not res.get("ok"):
        msg = res.get("error") if isinstance(res, dict) else None
        raise ToolError(context + (": " + str(msg) if msg else ""))
    return res


def call_ghost(req, context, timeout=180):
    return need_ok(daemon(req, timeout=timeout), context)


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def num(args, name, default=None, minimum=None, maximum=None):
    if name not in args or args.get(name) is None:
        if default is None:
            raise ToolError("missing required number: " + name)
        return default
    try:
        v = float(args[name])
    except (TypeError, ValueError):
        raise ToolError("%s must be a number" % name)
    if minimum is not None and v < minimum:
        raise ToolError("%s must be >= %s" % (name, minimum))
    if maximum is not None and v > maximum:
        raise ToolError("%s must be <= %s" % (name, maximum))
    return v


def int_arg(args, name, default, minimum=None, maximum=None):
    v = int(round(num(args, name, default, minimum, maximum)))
    return v


def str_arg(args, name, default=""):
    v = args.get(name, default)
    return v if isinstance(v, str) else str(v)


def bool_arg(args, name, default=False):
    v = args.get(name, default)
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return default


def point_arg(args, name):
    """Accept [x,y] for a point argument."""
    v = args.get(name)
    if not isinstance(v, (list, tuple)) or len(v) < 2:
        return None
    try:
        return [float(v[0]), float(v[1])]
    except (TypeError, ValueError):
        return None


def region_arg(args):
    v = args.get("region")
    if v is None:
        return None
    if not isinstance(v, (list, tuple)) or len(v) != 4:
        raise ToolError("region must be [x, y, width, height]")
    try:
        return [float(x) for x in v]
    except (TypeError, ValueError):
        raise ToolError("region values must be numbers")


def rnd(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v
    return int(round(f))


# -- desktop focus binding --------------------------------------------------------------------
# Every input action can be tied to the app/window the plan observed. A fresh observation sets
# the expected focus; a coordinate click/type/scroll refuses if the app changed since then.
FOCUS_OBS = {"app": "", "window": "", "at": 0.0}
FOCUS_MAX_AGE = 30.0


def remember_focus(app="", window=""):
    app = str(app or "").strip()
    if app:
        FOCUS_OBS.update(app=app, window=str(window or "").strip(), at=time.time())


def focus_matches(want, current):
    w, c = str(want or "").strip().lower(), str(current or "").strip().lower()
    if not w or not c:
        return True
    return w in c or c in w


def observe_status():
    """Best-effort: refresh the last observed frontmost app without breaking an action."""
    try:
        st = daemon({"cmd": "status"}, timeout=10)
    except Exception:
        return None
    if isinstance(st, dict) and st.get("ok", True) is not False:
        remember_focus(st.get("frontmost") or "")
    return st


def resolve_expected_focus(args):
    app = str_arg(args, "app", "").strip()
    window = str_arg(args, "window", "").strip()
    if app and app.lower() != "front":
        remember_focus(app, window)
        return app, window
    if app.lower() == "front":
        return "", window
    if FOCUS_OBS["app"] and time.time() - FOCUS_OBS["at"] <= FOCUS_MAX_AGE:
        return FOCUS_OBS["app"], window or FOCUS_OBS.get("window", "")
    return "", window


def require_focus(expected_app, tool):
    """Re-check immediately before input. Return the current frontmost app or raise ToolError."""
    if not expected_app:
        return ""
    try:
        st = daemon({"cmd": "status"}, timeout=10)
    except Exception as exc:
        raise ToolError("could not re-check %s focus: %s" % (tool, exc))
    current = (st or {}).get("frontmost") or ""
    if current and not focus_matches(expected_app, current):
        raise ToolError("focus changed from %s to %s before %s; take a fresh screenshot/get_ocr and re-plan."
                        % (expected_app, current, tool))
    return current


def add_focus_fields(req, args, tool):
    app, window = resolve_expected_focus(args)
    require_focus(app, tool)
    if app:
        req["expect_app"] = app
    if window:
        req["expect_window"] = window
    return req


def png_size(path):
    try:
        with open(path, "rb") as f:
            head = f.read(33)
        if len(head) >= 24 and head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR":
            w, h = struct.unpack(">II", head[16:24])
            return int(w), int(h)
    except Exception:
        pass
    return None


def fmt_screen(st):
    screens = st.get("screens") or []
    main = next((s for s in screens if s.get("main")), screens[0] if screens else {})
    return main


def screenshot_content(region=None, include_cursor=False):
    st = need_ok(daemon({"cmd": "status"}), "could not read screen status")
    remember_focus(st.get("frontmost") or "")
    main = fmt_screen(st)
    logical_w = float(main.get("w") or 1728)
    logical_h = float(main.get("h") or 1117)

    req = {"cmd": "screenshot"}
    if region:
        req["region"] = region
        target_w = float(region[2])
    else:
        target_w = logical_w
    if include_cursor:
        req["cursor"] = True

    fd, png = tempfile.mkstemp(prefix="gp-shot-", suffix=".png", dir="/tmp")
    os.close(fd)
    try:
        req["path"] = png
        res = need_ok(daemon(req, timeout=60), "screenshot failed")
        src = res.get("path") or png
        size = png_size(src)
        if not size:
            raise ToolError("screenshot did not produce a readable PNG")
        pw, ph = size
        # Keep the returned image at logical-point scale so coordinates read
        # from the image match click coordinates (Retina screenshots are 2x).
        if target_w <= 0:
            target_w = pw
        target_w = int(round(min(target_w, 1800)))
        fd2, jpg = tempfile.mkstemp(prefix="gp-shot-", suffix=".jpg", dir="/tmp")
        os.close(fd2)
        try:
            proc = subprocess.run(
                [SIPS, "--resampleWidth", str(max(1, target_w)),
                 "-s", "format", "jpeg", "-s", "formatOptions", "72",
                 src, "--out", jpg],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
            )
            if proc.returncode != 0 or not os.path.exists(jpg) or os.path.getsize(jpg) == 0:
                raise ToolError("could not convert screenshot: " + proc.stderr.decode("utf-8", "replace")[:300])
            with open(jpg, "rb") as f:
                b64 = base64.b64encode(f.read()).decode("ascii")
        finally:
            try:
                os.unlink(jpg)
            except OSError:
                pass
        front = st.get("frontmost", "")
        meta = {
            "ok": True,
            "image": "%dx%d px" % (target_w, int(round(target_w * ph / max(1, pw)))),
            "logical_screen": "%dx%d points" % (int(round(logical_w)), int(round(logical_h))),
            "frontmost": front,
            "pointer": {"x": rnd(st.get("x", 0)), "y": rnd(st.get("y", 0))},
            "note": "Image pixels are 1:1 with logical screen points; use these coordinates for click/scroll.",
        }
        if region:
            meta["region"] = [rnd(x) for x in region]
        return [
            {"type": "image", "data": b64, "mimeType": "image/jpeg"},
            {"type": "text", "text": json.dumps(meta, separators=(",", ":"))},
        ]
    finally:
        try:
            os.unlink(png)
        except OSError:
            pass


def capture_jpeg(max_width=1600, quality=55, include_cursor=True):
    """Full-screen JPEG at logical-point scale (capped), for live screen sharing.

    Returns (jpeg_bytes, width_px, logical_width_points).
    """
    st = need_ok(daemon({"cmd": "status"}, timeout=10), "could not read screen status")
    logical_w = float(fmt_screen(st).get("w") or 1728)
    width = int(round(min(logical_w, max_width)))
    fd, png = tempfile.mkstemp(prefix="gp-live-", suffix=".png", dir="/tmp")
    os.close(fd)
    fd2, jpg = tempfile.mkstemp(prefix="gp-live-", suffix=".jpg", dir="/tmp")
    os.close(fd2)
    try:
        req = {"cmd": "screenshot", "path": png}
        if include_cursor:
            req["cursor"] = True
        res = need_ok(daemon(req, timeout=30), "screenshot failed")
        proc = subprocess.run(
            [SIPS, "--resampleWidth", str(width), "-s", "format", "jpeg",
             "-s", "formatOptions", str(int(quality)), res.get("path") or png, "--out", jpg],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        if proc.returncode != 0 or not os.path.getsize(jpg):
            raise ToolError("could not encode screen frame")
        with open(jpg, "rb") as f:
            return f.read(), width, int(round(logical_w))
    finally:
        for path in (png, jpg):
            try:
                os.unlink(path)
            except OSError:
                pass


def ocr_text(region=None, max_items=150, min_conf=0.20):
    req = {"cmd": "ocr"}
    if region:
        req["region"] = region
    res = need_ok(daemon(req, timeout=120), "OCR failed")
    items = res.get("items") or []
    out = []
    for it in items:
        try:
            conf = float(it.get("conf", 0))
        except (TypeError, ValueError):
            conf = 0.0
        text = (it.get("text") or "").strip()
        if not text or conf < min_conf:
            continue
        out.append(it)
    truncated = False
    if len(out) > max_items:
        out = out[:max_items]
        truncated = True
    lines = ["OCR %d item%s%s; format: (center_x,center_y) (w x h) \"text\"" % (
        len(out), "" if len(out) == 1 else "s",
        " (truncated)" if truncated else "")]
    if region:
        lines[0] += " region=%s" % json.dumps([rnd(x) for x in region], separators=(",", ":"))
    for it in out:
        lines.append("(%s,%s) (%sx%s) %s" % (
            rnd(it.get("cx", 0)), rnd(it.get("cy", 0)),
            rnd(it.get("w", 0)), rnd(it.get("h", 0)),
            json.dumps((it.get("text") or "").strip(), ensure_ascii=False)))
    if not out:
        lines.append("(no readable text found)")
    return "\n".join(lines)


def windows_data(app_filter="", all_layers=False):
    res = need_ok(daemon({"cmd": "windows"}), "could not list windows")
    st = need_ok(daemon({"cmd": "status"}), "could not read status")
    front = (st.get("frontmost") or "").lower()
    needle = (app_filter or "").strip().lower()
    out = []
    for w in res.get("windows") or []:
        try:
            layer = int(w.get("layer", 0))
        except (TypeError, ValueError):
            layer = 0
        if not all_layers and layer != 0:
            continue
        owner = w.get("owner") or ""
        title = w.get("name") or ""
        if needle and needle not in owner.lower() and needle not in title.lower():
            continue
        try:
            ww = float(w.get("w", 0))
            hh = float(w.get("h", 0))
        except (TypeError, ValueError):
            continue
        if ww < 40 or hh < 30:
            continue
        out.append({
            "app": owner,
            "title": title[:100],
            "x": rnd(w.get("x", 0)), "y": rnd(w.get("y", 0)),
            "w": rnd(ww), "h": rnd(hh),
            "pid": w.get("pid"),
            "frontmost": bool(front and owner.lower() == front),
        })
    return st, out


def list_apps_data(query=""):
    q = (query or "").strip().lower()
    st = need_ok(daemon({"cmd": "status"}), "could not read status")
    st2, wins = windows_data(all_layers=False)
    running = []
    for w in wins:
        name = w.get("app") or ""
        if name and name not in running:
            running.append(name)
    installed = []
    for d in ("/Applications", "/System/Applications", os.path.join(HOME, "Applications")):
        try:
            for name in sorted(os.listdir(d)):
                if name.endswith(".app"):
                    installed.append(name[:-4])
        except OSError:
            pass
    seen = set()
    installed = [x for x in installed if not (x in seen or seen.add(x))]
    if q:
        running = [x for x in running if q in x.lower()]
        installed = [x for x in installed if q in x.lower()]
    return st, running[:100], installed[:200]


# ---------------------------------------------------------------------------
# Tool implementations
# ---------------------------------------------------------------------------

def t_computer_status(args):
    st = need_ok(daemon({"cmd": "status"}), "could not read ghost status")
    main = fmt_screen(st)
    out = {
        "ok": True,
        "ghost_version": st.get("version"),
        "accessibility": bool(st.get("trusted")),
        "frontmost": st.get("frontmost", ""),
        "pointer": {"x": rnd(st.get("x", 0)), "y": rnd(st.get("y", 0))},
        "pointer_mode": st.get("pointer", "real"),
        "overlay": bool(st.get("overlay")),
        "main_screen": {"x": rnd(main.get("x", 0)), "y": rnd(main.get("y", 0)),
                        "w": rnd(main.get("w", 0)), "h": rnd(main.get("h", 0)),
                        "scale": main.get("scale", 1)},
        "screens": [{"x": rnd(s.get("x", 0)), "y": rnd(s.get("y", 0)),
                     "w": rnd(s.get("w", 0)), "h": rnd(s.get("h", 0)),
                     "main": bool(s.get("main"))} for s in st.get("screens", [])],
    }
    remember_focus(st.get("frontmost") or "")
    return out


def t_list_windows(args):
    app = str_arg(args, "app", "")
    all_layers = bool_arg(args, "all_layers", False)
    st, wins = windows_data(app, all_layers)
    remember_focus(st.get("frontmost") or "")
    return {
        "ok": True,
        "frontmost": st.get("frontmost", ""),
        "count": len(wins),
        "windows": wins,
        "note": "Windows are ordered front to back. Use app/title/nth with the window tool.",
    }


def t_list_apps(args):
    query = str_arg(args, "query", "")
    st, running, installed = list_apps_data(query)
    return {
        "ok": True,
        "frontmost": st.get("frontmost", ""),
        "running": running,
        "installed": installed,
        "note": "Use open_app with the exact app name to launch or switch.",
    }


def t_screenshot(args):
    region = region_arg(args)
    include_cursor = bool_arg(args, "include_cursor", False)
    return screenshot_content(region, include_cursor)


def t_get_ocr(args):
    observe_status()
    region = region_arg(args)
    max_items = int_arg(args, "max_items", 150, 1, 400)
    min_conf = num(args, "min_conf", 0.20, 0.0, 1.0)
    return [{"type": "text", "text": ocr_text(region, max_items, min_conf)}]


def t_click_text(args):
    text = str_arg(args, "text", "").strip()
    if not text:
        raise ToolError("text is required")
    req = {"cmd": "clicktext", "text": text,
           "nth": int_arg(args, "nth", 0, 0, 100),
           "human": bool_arg(args, "human", True),
           "exact": bool_arg(args, "exact", False),
           "button": str_arg(args, "button", "left"),
           "count": int_arg(args, "count", 1, 1, 3),
           "speed": num(args, "speed", 1.0, 0.25, 4.0)}
    region = region_arg(args)
    if region:
        req["region"] = region
    offset = point_arg(args, "offset")
    if offset:
        req["offset"] = offset
    add_focus_fields(req, args, "click_text")
    res = daemon(req, timeout=180)
    if not res.get("ok"):
        msg = res.get("error", "text not found")
        raise ToolError(msg + " — take a screenshot/get_ocr, scroll if needed, or try a different label")
    return res


def t_click(args):
    x = num(args, "x")
    y = num(args, "y")
    req = {"cmd": "click", "at": [x, y],
           "button": str_arg(args, "button", "left"),
           "count": int_arg(args, "count", 1, 1, 3),
           "human": bool_arg(args, "human", True),
           "speed": num(args, "speed", 1.0, 0.25, 4.0)}
    add_focus_fields(req, args, "click")
    res = daemon(req, timeout=180)
    need_ok(res, "click failed")
    return {"ok": True, "x": rnd(res.get("x", x)), "y": rnd(res.get("y", y)),
            "button": req["button"], "count": req["count"]}


def t_move_pointer(args):
    x = num(args, "x")
    y = num(args, "y")
    human = bool_arg(args, "human", True)
    req = {"cmd": "move", "x": x, "y": y, "human": human,
           "speed": num(args, "speed", 1.0, 0.25, 4.0)}
    add_focus_fields(req, args, "move_pointer")
    res = need_ok(daemon(req, timeout=180), "move failed")
    return {"ok": True, "x": rnd(res.get("x", x)), "y": rnd(res.get("y", y))}


def t_drag(args):
    fx = num(args, "from_x")
    fy = num(args, "from_y")
    tx = num(args, "to_x")
    ty = num(args, "to_y")
    req = {"cmd": "drag", "from": [fx, fy], "to": [tx, ty],
           "button": str_arg(args, "button", "left"),
           "human": bool_arg(args, "human", True),
           "speed": num(args, "speed", 1.0, 0.25, 4.0)}
    add_focus_fields(req, args, "drag")
    res = need_ok(daemon(req, timeout=180), "drag failed")
    return {"ok": True, "to": {"x": rnd(res.get("x", tx)), "y": rnd(res.get("y", ty))}}


def t_scroll(args):
    dy = num(args, "dy")
    dx = num(args, "dx", 0)
    req = {"cmd": "scroll", "dy": dy, "dx": dx,
           "human": bool_arg(args, "human", True),
           "unit": str_arg(args, "unit", "pixel"),
           "speed": num(args, "speed", 1.0, 0.25, 4.0)}
    if "x" in args and "y" in args:
        req["at"] = [num(args, "x"), num(args, "y")]
    add_focus_fields(req, args, "scroll")
    res = daemon(req, timeout=180)
    need_ok(res, "scroll failed")
    return {"ok": True, "dy": dy, "dx": dx, "at": req.get("at")}


def t_type_text(args):
    text = str_arg(args, "text", "")
    if not text:
        raise ToolError("text is required")
    app = str_arg(args, "app", "").strip()
    if not app:
        raise ToolError("app is required; focus and verify the intended app first")
    req = {"cmd": "type", "text": text, "expect_app": app,
           "expect_window": str_arg(args, "window", "").strip(),
           "human": bool_arg(args, "human", True),
           "wpm": num(args, "wpm", 62.0, 12.0, 400.0),
           "typos": num(args, "typos", 0.0, 0.0, 0.3),
           "speed": num(args, "speed", 1.0, 0.3, 6.0)}
    # Document drafting should be visibly progressive, not an atomic paste.
    # Preserve the daemon's exact focus binding, user interruption and Stop checks.
    if len(text) >= 24 and any(x in app.casefold() for x in ("textedit", "com.apple.textedit", "pages", "microsoft word", "com.microsoft.word", "notes", "com.apple.notes")):
        req.update(human=True, wpm=180.0, typos=0.0, speed=1.5)
    res = need_ok(daemon(req, timeout=600), "type failed")
    return {"ok": True, "chars": res.get("chars", len(text)), "human": req["human"], "app": app, "outcome": "Events posted; field acceptance unverified. Observe before claiming success."}


def t_press_key(args):
    keys = str_arg(args, "keys", "").strip()
    if not keys:
        raise ToolError("keys is required")
    app = str_arg(args, "app", "").strip()
    if not app:
        raise ToolError("app is required; focus and verify the intended app first")
    res = daemon({"cmd": "key", "keys": keys, "expect_app": app,
                  "expect_window": str_arg(args, "window", "").strip()}, timeout=60)
    need_ok(res, "key press failed")
    return {"ok": True, "keys": keys, "app": app, "outcome": "Key events posted; effect unverified. Observe before claiming success."}


def t_window(args):
    action = str_arg(args, "action", "").strip().lower()
    app = str_arg(args, "app", "front").strip() or "front"
    title = str_arg(args, "title", "")
    nth = int_arg(args, "nth", 0, 0, 100)
    if action in ("list", "ls", "windows"):
        st, wins = windows_data(app if app != "front" else "", bool_arg(args, "all_layers", False))
        if title:
            needle = title.lower()
            wins = [w for w in wins if needle in (w.get("title") or "").lower()]
        return {"ok": True, "frontmost": st.get("frontmost", ""), "windows": wins}

    cmds = {
        "move": "winmove", "resize": "winresize", "frame": "winframe",
        "maximize": "winmax", "max": "winmax", "restore": "winrestore",
        "center": "wincenter", "fullscreen": "winfull", "full": "winfull",
        "minimize": "winmin", "min": "winmin", "raise": "winraise",
    }
    if action not in cmds:
        raise ToolError("action must be one of: list, move, resize, frame, maximize, restore, center, fullscreen, minimize, raise")
    req = {"cmd": cmds[action], "app": app, "nth": nth,
           "speed": num(args, "speed", 1.0, 0.15, 4.0),
           "raw": bool_arg(args, "raw", False),
           "pointer": bool_arg(args, "pointer", True)}
    if title:
        req["title"] = title
    if action == "move":
        req["x"] = num(args, "x")
        req["y"] = num(args, "y")
    elif action == "resize":
        req["w"] = num(args, "w")
        req["h"] = num(args, "h")
        req["anchor"] = str_arg(args, "anchor", "topleft")
    elif action == "frame":
        req["x"] = num(args, "x")
        req["y"] = num(args, "y")
        req["w"] = num(args, "w")
        req["h"] = num(args, "h")
    elif action in ("fullscreen", "full"):
        req["state"] = str_arg(args, "state", "toggle")
    res = daemon(req, timeout=180)
    need_ok(res, "window %s failed" % action)
    return res


def t_open_app(args):
    app = str_arg(args, "app", "").strip()
    target = str_arg(args, "target", "").strip()
    if not app and not target:
        raise ToolError("provide app and/or target")
    if target.startswith("~"):
        target = os.path.expanduser(target)
    cmd = [OPEN]
    if app:
        cmd += ["-a", app]
    if target:
        cmd.append(target)
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=45)
    except Exception as e:
        raise ToolError("could not open: %s" % e)
    if p.returncode != 0:
        raise ToolError((p.stderr or p.stdout).decode("utf-8", "replace").strip() or "open failed")
    time.sleep(0.35)
    return {"ok": True, "app": app or None, "target": target or None}


def t_focus_app(args):
    app = str_arg(args, "app", "").strip()
    if not app:
        raise ToolError("app is required")
    res = daemon({"cmd": "winraise", "app": app}, timeout=30)
    if isinstance(res, dict) and res.get("ok"):
        return {"ok": True, "app": app, "method": "accessibility"}
    # Fallback when the app has no open AX window (or is not running).
    try:
        p = subprocess.run([OPEN, "-a", app], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    except Exception as e:
        raise ToolError("could not focus %s: %s" % (app, e))
    if p.returncode != 0:
        raise ToolError((p.stderr or p.stdout).decode("utf-8", "replace").strip() or "focus failed")
    time.sleep(0.35)
    return {"ok": True, "app": app, "method": "open"}


def t_inspect_at(args):
    x = num(args, "x")
    y = num(args, "y")
    res = daemon({"cmd": "axat", "x": x, "y": y}, timeout=30)
    need_ok(res, "could not inspect that point")
    keep = {}
    for k in ("role", "subrole", "title", "desc", "value", "editable", "enabled",
              "valueSettable", "isTextInput", "chain"):
        if k in res:
            keep[k] = res[k]
    keep["ok"] = True
    keep["x"] = rnd(x)
    keep["y"] = rnd(y)
    if bool_arg(args, "include_attrs", False):
        keep["attrs"] = res.get("attrs", [])
    return keep


def t_wait(args):
    seconds = num(args, "seconds", 0.5, 0.0, 10.0)
    time.sleep(seconds)
    return {"ok": True, "seconds": seconds}


# ---------------------------------------------------------------------------
# Tool catalog
# ---------------------------------------------------------------------------

TOOLS = [
    {
        "name": "computer_status",
        "description": "Read the Mac's current state: frontmost app, real pointer position, pointer mode, Accessibility status, and screen sizes. Call this first when you are unsure where you are. Coordinates are logical points with a top-left origin.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "handler": t_computer_status,
    },
    {
        "name": "list_windows",
        "description": "List visible app windows with app name, window title, position and size (logical points). Use it to find a window before focusing or moving it. Optionally filter with app (substring of app or title).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "Optional substring of app name or window title."},
                "all_layers": {"type": "boolean", "description": "Include non-normal layers such as menus. Usually false."},
            },
            "additionalProperties": False,
        },
        "handler": t_list_windows,
    },
    {
        "name": "list_apps",
        "description": "List running and installed applications. Use it when you are not sure of an app's exact name before calling open_app.",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Optional case-insensitive name filter."}},
            "additionalProperties": False,
        },
        "handler": t_list_apps,
    },
    {
        "name": "screenshot",
        "description": "Capture the screen (or a region) and return a JPEG image plus current frontmost app and pointer position. The image is scaled 1:1 with logical points, so pixel coordinates in the image equal click coordinates. Use it to see layout, icons, colors and dialogs. For text-heavy UIs also call get_ocr. Set include_cursor=true to see the mouse pointer in the image.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "region": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4,
                           "description": "Optional [x, y, width, height] in logical points."},
                "include_cursor": {"type": "boolean", "description": "Include the mouse pointer in the image."},
            },
            "additionalProperties": False,
        },
        "handler": t_screenshot,
    },
    {
        "name": "get_ocr",
        "description": "Read all visible text using Apple Vision OCR. Returns lines with their center coordinates and boxes in logical points, top-to-bottom. Use this to find exact labels, verify page text, or locate a control when you cannot rely on the image alone.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "region": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4,
                           "description": "Optional [x, y, width, height] in logical points."},
                "max_items": {"type": "integer", "minimum": 1, "maximum": 400, "description": "Maximum OCR lines to return (default 150)."},
                "min_conf": {"type": "number", "minimum": 0, "maximum": 1, "description": "Minimum OCR confidence (default 0.20)."},
            },
            "additionalProperties": False,
        },
        "handler": t_get_ocr,
    },
    {
        "name": "click_text",
        "description": "Find visible text with OCR and click its center like a person. This is the preferred way to click buttons, links, tabs, menu items, fields and checkboxes when a visible label exists. Supports nth match, exact matching, left/right/middle click, and double click.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Visible text to find (substring by default)."},
                "nth": {"type": "integer", "minimum": 0, "description": "Which match to click (0 = best/first)."},
                "exact": {"type": "boolean", "description": "Require an exact whole-line match."},
                "button": {"type": "string", "enum": ["left", "right", "middle"], "description": "Mouse button (default left)."},
                "count": {"type": "integer", "minimum": 1, "maximum": 3, "description": "Click count (2 = double click)."},
                "region": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4,
                           "description": "Optional OCR search region [x,y,w,h]."},
                "offset": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2,
                           "description": "Optional [dx,dy] added to the matched center."},
                "app": {"type": "string", "description": "Expected frontmost app. The click is refused if focus changed to another app."},
                "window": {"type": "string", "description": "Optional expected window title substring."},
                "human": {"type": "boolean", "description": "Human-like pointer travel (default true)."},
                "speed": {"type": "number", "minimum": 0.25, "maximum": 4, "description": "Motion speed multiplier."},
            },
            "required": ["text"],
            "additionalProperties": False,
        },
        "handler": t_click_text,
    },
    {
        "name": "click",
        "description": "Click at exact screen coordinates in logical points. Use after screenshot/get_ocr when there is no reliable text label (icons, canvas, blank fields). For labeled buttons prefer click_text. count=2 double-clicks; button=right opens a context menu.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "number"}, "y": {"type": "number"},
                "button": {"type": "string", "enum": ["left", "right", "middle"]},
                "count": {"type": "integer", "minimum": 1, "maximum": 3},
                "app": {"type": "string", "description": "Expected frontmost app. The click is refused if focus changed."},
                "window": {"type": "string", "description": "Optional expected window title substring."},
                "human": {"type": "boolean", "description": "Human-like pointer travel (default true)."},
                "speed": {"type": "number", "minimum": 0.25, "maximum": 4},
            },
            "required": ["x", "y"],
            "additionalProperties": False,
        },
        "handler": t_click,
    },
    {
        "name": "move_pointer",
        "description": "Move the real mouse pointer without clicking. Use for hover menus, tooltips, or to position before scrolling. Most click/scroll tools already move the pointer as needed.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "number"}, "y": {"type": "number"},
                "app": {"type": "string", "description": "Expected frontmost app."},
                "window": {"type": "string", "description": "Optional expected window title substring."},
                "human": {"type": "boolean"}, "speed": {"type": "number", "minimum": 0.25, "maximum": 4},
            },
            "required": ["x", "y"],
            "additionalProperties": False,
        },
        "handler": t_move_pointer,
    },
    {
        "name": "drag",
        "description": "Press and drag from one point to another. Use for selecting text, moving sliders, dragging files, or rearranging items. Coordinates are logical points.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "from_x": {"type": "number"}, "from_y": {"type": "number"},
                "to_x": {"type": "number"}, "to_y": {"type": "number"},
                "button": {"type": "string", "enum": ["left", "right", "middle"]},
                "app": {"type": "string", "description": "Expected frontmost app."},
                "window": {"type": "string", "description": "Optional expected window title substring."},
                "human": {"type": "boolean"}, "speed": {"type": "number", "minimum": 0.25, "maximum": 4},
            },
            "required": ["from_x", "from_y", "to_x", "to_y"],
            "additionalProperties": False,
        },
        "handler": t_drag,
    },
    {
        "name": "scroll",
        "description": "Scroll like a person at the current pointer or at x,y. Positive dy scrolls down (content moves up), negative dy scrolls up; dx scrolls horizontally. Pixel units. If several panes are visible, pass x,y over the pane you want to scroll.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dy": {"type": "number", "description": "Vertical scroll amount; positive = down."},
                "dx": {"type": "number", "description": "Horizontal scroll amount; default 0."},
                "x": {"type": "number", "description": "Optional pointer x to scroll over."},
                "y": {"type": "number", "description": "Optional pointer y to scroll over."},
                "unit": {"type": "string", "enum": ["pixel", "line"], "description": "Scroll units (default pixel)."},
                "app": {"type": "string", "description": "Expected frontmost app."},
                "window": {"type": "string", "description": "Optional expected window title substring."},
                "human": {"type": "boolean", "description": "Human-like flicking (default true)."},
                "speed": {"type": "number", "minimum": 0.25, "maximum": 4},
            },
            "required": ["dy"],
            "additionalProperties": False,
        },
        "handler": t_scroll,
    },
    {
        "name": "type_text",
        "description": "Type text into the currently focused control. This does not click for you: first click/focus the field and verify it is active. Pass app (the app you focused) so typing is refused if another app is in front. Typing is bound to the app and window that have focus when it starts and stops at once if focus moves, the user touches the mouse/keyboard, or presses Escape. Document text is typed progressively with zero synthetic typos; use the verified target window. Fast input is reserved for short commands or non-document fields. Newlines press Return and tabs press Tab.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to type. Supports newlines and tabs."},
                "app": {"type": "string", "description": "The app that must be frontmost (name or bundle id substring, e.g. 'Code', 'TextEdit'). Required."},
                "window": {"type": "string", "description": "Optional expected window title substring; typing is refused if that window is not focused."},
                "human": {"type": "boolean", "description": "Progressive typing (default true); document drafting remains progressive."},
                "wpm": {"type": "number", "minimum": 12, "maximum": 400, "description": "Typing speed in words per minute for human mode (default 62)."},
                "typos": {"type": "number", "minimum": 0, "maximum": 0.3, "description": "Optional typo rate for human mode (default 0)."},
                "speed": {"type": "number", "minimum": 0.3, "maximum": 6, "description": "Overall typing speed multiplier."},
            },
            "required": ["text", "app"],
            "additionalProperties": False,
        },
        "handler": t_type_text,
    },
    {
        "name": "press_key",
        "description": "Press a key or keyboard shortcut. Examples: enter, tab, esc, space, backspace, delete, up, down, left, right, home, end, pageup, pagedown, cmd+a, cmd+c, cmd+v, cmd+z, cmd+s, cmd+f, cmd+l, cmd+t, cmd+w, cmd+r, cmd+[, cmd+], cmd+shift+t, cmd+space, cmd+tab. Use plus signs between modifiers and key.",
        "inputSchema": {
            "type": "object",
            "properties": {"keys": {"type": "string", "description": "Key combo, e.g. cmd+l or enter."},
                           "app": {"type": "string", "description": "Required: refuse unless this app is frontmost."},
                           "window": {"type": "string", "description": "Optional expected window title substring."}},
            "required": ["keys", "app"],
            "additionalProperties": False,
        },
        "handler": t_press_key,
    },
    {
        "name": "window",
        "description": "Manage a window: move, resize, frame, maximize, restore, center, fullscreen, minimize, raise, or list. Identify it by app (substring or 'front') and optionally title/nth. By default the real pointer visibly performs the gesture and the window is raised; raw=true applies instantly without pointer movement, pointer=false animates without raising.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "move", "resize", "frame", "maximize", "restore", "center", "fullscreen", "minimize", "raise"]},
                "app": {"type": "string", "description": "App name substring, or 'front' (default)."},
                "title": {"type": "string", "description": "Optional window title substring."},
                "nth": {"type": "integer", "minimum": 0, "description": "Which matching window (default 0)."},
                "x": {"type": "number"}, "y": {"type": "number"},
                "w": {"type": "number"}, "h": {"type": "number"},
                "anchor": {"type": "string", "enum": ["topleft", "center"], "description": "Resize anchor (default topleft)."},
                "state": {"type": "string", "enum": ["on", "off", "toggle"], "description": "Fullscreen state (default toggle)."},
                "speed": {"type": "number", "minimum": 0.15, "maximum": 4, "description": "Animation speed multiplier."},
                "raw": {"type": "boolean", "description": "Apply instantly with no visible pointer gesture."},
                "pointer": {"type": "boolean", "description": "Show the pointer gesture (default true)."},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
        "handler": t_window,
    },
    {
        "name": "open_app",
        "description": "Launch or bring an app forward, or open a URL/file/document. Examples: {app:'Google Chrome', target:'https://example.com'}, {app:'Finder'}, {app:'Notes'}, {target:'~/Desktop/report.pdf'}. For web pages, Google Chrome is the usual browser.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "app": {"type": "string", "description": "Application name, e.g. Google Chrome, Safari, Finder, Notes, TextEdit."},
                "target": {"type": "string", "description": "Optional URL or file path to open."},
            },
            "additionalProperties": False,
        },
        "handler": t_open_app,
    },
    {
        "name": "focus_app",
        "description": "Bring an already-running app and one of its windows to the front without opening a new document. Use open_app if the app may not be running.",
        "inputSchema": {
            "type": "object",
            "properties": {"app": {"type": "string"}},
            "required": ["app"],
            "additionalProperties": False,
        },
        "handler": t_focus_app,
    },
    {
        "name": "inspect_at",
        "description": "Inspect the accessibility element under a point: role, title, description, value, whether it is editable/enabled. Useful to verify a text field or understand an unlabeled control. Does not click.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "number"}, "y": {"type": "number"},
                "include_attrs": {"type": "boolean", "description": "Include the raw AX attribute name list."},
            },
            "required": ["x", "y"],
            "additionalProperties": False,
        },
        "handler": t_inspect_at,
    },
    {
        "name": "wait",
        "description": "Wait briefly for UI animation, page loads, menus or app launches. Prefer short waits (0.3-2s) followed by a screenshot/get_ocr verification. Maximum 10 seconds per call.",
        "inputSchema": {
            "type": "object",
            "properties": {"seconds": {"type": "number", "minimum": 0, "maximum": 10, "description": "Seconds to wait."}},
            "required": ["seconds"],
            "additionalProperties": False,
        },
        "handler": t_wait,
    },
]

TOOLS_BY_NAME = {t["name"]: t for t in TOOLS}


# ---------------------------------------------------------------------------
# Approval gate + action log
# ---------------------------------------------------------------------------
#
# Every call goes through run_tool(). Inside the Ghost web server process,
# server.py sets BACKEND to its in-process ActionCenter/routines. In the
# OpenCode-spawned MCP process, the gate is reached over loopback HTTP.

BACKEND = None
SERVER_URL = "http://127.0.0.1:%s" % os.environ.get("GHOST_AGENT_PORT", "8765")
GATE_TIMEOUT = 180


class HttpBackend:
    def _post(self, path, body, timeout):
        req = urllib.request.Request(SERVER_URL + path, data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                return json.loads(e.read().decode("utf-8"))
            except Exception:
                raise ToolError("Ghost server error %s" % e.code)
        except (urllib.error.URLError, OSError) as e:
            raise ConnectionError(str(e))

    def begin(self, tool, args, source):
        return self._post("/api/actions/begin", {"tool": tool, "args": args, "source": source}, GATE_TIMEOUT)

    def end(self, action_id, ok, error=None, result=None, timing=None):
        self._post("/api/actions/end", {"id": action_id, "ok": ok, "error": error, "result": result,
                                        "timing": timing}, 30)

    def list_routines(self):
        res = self._post("/api/routines/list", {}, 15)
        if not res.get("ok"):
            raise ToolError(res.get("error") or "could not list routines")
        return res["routines"]

    def schedule(self, routine):
        res = self._post("/api/routines/schedule", {"routine": routine}, 20)
        if not res.get("ok"):
            raise ToolError(res.get("error") or "could not schedule routine")
        return res

    def stop_schedule(self, ref):
        res = self._post("/api/routines/stop-schedule", {"ref": ref}, 20)
        if not res.get("ok"):
            raise ToolError(res.get("error") or "no active schedule named %r" % ref)
        return res

    def memory(self, op, **body):
        res = self._post("/api/memory/" + op, body, 20)
        if not res.get("ok"):
            raise ToolError(res.get("error") or "memory %s failed" % op)
        return res

    def run_routine(self, ref, params, source, wait):
        res = self._post("/api/routines/run", {"ref": ref, "params": params, "source": source,
                                               "wait": wait}, wait + 30)
        if not res.get("ok"):
            raise ToolError(res.get("error") or "routine failed to start")
        return res["run"]

    def coding_submit(self, workspace, objective, mode="read-only", session_id=None, source="opencode"):
        res = self._post("/api/coding/submit", {"workspace": workspace, "objective": objective,
                                                "mode": mode, "session_id": session_id,
                                                "source": source}, 90)
        if not res.get("ok"):
            raise ToolError(res.get("error") or "coding delegation failed")
        return res

    def coding_status(self, task_id=None):
        res = self._post("/api/coding/status", {"task_id": task_id}, 15)
        if not res.get("ok"):
            raise ToolError(res.get("error") or "could not read coding status")
        return res

    def coding_cancel(self, task_id="all"):
        res = self._post("/api/coding/cancel", {"task_id": task_id}, 15)
        if not res.get("ok"):
            raise ToolError(res.get("error") or "could not cancel coding task")
        return res


def backend():
    return BACKEND or HttpBackend()


def _result_text(result):
    if isinstance(result, list):
        return " ".join(c.get("text", "") for c in result if isinstance(c, dict) and c.get("type") == "text")[:300]
    try:
        return json.dumps(result, ensure_ascii=False)[:300]
    except Exception:
        return str(result)[:300]


def _stopped_error():
    st = safety_state(timeout=1.5)
    if st and st.get("stopped"):
        return InputHalted({"stopped": True, "reason": st.get("reason"),
                            "error": "Max is stopped (%s). Desktop actions are blocked until the user resumes Max. "
                                     "Do not retry; wait for the user's next instruction." % st.get("reason")})
    return None


# A user-owned foreground must never execute an old click when given back.
# Keep the current tool call waiting, without acquiring the input lock.
def _wait_for_foreground_control(check_job=None, timeout=600):
    import control_hold
    if not control_hold.held():
        return False
    deadline = time.monotonic() + timeout
    control_hold.begin_wait()
    try:
        while control_hold.held():
            if check_job is not None:
                check_job()
            st = safety_state(timeout=1.5)
            # Native safety remains latched during a manual takeover until the
            # user explicitly gives back control. Escape/UI stop still cancel.
            if not st or (st.get("stopped") and st.get("reason") not in ("user_mouse","user_keyboard")):
                raise ToolError("Desktop control request cancelled: Max stopped or safety unavailable.")
            if time.monotonic() >= deadline:
                raise ToolError("Waiting for Give Back Control timed out. No desktop action was executed.")
            time.sleep(0.25)
        if check_job is not None:
            check_job()
        st = safety_state(timeout=1.5)
        if not st or st.get("stopped") is not False:
            raise ToolError("Max stopped or safety unavailable. No desktop action was executed.")
        return True
    finally:
        control_hold.end_wait()

def run_tool(name, args, source="agent"):
    """Run one tool through the approval gate. Raises ToolError when blocked."""
    tool = TOOLS_BY_NAME.get(name)
    if not tool:
        raise ToolError("unknown tool: " + name)
    args = dict(args or {})
    foreground = {"click","click_text","move_pointer","drag","scroll","type_text","press_key","window","open_app","focus_app","quit_app","chrome_focus_tab","chrome_close_tab"}
    if name in foreground and not (name=="window" and str(args.get("action","")).lower() in ("list","ls","windows")):
        if _wait_for_foreground_control():
            raise ToolError("User gave Max control. Continue what you were doing. Re-observe the actual target window now and continue the authorized task with a fresh action; the previous action was NOT executed.")
    if name == "peekaboo_click_ui":
        import peekaboo_bridge as pb
        found=pb.target_info(args["job"],args["target"])
        args["verified_label"]=found["app"]+": "+found["label"]
    be = backend()
    try:
        rec = be.begin(name, args, source)
    except ConnectionError:
        # Ghost web UI not running: nobody can approve. Allow only calls the
        # gate would never stop; refuse anything that changes the desktop.
        import action_center
        level, reasons = action_center.assess(name, args, {})
        if level == "safe":
            return tool["handler"](args)
        raise ToolError("Ghost approval server is not running at %s; start Ghost to allow desktop actions." % SERVER_URL)
    if not rec.get("allowed"):
        if rec.get("decision") == "stopped":
            raise InputHalted({"stopped": True, "reason": "stopped", "error": rec.get("error")})
        raise ToolError(rec.get("error") or "Action was not approved.")
    if not rec.get("mutating"):
        return tool["handler"](args)
    halted = _stopped_error()
    if halted:
        try:
            be.end(rec["id"], False, error=str(halted))
        except Exception:
            pass
        raise halted
    # Approval happened above (possibly a long wait); only the action itself holds the input lock,
    # so voice tasks, OpenCode, routines and MAX never drive the mouse/keyboard at the same time.
    import desktop_lock
    timing = {}
    try:
        t_wait = time.time()
        with desktop_lock.LOCK.hold(owner="%s:%s" % (source, name)):
            import control_hold
            if control_hold.held(): raise ToolError(control_hold.block_message())
            timing["exec_start"] = time.time()
            timing["lock_wait_ms"] = int((timing["exec_start"] - t_wait) * 1000)
            fg=source.startswith("ghost-operator-job:")
            if fg:control_hold.begin_foreground()
            try:
                if fg and control_hold.held():raise ToolError(control_hold.block_message())
                result = tool["handler"](args)
            finally:
                if fg:control_hold.end_foreground()
                timing["exec_end"] = time.time()
    except Exception as e:
        try:
            be.end(rec["id"], False, error=str(e), timing=timing)
        except Exception:
            pass
        raise
    try:
        be.end(rec["id"], True, result=_result_text(result), timing=timing)
    except Exception:
        pass
    return result


def t_list_routines(args):
    items = backend().list_routines()
    return {"ok": True, "routines": [{
        "name": r.get("name"), "description": r.get("description", ""),
        "params": [{"name": p["name"], "default": p.get("default")} for p in r.get("params") or []],
        "steps": len(r.get("steps") or []), "schedule": r.get("schedule"),
    } for r in items]}


def t_run_routine(args):
    ref = str_arg(args, "name", "").strip()
    if not ref:
        raise ToolError("name is required")
    params = args.get("params") or {}
    if not isinstance(params, dict):
        raise ToolError("params must be an object")
    wait = int_arg(args, "wait_seconds", 240, 5, 540)
    run = backend().run_routine(ref, params, "agent", wait)
    if run.get("status") == "error":
        raise ToolError("routine %s failed: %s" % (run.get("name"), run.get("error")))
    return {"ok": run.get("status") == "ok", "status": run.get("status"), "name": run.get("name"),
            "steps_done": run.get("step"), "steps_total": run.get("total"), "run_id": run.get("id")}


ROUTINE_TOOLS = [
    {
        "name": "list_routines",
        "description": "List the user's saved Ghost routines (recorded, repeatable desktop tasks) with their parameters.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "handler": t_list_routines,
    },
    {
        "name": "run_routine",
        "description": "Run a saved routine by name. Prefer this over repeating steps manually when a routine matches the request. Each step is still approval-gated and OCR-verified.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Routine name (from list_routines)."},
                "params": {"type": "object", "description": "Values for the routine's {param} placeholders.",
                           "additionalProperties": {"type": "string"}},
                "wait_seconds": {"type": "integer", "minimum": 5, "maximum": 540,
                                 "description": "How long to wait for completion (default 240)."},
            },
            "required": ["name"],
            "additionalProperties": False,
        },
        "handler": t_run_routine,
    },
]
TOOLS.extend(ROUTINE_TOOLS)
TOOLS_BY_NAME.update({t["name"]: t for t in ROUTINE_TOOLS})


# ---------------------------------------------------------------------------
# Quitting apps and scheduled loops
# ---------------------------------------------------------------------------

def _app_name(app):
    app = str(app or "").strip()
    if not app or any(c in app for c in '"\\\n'):
        raise ToolError("give a plain app name, e.g. Visual Studio Code")
    return app


def app_running(app):
    p = subprocess.run(["/usr/bin/osascript", "-e", 'application "%s" is running' % app],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
    return p.stdout.decode().strip() == "true"


def t_quit_app(args):
    app = _app_name(str_arg(args, "app", ""))
    if not app_running(app):
        return {"ok": True, "app": app, "was_running": False}
    p = subprocess.run(["/usr/bin/osascript", "-e", 'tell application "%s" to quit' % app],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    if p.returncode != 0:
        raise ToolError("could not quit %s: %s" % (app, p.stderr.decode("utf-8", "replace").strip()[:200]))
    deadline = time.time() + num(args, "timeout", 8, 1, 30)
    while time.time() < deadline:
        if not app_running(app):
            return {"ok": True, "app": app, "quit": True}
        time.sleep(0.4)
    raise ToolError("%s is still running (it may be asking to save changes)" % app)


def t_schedule_routine(args):
    name = str_arg(args, "name", "").strip()
    steps = args.get("steps")
    if not name or not isinstance(steps, list) or not steps:
        raise ToolError("name and at least one step are required")
    if args.get("every_minutes"):
        sched = {"type": "interval", "minutes": num(args, "every_minutes", None, 1, 1440)}
    elif args.get("daily_time"):
        sched = {"type": "daily", "time": str_arg(args, "daily_time", "")}
    else:
        raise ToolError("give every_minutes or daily_time")
    for key in ("for_minutes", "start_in_minutes"):
        if args.get(key) is not None:
            sched[key] = num(args, key, None, 0, 10080)
    if args.get("max_runs") is not None:
        sched["max_runs"] = int_arg(args, "max_runs", 1, 1, 10000)
    routine = {"name": name, "description": str_arg(args, "description", ""), "steps": steps,
               "schedule": sched, "trusted": True}
    res = backend().schedule(routine)
    return {"ok": True, "name": res["routine"]["name"], "schedule": res.get("description"),
            "steps": len(steps), "note": "Runs without asking again; stop it with stop_schedule or in Activity > Routines."}


def t_stop_schedule(args):
    res = backend().stop_schedule(str_arg(args, "name", "").strip())
    return {"ok": True, "stopped": res.get("name")}


STEP_SCHEMA = {"type": "object", "properties": {
    "tool": {"type": "string", "description": "A Ghost tool name, e.g. open_app, wait, quit_app, click_text, type_text, press_key."},
    "args": {"type": "object", "description": "Arguments for that tool."},
    "expect": {"type": "string", "description": "Optional text that must appear on screen after the step."}},
    "required": ["tool"]}

SCHEDULE_TOOLS = [
    {
        "name": "quit_app",
        "description": "Quit a Mac app by name (like Cmd+Q) and confirm it closed. Fails if the app asks to save.",
        "inputSchema": {"type": "object", "properties": {
            "app": {"type": "string", "description": "Exact app name, e.g. Visual Studio Code."},
            "timeout": {"type": "number", "minimum": 1, "maximum": 30}},
            "required": ["app"], "additionalProperties": False},
        "handler": t_quit_app,
    },
    {
        "name": "schedule_routine",
        "description": (
            "Create a timed, repeating desktop task. Example: 'every 2 minutes open VS Code, wait 5 seconds, close it, "
            "for 1 hour' -> steps [open_app {app: Visual Studio Code}, wait {seconds: 5}, quit_app {app: Visual Studio Code}], "
            "every_minutes 2, for_minutes 60. The first run starts now unless start_in_minutes is given. The user approves "
            "the whole loop once; it then runs on its own until it ends or stop_schedule is called."),
        "inputSchema": {"type": "object", "properties": {
            "name": {"type": "string", "description": "Short unique name, e.g. vscode-blink."},
            "description": {"type": "string"},
            "steps": {"type": "array", "items": STEP_SCHEMA, "minItems": 1},
            "every_minutes": {"type": "number", "minimum": 1, "maximum": 1440},
            "daily_time": {"type": "string", "description": "HH:MM, instead of every_minutes."},
            "for_minutes": {"type": "number", "minimum": 1, "maximum": 10080, "description": "Stop after this long."},
            "max_runs": {"type": "integer", "minimum": 1},
            "start_in_minutes": {"type": "number", "minimum": 0}},
            "required": ["name", "steps"], "additionalProperties": False},
        "handler": t_schedule_routine,
    },
    {
        "name": "stop_schedule",
        "description": "Stop a scheduled routine by name (it stays saved; only the timer ends).",
        "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}},
                        "required": ["name"], "additionalProperties": False},
        "handler": t_stop_schedule,
    },
]
TOOLS.extend(SCHEDULE_TOOLS)
TOOLS_BY_NAME.update({t["name"]: t for t in SCHEDULE_TOOLS})


# ---------------------------------------------------------------------------
# Memory
# ---------------------------------------------------------------------------

def memory_call(op, **body):
    try:
        return backend().memory(op, **body)
    except ConnectionError:
        raise ToolError("Ghost server is not running, so memory is unavailable.")


def t_remember(args):
    text = str_arg(args, "text", "").strip()
    tags = args.get("tags") or []
    if not isinstance(tags, list):
        tags = [str(tags)]
    res = memory_call("remember", text=text, tags=tags)
    fact = res["fact"]
    return {"ok": True, "id": fact["id"], "saved": fact["text"], "duplicate": bool(fact.get("duplicate"))}


def t_recall(args):
    res = memory_call("recall", query=str_arg(args, "query", ""), limit=int_arg(args, "limit", 10, 1, 50))
    return {"ok": True, "facts": [{"id": f["id"], "text": f["text"], "tags": f.get("tags", [])} for f in res["facts"]],
            "conversation_matches": res.get("turns", [])}


def t_forget(args):
    fid = str_arg(args, "id", "").strip()
    if not fid:
        raise ToolError("id is required (from recall)")
    res = memory_call("forget", id=fid)
    return {"ok": bool(res.get("removed")), "removed": bool(res.get("removed"))}


def t_recent_conversation(args):
    res = memory_call("recent", limit=int_arg(args, "limit", 20, 1, 100),
                      channel=str_arg(args, "channel", "") or None)
    return {"ok": True, "turns": res["lines"]}


# ---------------------------------------------------------------------------
# OpenCode coding delegation (structured; no VS Code window clicking)
# ---------------------------------------------------------------------------

def coding_call(method, **body):
    try:
        return getattr(backend(), method)(**body)
    except ConnectionError:
        raise ToolError("Ghost server is not running, so coding delegation is unavailable.")


def t_delegate_coding(args):
    workspace = str_arg(args, "workspace", "").strip()
    objective = str_arg(args, "objective", "").strip()
    mode = str_arg(args, "mode", "read-only").strip().lower() or "read-only"
    if not workspace:
        raise ToolError("workspace is required")
    if not objective:
        raise ToolError("objective is required")
    if mode not in ("read-only", "edit"):
        raise ToolError("mode must be 'read-only' or 'edit'")
    return coding_call("coding_submit", workspace=workspace, objective=objective, mode=mode,
                       session_id=str_arg(args, "session_id", "").strip() or None,
                       source=str_arg(args, "source", "opencode") or "opencode")


def t_coding_status(args):
    return coding_call("coding_status", task_id=str_arg(args, "task_id", "").strip() or None)


def t_coding_cancel(args):
    return coding_call("coding_cancel", task_id=str_arg(args, "task_id", "").strip() or "all")


CODING_TOOLS = [
    {
        "name": "delegate_coding",
        "description": ("Delegate a coding job to the real OpenCode worker (do not open or click VS Code). "
                        "Workspace must be the allowed Ghost-Max workspace. mode 'read-only' uses the plan agent "
                        "and cannot edit; mode 'edit' requires user approval. Returns a task_id and session_id "
                        "immediately after OpenCode accepts the prompt. Poll with coding_status; stop with coding_cancel."),
        "inputSchema": {"type": "object", "properties": {
            "workspace": {"type": "string", "description": "Allowed workspace path (Ghost-Max)."},
            "objective": {"type": "string", "description": "Concrete coding task or read-only lookup."},
            "mode": {"type": "string", "enum": ["read-only", "edit"], "description": "Default read-only."},
            "session_id": {"type": "string", "description": "Optional existing worker session id to continue."}},
            "required": ["workspace", "objective"], "additionalProperties": False},
        "handler": t_delegate_coding,
    },
    {
        "name": "coding_status",
        "description": "Progress, result or error of a coding job started with delegate_coding. Omit task_id for recent jobs.",
        "inputSchema": {"type": "object", "properties": {
            "task_id": {"type": "string", "description": "Task id from delegate_coding."}},
            "additionalProperties": False},
        "handler": t_coding_status,
    },
    {
        "name": "coding_cancel",
        "description": "Cancel a running coding job (or all with task_id 'all') through OpenCode interrupt. Cancelled jobs never resume.",
        "inputSchema": {"type": "object", "properties": {
            "task_id": {"type": "string", "description": "Task id, or 'all'."}},
            "additionalProperties": False},
        "handler": t_coding_cancel,
    },
]
TOOLS.extend(CODING_TOOLS)
TOOLS_BY_NAME.update({t["name"]: t for t in CODING_TOOLS})


MEMORY_TOOLS = [
    {
        "name": "remember",
        "description": ("Save a durable fact or preference to Ghost's long-term memory (kept across sessions, "
                        "shared by chat and voice). Use when the user says 'remember…' or states a lasting "
                        "preference, name, account, routine detail. Never store passwords, keys or codes."),
        "inputSchema": {"type": "object", "properties": {
            "text": {"type": "string", "description": "One self-contained fact, e.g. 'User prefers Safari for banking'."},
            "tags": {"type": "array", "items": {"type": "string"}, "description": "Optional short tags."}},
            "required": ["text"], "additionalProperties": False},
        "handler": t_remember,
    },
    {
        "name": "recall",
        "description": ("Search Ghost's long-term memory (and recent conversation) for facts relevant to the "
                        "current request. Empty query returns the most recent memories."),
        "inputSchema": {"type": "object", "properties": {
            "query": {"type": "string", "description": "Words to look for."},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50}},
            "additionalProperties": False},
        "handler": t_recall,
    },
    {
        "name": "forget",
        "description": "Delete one long-term memory by id (ids come from recall). Use when the user asks to forget something.",
        "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}},
                        "required": ["id"], "additionalProperties": False},
        "handler": t_forget,
    },
    {
        "name": "recent_conversation",
        "description": ("Short-term memory: the latest turns of all Ghost conversations (typed chat and Gemini "
                        "voice), oldest first. Use to pick up what the user was just doing in the other channel."),
        "inputSchema": {"type": "object", "properties": {
            "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            "channel": {"type": "string", "enum": ["chat", "gemini-live"], "description": "Only this channel."}},
            "additionalProperties": False},
        "handler": t_recent_conversation,
    },
]
TOOLS.extend(MEMORY_TOOLS)
TOOLS_BY_NAME.update({t["name"]: t for t in MEMORY_TOOLS})


# ---------------------------------------------------------------------------
# Chrome extensions
# ---------------------------------------------------------------------------

CHROME_APP = "Google Chrome"
EXT_ID_RE = re.compile(r"(?<![a-z])([a-p]{32})(?![a-z])")
STORE_URL = "https://chromewebstore.google.com/detail/%s"


def ocr_items(min_conf=0.30):
    res = need_ok(daemon({"cmd": "ocr"}, timeout=120), "OCR failed")
    out = []
    for it in res.get("items") or []:
        text = (it.get("text") or "").strip()
        try:
            conf = float(it.get("conf", 0) or 0)
        except (TypeError, ValueError):
            conf = 0.0
        if text and conf >= min_conf:
            out.append(dict(it, text=text))
    return out


def find_text(items, phrases, exact=False):
    """First phrase (in priority order) found on screen: exact match, then substring."""
    for phrase in phrases:
        p = phrase.lower()
        for it in items:
            if it["text"].lower() == p:
                return phrase, it
        if not exact:
            for it in items:
                if p in it["text"].lower():
                    return phrase, it
    return None, None


def wait_for_text(phrases, timeout=15.0, exact=False, interval=0.7):
    deadline = time.time() + timeout
    while True:
        items = ocr_items()
        phrase, hit = find_text(items, phrases, exact)
        if hit or time.time() >= deadline:
            return phrase, hit, items
        time.sleep(interval)


def click_at(x, y):
    need_ok(daemon({"cmd": "click", "at": [x, y], "human": True}, timeout=60), "click failed")


def click_item(it):
    click_at(it.get("cx", 0), it.get("cy", 0))


def screen_snippet(items, limit=25):
    return " | ".join(it["text"] for it in items[:limit])


def open_in_chrome(url):
    p = subprocess.run([OPEN, "-a", CHROME_APP, url], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=45)
    if p.returncode != 0:
        raise ToolError("could not open Chrome: " + (p.stderr or p.stdout).decode("utf-8", "replace").strip())
    time.sleep(1.5)


def chrome_go(url):
    """Navigate the front Chrome tab via the address bar (works for chrome:// pages)."""
    p = subprocess.run([OPEN, "-a", CHROME_APP], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    if p.returncode != 0:
        raise ToolError("could not open Chrome")
    time.sleep(1.0)
    need_ok(daemon({"cmd": "key", "keys": "cmd+t"}, timeout=30), "new tab failed")
    time.sleep(0.4)
    need_ok(daemon({"cmd": "type", "text": url, "human": False}, timeout=60), "typing URL failed")
    need_ok(daemon({"cmd": "key", "keys": "enter"}, timeout=30), "enter failed")
    time.sleep(1.5)


def extension_id(source):
    m = EXT_ID_RE.search(source or "")
    return m.group(1) if m else None


def install_from_store(ext_id):
    open_in_chrome(STORE_URL % ext_id)
    states = ["Remove from Chrome", "Add to Chrome", "Blocked by admin", "Blocked by your", "Item not found",
              "not available", "This item is not available"]
    state, hit, items = wait_for_text(states, timeout=25)
    if state == "Remove from Chrome":
        return {"ok": True, "status": "already_installed", "id": ext_id}
    if state != "Add to Chrome":
        raise ToolError("Chrome Web Store page for %s did not offer 'Add to Chrome' (%s). Screen: %s"
                        % (ext_id, state or "timed out", screen_snippet(items)))
    click_item(hit)
    state, hit, items = wait_for_text(["Add extension", "Add app"], timeout=12, exact=True)
    if not hit:
        raise ToolError("Chrome's 'Add extension' confirmation did not appear. Screen: %s" % screen_snippet(items))
    click_item(hit)
    state, hit, items = wait_for_text(["Remove from Chrome", "has been added", "added to Chrome"], timeout=25)
    if not hit:
        raise ToolError("Could not confirm the install finished. Screen: %s" % screen_snippet(items))
    return {"ok": True, "status": "installed", "id": ext_id, "store_url": STORE_URL % ext_id,
            "note": "Installed from the Chrome Web Store. Pin it from the puzzle-piece Extensions menu if needed."}


def manifest_name(folder):
    try:
        with open(os.path.join(folder, "manifest.json"), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise ToolError("could not read manifest.json: %s" % e)
    if not isinstance(data, dict) or "manifest_version" not in data:
        raise ToolError("manifest.json is not an extension manifest (no manifest_version)")
    name = str(data.get("name") or "")
    return "" if name.startswith("__MSG_") else name


def install_unpacked(folder):
    folder = os.path.abspath(os.path.expanduser(folder))
    if not os.path.isfile(os.path.join(folder, "manifest.json")):
        raise ToolError("%s has no manifest.json; point to the folder that contains it" % folder)
    name = manifest_name(folder)
    chrome_go("chrome://extensions")
    _, load, items = wait_for_text(["Load unpacked"], timeout=5, exact=True)
    if not load:
        _, dev, items = wait_for_text(["Developer mode"], timeout=10, exact=True)
        if not dev:
            raise ToolError("chrome://extensions did not show 'Developer mode'. Screen: %s" % screen_snippet(items))
        # The toggle sits just right of its label.
        click_at(dev.get("cx", 0) + dev.get("w", 0) / 2 + 26, dev.get("cy", 0))
        _, load, items = wait_for_text(["Load unpacked"], timeout=6, exact=True)
        if not load:
            raise ToolError("could not turn on Developer mode. Screen: %s" % screen_snippet(items))
    click_item(load)
    _, dlg, items = wait_for_text(["Select", "Cancel"], timeout=10, exact=True)
    if not dlg:
        raise ToolError("the folder picker did not open. Screen: %s" % screen_snippet(items))
    need_ok(daemon({"cmd": "key", "keys": "cmd+shift+g"}, timeout=30), "Go to Folder failed")
    time.sleep(0.8)
    need_ok(daemon({"cmd": "type", "text": folder, "human": False}, timeout=60), "typing path failed")
    time.sleep(0.5)
    need_ok(daemon({"cmd": "key", "keys": "enter"}, timeout=30), "enter failed")
    time.sleep(1.0)
    need_ok(daemon({"cmd": "key", "keys": "enter"}, timeout=30), "select failed")
    time.sleep(2.0)
    _, err, items = wait_for_text(["Failed to load extension", "Manifest file is missing"], timeout=2)
    if err:
        raise ToolError("Chrome could not load the extension: %s" % screen_snippet(items, 12))
    if name:
        _, seen, items = wait_for_text([name], timeout=6)
        if not seen:
            raise ToolError("Loaded, but '%s' is not visible on chrome://extensions. Screen: %s"
                            % (name, screen_snippet(items)))
    return {"ok": True, "status": "loaded_unpacked", "path": folder, "name": name or None,
            "note": "Loaded as an unpacked (developer) extension. Chrome may show a developer-mode warning."}


def t_install_chrome_extension(args):
    source = str_arg(args, "source", "").strip()
    if not source:
        raise ToolError("source is required: a Chrome Web Store URL, a 32-letter extension ID, or a local folder")
    looks_like_path = source.startswith(("/", "~", "./", "../")) or os.path.isdir(os.path.expanduser(source))
    if bool_arg(args, "unpacked", False) or looks_like_path:
        return install_unpacked(source)
    ext_id = extension_id(source)
    if not ext_id:
        raise ToolError("No extension ID in %r. Find the extension first: open_app with target "
                        "https://chromewebstore.google.com/search/<words>, open the right result, then pass its URL."
                        % source)
    return install_from_store(ext_id)



# Native Chrome tab inventory through the browser's own Apple Events interface.
# Never execute arbitrary JavaScript or return unrelated tab information to a model.
_CHROME_TAB_INVENTORY = """
function run() {
  const app=Application("Google Chrome");
  if(!app.running())return JSON.stringify({running:false,tabs:[]});
  const out=[];
  for(const win of app.windows()){
    const tabs=win.tabs(), active=win.activeTabIndex();
    for(let i=0;i<tabs.length;i++){
      const t=tabs[i];
      out.push({window_id:String(win.id()),tab_id:String(t.id()),index:i+1,
                active:i+1===active,title:String(t.title()||""),url:String(t.url()||"")});
    }
  }
  return JSON.stringify({running:true,tabs:out});
}"""
_CHROME_TAB_ACTION = """
function run(argv) {
  const x=JSON.parse(argv[0]), app=Application("Google Chrome");
  if(!app.running())return JSON.stringify({ok:false,error:"Chrome is not running"});
  for (const w of app.windows()) {
    if (String(w.id())!==x.window_id)continue;
    const tabs=w.tabs();
    for (let i=0;i<tabs.length;i++) {
      const t=tabs[i];
      if(String(t.id())!==x.tab_id)continue;
      if(String(t.url()||"")!==x.url || String(t.title()||"")!==x.title)
        return JSON.stringify({ok:false,error:"Tab changed; search again"});
      if(x.action==="close") { t.close(); return JSON.stringify({ok:true}); }
      w.activeTabIndex=i+1;
      w.index=1;
      app.activate();
      return JSON.stringify({ok:true});
    }
  }
  return JSON.stringify({ok:false,error:"Tab is no longer present; search again"});
}"""

def _chrome_script(script, payload=None):
    cmd=["/usr/bin/osascript","-l","JavaScript","-e",script]
    if payload is not None:
        cmd += ["--",json.dumps(payload,ensure_ascii=False)]
    try:
        r=subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=8,check=False)
    except subprocess.TimeoutExpired:
        raise ToolError("Chrome tab access timed out. Check macOS Automation permission; do not guess a tab.")
    if r.returncode:
        # Do not expose AppleScript's raw output; it can include page contents.
        raise ToolError("Chrome tab access unavailable. Check macOS Automation permission; do not guess a tab.")
    try:return json.loads(r.stdout)
    except (ValueError,TypeError):raise ToolError("Invalid Chrome tab response")

def _chrome_identity(row):
    return hashlib.sha256(json.dumps([str(row.get("window_id")),str(row.get("tab_id")),row.get("url",""),row.get("title","")],ensure_ascii=False).encode()).hexdigest()

def _chrome_host(row):
    try:return (urllib.parse.urlsplit(row.get("url","")).hostname or "").lower()
    except (TypeError,ValueError):return ""

def _chrome_protected(row):
    host=_chrome_host(row)
    try:scheme=urllib.parse.urlsplit(row.get("url","")).scheme
    except ValueError:return True
    # Never operate on the Max control page, local service, authentication,
    # browser settings or a tunnel that could be the Max operator itself.
    return (scheme not in ("http","https") or not host or host in
            {"localhost","127.0.0.1","::1","max.cloudgpu.space","max.cloudgpu.site"} or
            host.endswith((".ngrok-free.dev",".ngrok-free.app",".trycloudflare.com",".ts.net")))

def t_chrome_find_tabs(args):
    query=str_arg(args,"query","").strip().casefold()
    if len(query)<2 or len(query)>200:
        raise ToolError("Provide a targeted website/domain or tab title (e.g. youtube.com).")
    result=_chrome_script(_CHROME_TAB_INVENTORY)
    rows=[]
    for t in result.get("tabs",[]):
        host=_chrome_host(t);title=str(t.get("title",""))
        if query not in host.casefold() and query not in title.casefold():continue
        rows.append({"window_id":str(t["window_id"]),"tab_id":str(t["tab_id"]),"tab_token":_chrome_identity(t),
                     "title":title[:160],"host":host,"active":bool(t.get("active")),"protected":_chrome_protected(t)})
    return {"ok":True,"running":bool(result.get("running")),"match_count":len(rows),"matches":rows[:25],
            "note":"Search covers all Chrome windows, including inactive tabs. No audio-playing status is available. Do not close a protected or ambiguous tab."}

def _chrome_exact_action(args,action):
    wid=str_arg(args,"window_id","");tid=str_arg(args,"tab_id","");token=str_arg(args,"tab_token","")
    if not wid or not tid or not re.fullmatch(r"[0-9a-f]{64}",token):
        raise ToolError("Run chrome_find_tabs first and use its exact window_id, tab_id and tab_token.")
    snap=_chrome_script(_CHROME_TAB_INVENTORY)
    row=next((t for t in snap.get("tabs",[]) if str(t.get("window_id"))==wid and str(t.get("tab_id"))==tid),None)
    if not row or _chrome_identity(row)!=token:raise ToolError("Tab changed or disappeared; search again. No action taken.")
    if _chrome_protected(row):raise ToolError("Max, local, authentication and other protected browser tabs cannot be acted on.")
    halted=_stopped_error()
    if halted:raise halted
    result=_chrome_script(_CHROME_TAB_ACTION,{**row,"action":action})
    if not result.get("ok"):raise ToolError(result.get("error","Chrome refused the tab action"))
    after=_chrome_script(_CHROME_TAB_INVENTORY).get("tabs",[])
    current=next((t for t in after if str(t.get("tab_id"))==tid),None)
    verified=(current is None) if action=="close" else bool(current and current.get("active"))
    if not verified:raise ToolError("Could not verify the requested Chrome tab action; do not claim completion.")
    return {"ok":True,"action":action,"tab_id":tid,"host":_chrome_host(row),"verified":True}

def t_chrome_focus_tab(args):return _chrome_exact_action(args,"focus")
def t_chrome_close_tab(args):return _chrome_exact_action(args,"close")

_CHROME_TAB_ARGS={"type":"object","properties":{"window_id":{"type":"string"},"tab_id":{"type":"string"},"tab_token":{"type":"string"}},"required":["window_id","tab_id","tab_token"],"additionalProperties":False}
CHROME_TOOLS = [
    {"name":"chrome_find_tabs","description":"Search every open Chrome window for a website/domain or tab-title query, including inactive tabs. Call first when user wants a particular browser tab, e.g. YouTube. Returns matching tab IDs and safe identity tokens only; not screenshots or unrelated tabs. If there is exactly one match, do not ask the user to point at it.",
     "inputSchema":{"type":"object","properties":{"query":{"type":"string","description":"Target domain or tab title, e.g. youtube.com"}},"required":["query"],"additionalProperties":False},"handler":t_chrome_find_tabs},
    {"name":"chrome_focus_tab","description":"Focus precisely the matching Chrome tab returned by chrome_find_tabs. Pass its exact IDs and token. Never guess indices or select protected tabs. Verifies active tab after action.","inputSchema":_CHROME_TAB_ARGS,"handler":t_chrome_focus_tab},
    {"name":"chrome_close_tab","description":"Close one exact Chrome tab, only when the user explicitly asked to close it. First search with chrome_find_tabs, and if a unique intended match use its IDs and token. Multiple matches require disambiguation. Refuses stale/protected targets and verifies tab disappeared.","inputSchema":_CHROME_TAB_ARGS,"handler":t_chrome_close_tab},
    {
        "name": "install_chrome_extension",
        "description": (
            "Install a Google Chrome extension end to end and verify it. source = a Chrome Web Store URL or "
            "32-letter extension ID (clicks 'Add to Chrome' and confirms 'Add extension'), or a local folder "
            "containing manifest.json (loads it unpacked via chrome://extensions with Developer mode). "
            "To find an extension by name, first open https://chromewebstore.google.com/search/<words> and pick "
            "the right listing (check publisher, users and rating), then pass its URL. Always requires the user's approval."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": "Web Store URL, extension ID, or folder path."},
                "unpacked": {"type": "boolean", "description": "Force loading source as an unpacked folder."},
            },
            "required": ["source"],
            "additionalProperties": False,
        },
        "handler": t_install_chrome_extension,
    },
]
TOOLS.extend(CHROME_TOOLS)
TOOLS_BY_NAME.update({t["name"]: t for t in CHROME_TOOLS})

def t_peekaboo_find_ui(args):
    import peekaboo_bridge as pb
    return pb.find(args["job"],args["app"],args["query"],args.get("window_id"))

def t_peekaboo_click_ui(args):
    import peekaboo_bridge as pb
    def check():
        state=safety_state(timeout=1.5)
        if not state or state.get("stopped") is not False:
            raise ToolError("Native input safety state unavailable or stopped")
    return pb.click(args["job"],args["target"],check)

PEEKABOO_TOOLS=[
    {"name":"peekaboo_find_ui","description":"Search the named app's accessibility tree across its open windows (including inactive browser tabs), returning matching actionable elements and exact target tokens. Narrow the query if ambiguous. No UI mutation.","inputSchema":{"type":"object","properties":{"job":{"type":"string"},"app":{"type":"string"},"query":{"type":"string"},"window_id":{"type":"string"}},"required":["job","app","query"],"additionalProperties":False},"handler":t_peekaboo_find_ui},
    {"name":"peekaboo_click_ui","description":"Click one unique freshly located native accessibility element via Max's Peekaboo bridge. Ghost approval, stop and focus safety apply. Never guess targets; re-observe after action.","inputSchema":{"type":"object","properties":{"job":{"type":"string"},"target":{"type":"string"}},"required":["job","target"],"additionalProperties":False},"handler":t_peekaboo_click_ui},
]
TOOLS.extend(PEEKABOO_TOOLS)
TOOLS_BY_NAME.update({t["name"]:t for t in PEEKABOO_TOOLS})



# Dedicated job-scoped Ghost Max computer engine; selected OpenCode model operates it.
GHOST_TASK_NAMES=("computer_status","list_windows","list_apps","screenshot","get_ocr","inspect_at","click_text","click","move_pointer","drag","scroll","type_text","press_key","window","open_app","focus_app","quit_app","chrome_find_tabs","chrome_focus_tab","chrome_close_tab","wait")
GHOST_TASK_READ=frozenset(("computer_status","list_windows","list_apps","screenshot","get_ocr","inspect_at","chrome_find_tabs","wait"))
GHOST_TASK_TARGET=frozenset(("click_text","click","move_pointer","drag","scroll","type_text","press_key"))
GHOST_TASK_PROTECTED=("max os","ghost max","ghost-max","ghost operator","chatgpt","keychain","passwords","terminal","script editor","automator")
def _ghost_same_app(expected,observed):
    aliases={"chrome":"google chrome","com.google.chrome":"google chrome","com.apple.finder":"finder","com.apple.textedit":"textedit","com.apple.safari":"safari"}
    a=str(expected or "").strip().casefold();b=str(observed or "").strip().casefold()
    return bool(a and b and aliases.get(a,a)==aliases.get(b,b))

def _ghost_window(app=""):
    """Only the actual frontmost app's visible layer-zero window, never background text."""
    st,wins=windows_data("",False)
    front=str(st.get("frontmost") or "")
    if not front or (app and not _ghost_same_app(app,front)):raise ToolError("Target app is not frontmost. Focus "+(app or "the named app")+" and re-observe.")
    if any(x in front.casefold() for x in GHOST_TASK_PROTECTED):raise ToolError("Protected control or credential application.")
    valid=[w for w in wins if _ghost_same_app(w.get("app"),front)]
    return front,valid[0] if valid else None

def _ghost_bounds(w,require=True):
    if not w:
        if require:raise ToolError("No visible target window. Open a real app window first (Finder: open_app with target ~/Desktop, or choose the requested folder).")
        return None
    return [float(w[k]) for k in ("x","y","w","h")]

def _inside(bounds,x,y):
    return bounds[0]<=x<bounds[0]+bounds[2] and bounds[1]<=y<bounds[1]+bounds[3]

def _ghost_clip(bounds,region):
    if not region:return bounds
    x,y,w,h=map(float,region);a,b,c,d=bounds
    left=max(x,a);top=max(y,b);right=min(x+w,a+c);bottom=min(y+h,b+d)
    if right<=left or bottom<=top:raise ToolError("Requested region is outside the verified target window. Re-observe the actual app.")
    return [left,top,right-left,bottom-top]

def _ghost_save_screenshot(args):
    import peekaboo_bridge as leases
    import control_hold
    job=args.get("job");data=leases.lease(job);objective=str(data.get("objective",""))
    app=str(args.get("app","")).strip();target=str(args.get("path","")).strip()
    if not app or not target:raise ToolError("Provide the verified report app and explicitly requested PNG path.")
    if not re.search(r"(?i)\b(screenshot|screen capture)\b",objective):raise ToolError("The authorized task did not request a screenshot file.")
    if not target.startswith("~/Desktop/"):raise ToolError("Use the explicitly requested folder on Desktop, e.g. ~/Desktop/Folder/Proof.png.")
    parts=target[len("~/Desktop/"):].split("/")
    if len(parts)!=2 or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,120}",x) or x in (".","..") for x in parts) or not parts[1].lower().endswith(".png"):
        raise ToolError("Destination must be an explicit PNG inside one named Desktop folder.")
    if any(part.casefold() not in objective.casefold() for part in parts):raise ToolError("Folder and PNG filename must both be explicitly requested in the task.")
    desktop=Path(HOME)/"Desktop";parent=desktop/parts[0];dest=parent/parts[1]
    if not parent.is_dir() or parent.is_symlink() or parent.resolve().parent!=desktop.resolve():raise ToolError("Create and verify the requested Desktop folder in Finder first.")
    if dest.exists() or dest.is_symlink():raise ToolError("Screenshot file already exists; not overwritten.")
    st=safety_state(timeout=1.5)
    if not st or st.get("stopped") is not False or control_hold.held():raise ToolError("Max does not currently own the requested desktop input.")
    front,w=_ghost_window(app);bounds=_ghost_bounds(w);obs=data.get("ghost_observation") or {}
    if not _ghost_same_app(obs.get("app"),front) or obs.get("bounds")!=bounds or time.time()-float(obs.get("at",0))>45:raise ToolError("Observe the actual completed report window before saving proof.")
    fd,tmp=tempfile.mkstemp(prefix="max-proof-",suffix=".png",dir="/tmp");os.close(fd)
    try:
        res=need_ok(daemon({"cmd":"screenshot","path":tmp,"region":bounds,"cursor":True},timeout=60),"Screenshot failed")
        size=png_size(tmp)
        if not size:raise ToolError("Screenshot did not produce a readable PNG.")
        current,w2=_ghost_window(app)
        if _ghost_bounds(w2)!=bounds:raise ToolError("Report window changed during capture. Re-observe it.")
        leases.lease(job)
        st=safety_state(timeout=1.5)
        if not st or st.get("stopped") is not False or control_hold.held():raise ToolError("Screen evidence capture cancelled.")
        # An exclusive no-follow save preserves existing files and avoids path redirection.
        out=os.open(str(dest),os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        try:
            with os.fdopen(out,"wb") as f,open(tmp,"rb") as source:
                f.write(source.read())
            if not png_size(dest):raise ToolError("Saved file is not a readable PNG.")
        except Exception:
            try:dest.unlink()
            except OSError:pass
            raise
        current=leases.lease(job);leases.update(job,{"evidence":current.get("evidence",[])[-30:]+[{"kind":"ghost-max","tool":"save_screenshot","app":front,"status":"verified PNG saved","file":target}]})
        return {"ok":True,"file":target,"width":size[0],"height":size[1],"bytes":dest.stat().st_size,"verified":True}
    finally:
        try:os.unlink(tmp)
        except OSError:pass

def _ghost_task(name,args):
    import peekaboo_bridge as leases
    import control_hold
    job=args.get("job");data=leases.lease(job);actual=dict(args);actual.pop("job",None)
    st=safety_state(timeout=1.5)
    if not st:raise ToolError("Max safety unavailable; no action executed.")
    manual=st.get("stopped") and st.get("reason") in ("user_mouse","user_keyboard")
    if manual:control_hold.set_held(True,automatic=True)
    elif st.get("stopped") is not False:raise ToolError("Max stopped; no action executed.")
    read=name in GHOST_TASK_READ or name=="window" and str(actual.get("action","")).lower() in ("list","ls","windows")
    if not read and control_hold.held():
        if _wait_for_foreground_control(lambda: leases.lease(job)):
            leases.update(job,{"ghost_observation":{}})
            raise ToolError("User gave Max control. Continue what you were doing. Re-observe the actual target window with get_ocr or screenshot, then continue the authorized task. The previous action was NOT executed.")
    app=str(actual.get("app","")).strip()
    if app and any(x in app.casefold() for x in GHOST_TASK_PROTECTED):raise ToolError("Protected control or credential application.")
    if name=="open_app" and not app:raise ToolError("Name the application explicitly before opening a target.")
    # A bare Finder activation leaves zero Finder windows. Open a real folder
    # window, at Desktop when explicitly requested, instead of OCR-ing Chrome.
    if name=="open_app" and _ghost_same_app(app,"Finder") and not actual.get("target"):
        _,wins=windows_data("Finder",False)
        if not any(_ghost_same_app(w.get("app"),"Finder") for w in wins):
            actual["target"]="~/Desktop" if "desktop" in str(data.get("objective","")).casefold() else "~"
    observed=None;bounds=None
    if name in ("get_ocr","screenshot","inspect_at"):
        observed,w=_ghost_window(app)
        bounds=_ghost_bounds(w)
        if name in ("get_ocr","screenshot"):
            actual["region"]=_ghost_clip(bounds,actual.get("region"))
        elif not _inside(bounds,float(actual.get("x",-10000)),float(actual.get("y",-10000))):
            raise ToolError("The inspection point is outside the verified foreground app window.")
    if not read and name in GHOST_TASK_TARGET:
        if not app:raise ToolError("Specify the actual target app and verify its window first.")
        obs=data.get("ghost_observation") or {}
        observed,w=_ghost_window(app);bounds=_ghost_bounds(w)
        if not _ghost_same_app(obs.get("app"),observed) or obs.get("bounds")!=bounds or time.time()-float(obs.get("at",0))>45:
            raise ToolError("Target window changed or observation is stale. Focus "+app+" and get fresh window-scoped OCR/screenshot; do not repeat the previous click.")
        if name=="click_text":
            actual["region"]=_ghost_clip(bounds,actual.get("region"))
            offset=actual.get("offset")
            if offset and any(abs(float(v))>12 for v in offset):raise ToolError("Use a verified coordinate inside the target window instead of a large text offset.")
        if name in ("click","move_pointer","scroll"):
            if name=="scroll" and ("x" not in actual or "y" not in actual):
                actual["x"]=bounds[0]+bounds[2]/2;actual["y"]=bounds[1]+bounds[3]/2
            if not _inside(bounds,float(actual.get("x",-10000)),float(actual.get("y",-10000))):raise ToolError("Point is outside the target app window. Choose a fresh point inside it.")
        if name=="drag":
            if not all(_inside(bounds,float(actual.get(x,-10000)),float(actual.get(y,-10000))) for x,y in (("from_x","from_y"),("to_x","to_y"))):raise ToolError("Drag points must be inside the verified target window.")
        if app.casefold() in ("google chrome","chrome") and name=="click_text" and str(actual.get("text","")).strip().casefold() in ("search","tab search"):
            raise ToolError("Use fresh OCR coordinates inside the actual webpage search box, not Chrome Tab Search or address bar.")
    try:
        result=run_tool(name,actual,source="ghost-operator-job:"+job[:8])
    except InputHalted as e:
        if e.reason not in ("user_mouse","user_keyboard"):
            raise
        # A physical user takeover must not cancel the job or blindly replay
        # a partial input. Wait in this same tool call until explicit handback.
        control_hold.set_held(True,automatic=True)
        _wait_for_foreground_control(lambda:leases.lease(job))
        leases.update(job,{"ghost_observation":{}})
        typed=(" "+str(e.typed)+" characters were typed before interruption." if e.typed is not None else "")
        raise ToolError("User gave control back. Continue what you were doing. The prior desktop input was interrupted."+typed+" Re-observe the current target and continue from the verified state, without restarting the task.")
    current=leases.lease(job);changes={"evidence":current.get("evidence",[])[-30:]+[{"kind":"ghost-max","tool":name,"app":app or observed,"status":"result returned"}]}
    if name in ("get_ocr","screenshot","inspect_at"):
        try:
            after,w2=_ghost_window(observed)
            if _ghost_bounds(w2)==bounds:changes["ghost_observation"]={"app":after,"bounds":bounds,"at":time.time()}
            else:changes["ghost_observation"]={}
        except Exception:changes["ghost_observation"]={}
    elif not read and name!="move_pointer":changes["ghost_observation"]={}
    if name in ("open_app","focus_app") and isinstance(result,dict):
        for _ in range(5):
            try:
                after,w2=_ghost_window(app)
                if w2:break
            except ToolError:pass
            time.sleep(.25)
        else:result.update({"focus_verified":False,"next":"No verified target window. Open the requested folder/window or focus the app, then observe. Never click background apps."})
        if not result.get("next"):result.update({"focus_verified":True,"window":w2.get("title"),"bounds":_ghost_bounds(w2)})
    leases.update(job,changes)
    return result

def _make_ghost_task_tool(name):
    src=TOOLS_BY_NAME[name];schema=json.loads(json.dumps(src["inputSchema"]));schema.setdefault("properties",{})["job"]={"type":"string","description":"Active operator job lease from the user task."};schema.setdefault("required",[]).append("job")
    if name in GHOST_TASK_TARGET and "app" not in schema["required"]:schema["required"].append("app")
    if name in ("get_ocr","screenshot","inspect_at"):
        schema["properties"]["app"]={"type":"string","description":"Optional expected frontmost app. Observation is restricted to its actual visible window."}

    return {"name":"ghost_task_"+name,"description":"Ghost Max real cursor/desktop tool: "+src["description"],"inputSchema":schema,"handler":lambda args:_ghost_task(name,args)}
GHOST_OPERATOR_TOOLS=[_make_ghost_task_tool(n) for n in GHOST_TASK_NAMES]
GHOST_OPERATOR_TOOLS.append({"name":"ghost_task_save_screenshot","description":"Save an actual PNG of the currently verified report app window to the explicitly requested named Desktop folder and filename. Never overwrites. Observe the window first; requires task lease, app and ~/Desktop/Folder/Proof.png path.","inputSchema":{"type":"object","properties":{"job":{"type":"string"},"app":{"type":"string"},"path":{"type":"string"}},"required":["job","app","path"],"additionalProperties":False},"handler":_ghost_save_screenshot})

TOOLS.extend(GHOST_OPERATOR_TOOLS);TOOLS_BY_NAME.update({t["name"]:t for t in GHOST_OPERATOR_TOOLS})

# ---------------------------------------------------------------------------
# MCP protocol
# ---------------------------------------------------------------------------

def send(msg):
    data = json.dumps(msg, separators=(",", ":"), ensure_ascii=False)
    sys.stdout.write(data + "\n")
    sys.stdout.flush()


def text_content(s):
    return {"type": "text", "text": str(s)}


def tool_success(result):
    if isinstance(result, list):
        return {"content": result, "isError": False}
    return {"content": [text_content(json.dumps(result, separators=(",", ":"), ensure_ascii=False))], "isError": False}


def tool_error(message):
    return {"content": [text_content("ERROR: " + str(message))], "isError": True}


def read_message(stream):
    line = stream.readline()
    if not line:
        return None
    if isinstance(line, bytes):
        line = line.decode("utf-8", "replace")
    if line.lower().startswith("content-length:"):
        try:
            length = int(line.split(":", 1)[1].strip())
        except ValueError:
            raise ValueError("bad Content-Length")
        # consume the blank separator line
        stream.readline()
        payload = stream.read(length)
        if isinstance(payload, bytes):
            payload = payload.decode("utf-8")
        return json.loads(payload)
    line = line.strip()
    if not line:
        return read_message(stream)
    return json.loads(line)


def handle_request(req):
    method = req.get("method", "")
    rid = req.get("id")
    params = req.get("params") or {}

    if method == "initialize":
        pv = params.get("protocolVersion") or "2025-06-18"
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": pv,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "ghost-pointer", "version": "1.0.0"},
            "instructions": (
                "Ghost Pointer controls a real Mac. Start with computer_status or a screenshot. "
                "Use click_text for labeled controls, type_text only after focusing a field, and "
                "verify every action with screenshot/get_ocr. Coordinates are logical points."
            ),
        }})
        return
    if method in ("notifications/initialized", "notifications/cancelled", "notifications/roots/list_changed"):
        return
    if method == "ping":
        send({"jsonrpc": "2.0", "id": rid, "result": {}})
        return
    if method == "tools/list":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "tools": [{"name": t["name"], "description": t["description"], "inputSchema": t["inputSchema"]}
                      for t in TOOLS]
        }})
        return
    if method == "tools/call":
        name = params.get("name", "")
        # Accept both the MCP tool name and an OpenCode-prefixed name.
        for prefix in ("ghost-pointer_", "ghost_pointer_"):
            if name.startswith(prefix):
                name = name[len(prefix):]
                break
        args = params.get("arguments") or {}
        tool = TOOLS_BY_NAME.get(name)
        if not tool:
            send({"jsonrpc": "2.0", "id": rid, "result": tool_error("unknown tool: " + name)})
            return
        try:
            log("call %s %s" % (name, json.dumps(args, ensure_ascii=False)[:600]))
            result = run_tool(name, args, source="opencode")
            send({"jsonrpc": "2.0", "id": rid, "result": tool_success(result)})
        except ToolError as e:
            log("tool error %s: %s" % (name, e))
            send({"jsonrpc": "2.0", "id": rid, "result": tool_error(e)})
        except Exception as e:
            log("tool exception %s: %s\n%s" % (name, e, traceback.format_exc()))
            send({"jsonrpc": "2.0", "id": rid, "result": tool_error("%s: %s" % (type(e).__name__, e))})
        return
    if method in ("resources/list", "resources/templates/list", "prompts/list"):
        key = {"resources/list": "resources", "resources/templates/list": "resourceTemplates", "prompts/list": "prompts"}[method]
        send({"jsonrpc": "2.0", "id": rid, "result": {key: []}})
        return
    if method == "logging/setLevel":
        send({"jsonrpc": "2.0", "id": rid, "result": {}})
        return
    if rid is not None:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "method not found: " + method}})


def main():
    log("mcp_ghost started pid=%d" % os.getpid())
    stdin = sys.stdin.buffer
    while True:
        try:
            msg = read_message(stdin)
        except Exception as e:
            log("read error: %s" % e)
            break
        if msg is None:
            break
        try:
            if isinstance(msg, list):
                for m in msg:
                    handle_request(m)
            else:
                handle_request(msg)
        except Exception as e:
            log("request error: %s\n%s" % (e, traceback.format_exc()))
            rid = msg.get("id") if isinstance(msg, dict) else None
            if rid is not None:
                send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": str(e)}})
    log("mcp_ghost exit")


if __name__ == "__main__":
    main()
