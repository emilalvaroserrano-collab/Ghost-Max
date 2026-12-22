"""Validated function-calling registry for MAX.

Every tool has a JSON Schema; arguments are validated before execution.
Desktop-changing tools go through Ghost's approval gate (see ghost.py).
Coordinates: x/y in logical screen points, or nx/ny normalised 0-1000 over the
main screen (Qwen3-VL's native grounding scale).
"""

import base64
import json
import subprocess
import time

import jsonschema

from . import browser as browser_mod
from . import ghost
from . import procs

BROWSER = browser_mod.BrowserBridge()


class ToolFailed(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

POINT = {
    "x": {"type": "number", "description": "Logical screen x (points)."},
    "y": {"type": "number", "description": "Logical screen y (points)."},
    "nx": {"type": "number", "minimum": 0, "maximum": 1000, "description": "x normalised 0-1000 across the main screen."},
    "ny": {"type": "number", "minimum": 0, "maximum": 1000, "description": "y normalised 0-1000 across the main screen."},
}
LOCATOR = {
    "selector": {"type": "string", "description": "CSS or Playwright selector."},
    "role": {"type": "string", "description": "ARIA role, e.g. button, link, textbox."},
    "name": {"type": "string", "description": "Accessible name used with role."},
    "label": {"type": "string", "description": "Form label text."},
    "placeholder": {"type": "string"},
    "text": {"type": "string", "description": "Visible text."},
    "exact": {"type": "boolean"},
    "nth": {"type": "integer", "minimum": 0},
}


def obj(props=None, required=None):
    return {"type": "object", "properties": props or {}, "required": required or [], "additionalProperties": False}


def point(a, prefix=""):
    x, y, nx, ny = (a.get(prefix + k) for k in ("x", "y", "nx", "ny"))
    if x is not None and y is not None:
        return float(x), float(y)
    if nx is not None and ny is not None:
        _, main = ghost.main_screen()
        return (float(main.get("x", 0)) + float(nx) / 1000 * float(main.get("w", 0)),
                float(main.get("y", 0)) + float(ny) / 1000 * float(main.get("h", 0)))
    raise ToolFailed("give %sx/%sy (points) or %snx/%sny (0-1000)" % ((prefix,) * 4))


def screenshot_result(content):
    img = next((c for c in content if c.get("type") == "image"), None)
    meta = next((c for c in content if c.get("type") == "text"), {"text": "{}"})
    out = json.loads(meta["text"])
    if img:
        out["image_b64"] = img["data"]
    return out


def capture_screen(a):
    m = ghost.mcp()
    data, width, logical = m.capture_jpeg(max_width=int(a.get("max_width", 1280)), quality=int(a.get("quality", 60)))
    _, main = ghost.main_screen()
    return {"image_b64": base64.b64encode(data).decode(), "image_width": width,
            "screen_points": [main.get("w"), main.get("h")],
            "scale": round(logical / width, 4) if width else 1,
            "note": "Multiply image pixel coords by `scale` for points, or use nx/ny (0-1000)."}


def capture_region(a):
    region = [a["x"], a["y"], a["w"], a["h"]]
    return screenshot_result(ghost.run_tool("screenshot", {"region": region}))


def capture_window(a):
    m = ghost.mcp()
    _, wins = m.windows_data(a.get("app", ""), False)
    if a.get("title"):
        wins = [w for w in wins if a["title"].lower() in (w.get("title") or "").lower()]
    if not wins:
        raise ToolFailed("no matching window")
    w = wins[0]
    f = w.get("frame") or w
    region = [f.get("x"), f.get("y"), f.get("w"), f.get("h")]
    out = screenshot_result(ghost.run_tool("screenshot", {"region": region}))
    out["window"] = {k: w.get(k) for k in ("app", "title")}
    return out


def peekaboo(args, timeout=25):
    try:
        p = subprocess.run(["peekaboo"] + args, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise ToolFailed("peekaboo is not installed")
    except subprocess.TimeoutExpired:
        raise ToolFailed("peekaboo timed out")
    if p.returncode != 0:
        raise ToolFailed("peekaboo failed: " + (p.stderr or p.stdout)[:300])
    return p.stdout


def ax_tree(a):
    text = peekaboo(["see", "--app", a.get("app", "frontmost"), "--tree", "--no-remote"])
    return {"app": a.get("app", "frontmost"), "tree": text[:int(a.get("max_chars", 15000))]}


def ui_elements(a):
    raw = peekaboo(["see", "--app", a.get("app", "frontmost"), "--json-output"])
    try:
        data = json.loads(raw)
    except ValueError:
        return {"raw": raw[:12000]}
    data = data.get("data", data)
    elems = data.get("ui_elements") or data.get("elements") or []
    keep = []
    for e in elems[:400]:
        f = e.get("frame") or e.get("bounds") or {}
        keep.append({"id": e.get("id"), "role": e.get("role"), "label": e.get("label") or e.get("title"),
                     "value": e.get("value"), "actionable": e.get("is_actionable", e.get("actionable")),
                     "frame": f})
    return {"count": len(elems), "elements": keep}


def find_ui_element(a):
    m = ghost.mcp()
    query = a["text"]
    items = m.ocr_items()
    phrase, hit = m.find_text(items, [query], bool(a.get("exact", False)))
    out = {"query": query, "ocr": []}
    for it in items:
        if query.lower() in it["text"].lower():
            out["ocr"].append({"text": it["text"], "x": it.get("cx"), "y": it.get("cy"), "w": it.get("w"), "h": it.get("h")})
    if a.get("use_accessibility", True):
        try:
            els = ui_elements({"app": a.get("app", "frontmost")}).get("elements", [])
            out["accessibility"] = [e for e in els if query.lower() in str(e.get("label") or "").lower()][:10]
        except ToolFailed as e:
            out["accessibility_error"] = str(e)
    out["found"] = bool(out["ocr"] or out.get("accessibility"))
    return out


def osascript(script):
    p = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, text=True, timeout=30)
    if p.returncode != 0:
        raise ToolFailed(p.stderr.strip()[:300] or "osascript failed")
    return p.stdout.strip()


def terminal(a, ctx=None):
    """Run a shell command. It is killed (with its whole process group) by Ghost's emergency
    stop, by cancelling the MAX task, or on timeout."""
    cmd, timeout = a["command"], min(int(a.get("timeout", 120)), 600)
    owner = getattr(ctx, "tid", None)
    checks = {"next": 0.0}

    def should_stop():
        if ctx is not None and ctx.cancelled:
            return "task cancelled"
        now = time.time()
        if now >= checks["next"]:  # ghostd round trip at most twice a second
            checks["next"] = now + 0.5
            reason = ghost.stopped()
            if reason:
                return "emergency stop (%s)" % reason
        return None

    def run():
        res = procs.run_shell(cmd, cwd=a.get("cwd"), timeout=timeout, owner=owner, should_stop=should_stop)
        if res.get("stopped"):
            raise ghost.Halted("The terminal command was killed: %s. Do not run it again." % res["stop_reason"])
        return res
    return ghost.guarded("terminal", {"command": cmd, "cwd": a.get("cwd")}, run)


terminal.needs_ctx = True


def browser(method, gate=None):
    def fn(a):
        call = lambda: getattr(BROWSER, method)(a)  # noqa: E731
        if gate:
            label = a.get("name") or a.get("text") or a.get("label") or a.get("selector") or a.get("url") or ""
            return ghost.guarded(gate, dict(a, text=str(label)[:120]), call)
        return call()
    return fn


def task_tool(name):
    def fn(a, ctx=None):
        if ctx is None:
            raise ToolFailed("%s is only available inside a MAX agent task (POST /v1/agent/tasks)" % name)
        return ctx.task_tool(name, a)
    fn.needs_ctx = True
    return fn


# ---------------------------------------------------------------------------
# registry
# ---------------------------------------------------------------------------

def T(name, desc, params, fn, kind):
    return {"name": name, "description": desc, "parameters": params, "fn": fn, "kind": kind}


TOOLS = [
    # Screen perception (read-only)
    T("capture_screen", "Screenshot of the main screen (JPEG). Returns image plus scale to convert pixels to points.",
      obj({"max_width": {"type": "integer", "minimum": 640, "maximum": 2560}, "quality": {"type": "integer", "minimum": 30, "maximum": 90}}),
      capture_screen, "observe"),
    T("capture_window", "Screenshot of one app window.", obj({"app": {"type": "string"}, "title": {"type": "string"}}),
      capture_window, "observe"),
    T("capture_region", "Screenshot of a screen region in points (use to zoom into small UI or text).",
      obj({"x": {"type": "number"}, "y": {"type": "number"}, "w": {"type": "number", "exclusiveMinimum": 0},
           "h": {"type": "number", "exclusiveMinimum": 0}}, ["x", "y", "w", "h"]), capture_region, "observe"),
    T("get_screen_dimensions", "Screen sizes and positions in points.", obj(),
      lambda a: {"screens": ghost.run_tool("computer_status", {}).get("screens")}, "observe"),
    T("get_active_window", "Frontmost app and its front window.", obj(),
      lambda a: (lambda r: {"frontmost": r.get("frontmost"), "window": (r.get("windows") or [None])[0]})(
          ghost.run_tool("list_windows", {})), "observe"),
    T("get_accessibility_tree", "macOS accessibility tree of an app (Peekaboo).",
      obj({"app": {"type": "string", "description": "App name, or frontmost."}, "max_chars": {"type": "integer"}}),
      ax_tree, "observe"),
    T("detect_ui_elements", "Actionable UI elements (role, label, frame) of an app via accessibility.",
      obj({"app": {"type": "string"}}), ui_elements, "observe"),
    T("extract_screen_text", "OCR text of the screen or a region, with centre coordinates in points.",
      obj({"x": {"type": "number"}, "y": {"type": "number"}, "w": {"type": "number"}, "h": {"type": "number"}}),
      lambda a: {"text": ghost.run_tool("get_ocr", {"region": [a["x"], a["y"], a["w"], a["h"]]} if "w" in a else {})[0]["text"]},
      "observe"),
    T("find_ui_element", "Find a control by its visible text via OCR and accessibility; returns candidate points.",
      obj({"text": {"type": "string"}, "app": {"type": "string"}, "exact": {"type": "boolean"},
           "use_accessibility": {"type": "boolean"}}, ["text"]), find_ui_element, "observe"),
    T("get_mouse_position", "Current pointer position in points.", obj(),
      lambda a: ghost.run_tool("computer_status", {}).get("pointer"), "observe"),

    # Native macOS control (gated)
    T("mouse_move", "Move the real pointer.", obj(dict(POINT)),
      lambda a: ghost.run_tool("move_pointer", dict(zip(("x", "y"), point(a)))), "act"),
    T("mouse_hover", "Move the pointer and wait so hover menus/tooltips appear.",
      obj(dict(POINT, seconds={"type": "number", "minimum": 0, "maximum": 5})),
      lambda a: (ghost.run_tool("move_pointer", dict(zip(("x", "y"), point(a)))),
                 ghost.run_tool("wait", {"seconds": a.get("seconds", 0.8)}))[0], "act"),
    T("mouse_click", "Left click at a point.", obj(dict(POINT)),
      lambda a: ghost.run_tool("click", dict(zip(("x", "y"), point(a)))), "act"),
    T("mouse_double_click", "Double click at a point.", obj(dict(POINT)),
      lambda a: ghost.run_tool("click", dict(zip(("x", "y"), point(a)), count=2)), "act"),
    T("mouse_right_click", "Right click at a point.", obj(dict(POINT)),
      lambda a: ghost.run_tool("click", dict(zip(("x", "y"), point(a)), button="right")), "act"),
    T("mouse_drag", "Drag from one point to another (from_x/from_y/to_x/to_y in points).",
      obj({"from_x": {"type": "number"}, "from_y": {"type": "number"}, "to_x": {"type": "number"},
           "to_y": {"type": "number"}}, ["from_x", "from_y", "to_x", "to_y"]),
      lambda a: ghost.run_tool("drag", a), "act"),
    T("mouse_scroll", "Scroll; dy>0 scrolls down. Optional point to scroll at.",
      obj(dict(POINT, dy={"type": "number"}, dx={"type": "number"}), ["dy"]),
      lambda a: ghost.run_tool("scroll", dict({"dy": a["dy"], "dx": a.get("dx", 0)},
                                              **(dict(zip(("x", "y"), point(a))) if ("x" in a or "nx" in a) else {}))),
      "act"),
    T("keyboard_type", "Type into the focused field in the specified app.", obj({"text": {"type": "string", "minLength": 1}, "app": {"type": "string", "minLength": 1}}, ["text", "app"]),
      lambda a: ghost.run_tool("type_text", {"text": a["text"], "app": a["app"]}), "act"),
    T("keyboard_press", "Press a key in the specified app.", obj({"key": {"type": "string"}, "app": {"type": "string", "minLength": 1}}, ["key", "app"]),
      lambda a: ghost.run_tool("press_key", {"keys": a["key"], "app": a["app"]}), "act"),
    T("keyboard_shortcut", "Press a shortcut in the specified app.", obj({"keys": {"type": "string"}, "app": {"type": "string", "minLength": 1}}, ["keys", "app"]),
      lambda a: ghost.run_tool("press_key", {"keys": a["keys"], "app": a["app"]}), "act"),
    T("open_application", "Open or switch to an app, optionally with a file or URL.",
      obj({"app": {"type": "string"}, "target": {"type": "string"}}),
      lambda a: ghost.run_tool("open_app", a), "act"),
    T("close_application", "Quit an app (it may ask to save).", obj({"app": {"type": "string"}}, ["app"]),
      lambda a: ghost.guarded("close_app", a, lambda: osascript('tell application "%s" to quit' % a["app"].replace('"', ''))
                              or {"quit": a["app"]}), "act"),
    T("switch_application", "Bring an app to the front.", obj({"app": {"type": "string"}}, ["app"]),
      lambda a: ghost.run_tool("focus_app", a), "act"),
    T("list_running_applications", "Running and installed apps.", obj({"query": {"type": "string"}}),
      lambda a: ghost.run_tool("list_apps", a), "observe"),
    T("read_clipboard", "Read clipboard text.", obj(),
      lambda a: {"text": subprocess.run(["/usr/bin/pbpaste"], capture_output=True, text=True, timeout=10).stdout[:8000]},
      "observe"),
    T("write_clipboard", "Put text on the clipboard.", obj({"text": {"type": "string"}}, ["text"]),
      lambda a: ghost.guarded("write_clipboard", a, lambda: subprocess.run(["/usr/bin/pbcopy"], input=a["text"], text=True,
                                                                           timeout=10).returncode == 0 and {"ok": True}),
      "act"),
    T("execute_terminal_command", "Run a shell command (zsh). Always needs the user's approval. Returns stdout, stderr, exit_code.",
      obj({"command": {"type": "string", "minLength": 1}, "cwd": {"type": "string"},
           "timeout": {"type": "integer", "minimum": 1, "maximum": 600}}, ["command"]), terminal, "act"),

    # Browser (Playwright)
    T("browser_open", "Open the MAX browser (persistent Chrome profile), optionally at a URL.",
      obj({"url": {"type": "string"}, "new_tab": {"type": "boolean"}}), browser("open", "browser_navigate"), "browser"),
    T("browser_navigate", "Go to a URL in the current tab.", obj({"url": {"type": "string"}, "wait_until": {"type": "string",
      "enum": ["load", "domcontentloaded", "networkidle"]}}, ["url"]), browser("navigate", "browser_navigate"), "browser"),
    T("browser_get_dom", "Visible interactive elements (tag, role, name, id, href) of the page.",
      obj({"include_html": {"type": "boolean"}, "max_chars": {"type": "integer"}}), browser("get_dom"), "browser"),
    T("browser_get_accessibility_tree", "ARIA snapshot of the page (or a selector).",
      obj({"selector": {"type": "string"}, "max_chars": {"type": "integer"}}), browser("get_accessibility_tree"), "browser"),
    T("browser_screenshot", "Screenshot of the browser page.", obj({"full_page": {"type": "boolean"}}),
      browser("screenshot"), "browser"),
    T("browser_find_element", "Count and locate elements matching a locator.", obj(dict(LOCATOR)),
      browser("find_element"), "browser"),
    T("browser_click", "Click an element (prefer role+name, label or selector).",
      obj(dict(LOCATOR, button={"type": "string", "enum": ["left", "right", "middle"]}, count={"type": "integer", "minimum": 1, "maximum": 3})),
      browser("click", "browser_click"), "browser"),
    T("browser_hover", "Hover an element.", obj(dict(LOCATOR)), browser("hover", "browser_hover"), "browser"),
    T("browser_type", "Fill a field (clear=true) or type into it; submit=true presses Enter.",
      obj(dict(LOCATOR, value={"type": "string"}, clear={"type": "boolean"}, submit={"type": "boolean"}), ["value"]),
      browser("type", "browser_type"), "browser"),
    T("browser_scroll", "Scroll the page (dy) or scroll an element into view.",
      obj(dict(LOCATOR, dx={"type": "number"}, dy={"type": "number"})), browser("scroll"), "browser"),
    T("browser_select", "Choose an option in a <select>.", obj(dict(LOCATOR, option={"type": "string"}), ["option"]),
      browser("select", "browser_select"), "browser"),
    T("browser_upload_file", "Attach local files to a file input. Needs approval.",
      obj(dict(LOCATOR, paths={"type": "array", "items": {"type": "string"}, "minItems": 1}), ["paths"]),
      browser("upload_file", "browser_upload_file"), "browser"),
    T("browser_download_file", "Download by clicking an element or from a URL into ~/Downloads.",
      obj(dict(LOCATOR, url={"type": "string"})), browser("download_file", "browser_download_file"), "browser"),
    T("browser_get_tabs", "List open tabs.", obj(), browser("get_tabs"), "browser"),
    T("browser_switch_tab", "Switch to a tab by index.", obj({"index": {"type": "integer", "minimum": 0}}, ["index"]),
      browser("switch_tab"), "browser"),
    T("browser_wait_for_element", "Wait until an element is visible/attached/hidden.",
      obj(dict(LOCATOR, state={"type": "string", "enum": ["visible", "attached", "hidden", "detached"]},
               timeout={"type": "number", "minimum": 0.5, "maximum": 120})), browser("wait_for_element"), "browser"),
    T("browser_extract_content", "Text content of the page or an element.",
      obj(dict(LOCATOR, max_chars={"type": "integer"})), browser("extract_content"), "browser"),
    T("browser_go_back", "Browser back.", obj(), browser("back", "browser_navigate"), "browser"),
    T("browser_go_forward", "Browser forward.", obj(), browser("forward", "browser_navigate"), "browser"),

    # Task management (agent tasks only)
    T("create_task", "Record the plan: ordered steps for the objective.",
      obj({"steps": {"type": "array", "items": {"type": "string"}, "minItems": 1}}, ["steps"]), task_tool("create_task"), "task"),
    T("update_task", "Mark a plan step pending/in_progress/done/failed with a note.",
      obj({"step": {"type": "integer", "minimum": 0}, "status": {"type": "string", "enum": ["pending", "in_progress", "done", "failed"]},
           "note": {"type": "string"}}, ["step", "status"]), task_tool("update_task"), "task"),
    T("verify_action", "Check the screen: fresh screenshot plus whether expected text is visible.",
      obj({"expect_text": {"type": "string"}, "absent_text": {"type": "string"}}), task_tool("verify_action"), "task"),
    T("retry_action", "Re-run the previous tool call (optionally with changed arguments).",
      obj({"arguments": {"type": "object"}}), task_tool("retry_action"), "task"),
    T("save_checkpoint", "Save progress under a name.", obj({"name": {"type": "string"}}, ["name"]),
      task_tool("save_checkpoint"), "task"),
    T("restore_checkpoint", "Return to a saved checkpoint.", obj({"name": {"type": "string"}}, ["name"]),
      task_tool("restore_checkpoint"), "task"),
    T("pause_execution", "Pause and wait for the user (e.g. login, CAPTCHA, a decision).",
      obj({"reason": {"type": "string"}}, ["reason"]), task_tool("pause_execution"), "task"),
    T("resume_execution", "Continue after a pause.", obj(), task_tool("resume_execution"), "task"),
    T("cancel_execution", "Stop the task without completing it.", obj({"reason": {"type": "string"}}, ["reason"]),
      task_tool("cancel_execution"), "task"),
    T("complete_task", "Finish the task. Give the outcome and the evidence you observed.",
      obj({"summary": {"type": "string"}, "evidence": {"type": "string", "minLength": 5}}, ["summary", "evidence"]),
      task_tool("complete_task"), "task"),
]

BY_NAME = {t["name"]: t for t in TOOLS}
for _t in TOOLS:
    jsonschema.Draft202012Validator.check_schema(_t["parameters"])
_VALIDATORS = {t["name"]: jsonschema.Draft202012Validator(t["parameters"]) for t in TOOLS}


def openai_tools(kinds=None):
    return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                              "parameters": t["parameters"]}}
            for t in TOOLS if not kinds or t["kind"] in kinds]


def validate(name, args):
    if name not in BY_NAME:
        raise ToolFailed("unknown tool %r" % name)
    if isinstance(args, str):
        try:
            args = json.loads(args or "{}")
        except ValueError as e:
            raise ToolFailed("arguments are not valid JSON: %s" % e)
    if not isinstance(args, dict):
        raise ToolFailed("arguments must be a JSON object")
    errors = sorted(_VALIDATORS[name].iter_errors(args), key=lambda e: list(e.path))
    if errors:
        raise ToolFailed("invalid arguments for %s: %s" % (
            name, "; ".join("%s: %s" % ("/".join(map(str, e.path)) or "(root)", e.message) for e in errors[:5])))
    return args


def execute(name, args, ctx=None):
    """Validate and run a tool. Returns a dict (may include image_b64). Raises ToolFailed / ghost.Blocked."""
    args = validate(name, args)
    fn = BY_NAME[name]["fn"]
    try:
        result = fn(args, ctx) if getattr(fn, "needs_ctx", False) else fn(args)
    except (ToolFailed, ghost.Blocked):
        raise
    except Exception as e:
        raise ToolFailed("%s: %s" % (type(e).__name__, str(e)[:400]))
    if isinstance(result, list):  # raw Ghost content list
        text = " ".join(c.get("text", "") for c in result if c.get("type") == "text")
        img = next((c["data"] for c in result if c.get("type") == "image"), None)
        result = {"result": text}
        if img:
            result["image_b64"] = img
    return result if isinstance(result, dict) else {"result": result}
