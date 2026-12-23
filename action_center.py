"""Approval gate and audit log for every desktop action.

All tool calls (OpenCode via mcp_ghost, Gemini Live, routines) pass through
ActionCenter.begin()/end(). Mutating actions get before/after screenshots and,
depending on the approval mode, wait for a human decision in the web UI.
"""

import json
import os
import re
import threading
import time
import uuid
from collections import OrderedDict

READ_ONLY = frozenset({
    "computer_status", "list_windows", "list_apps", "screenshot", "get_ocr",
    "inspect_at", "wait", "list_routines", "chrome_find_tabs", "peekaboo_find_ui",
    # Memory tools change Ghost's notes, not the desktop.
    "remember", "recall", "forget", "recent_conversation",
})
# Calls that only orchestrate other (individually gated) calls.
META = frozenset({"ghost_task_save_screenshot", "run_routine", "stop_schedule", "delegate_coding", "coding_status", "coding_cancel"}) | frozenset("ghost_task_"+n for n in ("computer_status","list_windows","list_apps","screenshot","get_ocr","inspect_at","click_text","click","move_pointer","drag","scroll","type_text","press_key","window","open_app","focus_app","quit_app","chrome_find_tabs","chrome_focus_tab","chrome_close_tab","wait"))

MODES = ("off", "risky", "all", "paused")
MODE_HELP = {
    "off": "Never ask",
    "risky": "Ask for risky actions",
    "all": "Ask for every action",
    "paused": "Block all actions",
}

TERMINALS = frozenset(a.lower() for a in (
    "Terminal", "iTerm", "iTerm2", "Warp", "Alacritty", "kitty", "WezTerm",
    "Ghostty", "Hyper", "Tabby",
))
SENSITIVE_APPS = frozenset(a.lower() for a in (
    "Terminal", "iTerm", "iTerm2", "Warp", "Keychain Access", "Script Editor",
    "Automator", "Disk Utility", "Passwords", "1Password", "Bitwarden",
))
RISKY_WORDS = re.compile(
    r"\b(delete|remove|erase|trash|destroy|wipe|format|reset|uninstall|"
    r"send|pay|payment|purchase|buy|place\s+order|checkout|transfer|withdraw|donate|"
    r"submit|confirm|publish|post|tweet|share|sign\s*out|log\s*out|"
    r"unsubscribe|cancel\s+(?:subscription|plan|account)|deactivate|revoke|"
    r"approve|merge|deploy|force|overwrite|replace\s+all|discard)\b",
    re.IGNORECASE,
)
RISKY_SHELL = re.compile(r"\b(sudo|rm\s+-|mkfs|dd\s+if=|chmod\s+-R|chown\s+-R|curl\b.*\|\s*(sh|bash|zsh)|git\s+push|shutdown|reboot|killall)\b", re.IGNORECASE)
RISKY_KEYS = (
    ("cmd", "q"), ("cmd", "option", "esc"), ("cmd", "delete"), ("cmd", "backspace"),
    ("cmd", "shift", "delete"), ("cmd", "shift", "backspace"), ("cmd", "option", "delete"),
    ("ctrl", "cmd", "q"), ("cmd", "shift", "q"),
)


def _key_tokens(keys):
    combos = re.split(r"[\s,]+", (keys or "").lower().strip())
    out = []
    for combo in combos:
        if not combo:
            continue
        parts = [p for p in re.split(r"[+\-]", combo) if p]
        norm = {"command": "cmd", "⌘": "cmd", "control": "ctrl", "alt": "option",
                "opt": "option", "⌥": "option", "escape": "esc", "return": "enter",
                "backspace": "backspace", "del": "delete"}
        out.append(frozenset(norm.get(p, p) for p in parts))
    return out


def assess(tool, args, ctx=None):
    """Return (level, reasons). level is 'safe', 'normal' or 'risky'."""
    ctx = ctx or {}
    args = args or {}
    if tool in READ_ONLY:
        return "safe", []
    if tool in META:
        return "normal", []
    front = str(ctx.get("frontmost") or "").lower()
    in_terminal = any(t in front for t in TERMINALS)
    reasons = []

    if tool == "press_key":
        combos = _key_tokens(str(args.get("keys", "")))
        for c in combos:
            if any(frozenset(r) <= c for r in RISKY_KEYS):
                reasons.append("shortcut %s can quit apps or delete data" % "+".join(sorted(c)))
            if in_terminal and ({"enter"} <= c or {"kp_enter"} <= c):
                reasons.append("presses Return in a terminal (%s)" % ctx.get("frontmost"))
    elif tool == "type_text":
        text = str(args.get("text", ""))
        if ctx.get("secure_field"):
            reasons.append("types into a password field")
        if in_terminal and ("\n" in text or "\r" in text):
            reasons.append("types a command plus Return into a terminal")
        if RISKY_SHELL.search(text):
            reasons.append("text looks like a dangerous shell command")
    elif tool in ("click_text", "click", "drag"):
        label = str(args.get("text") or ctx.get("target_label") or "")
        m = RISKY_WORDS.search(label)
        if m:
            reasons.append('clicks "%s" (%s)' % (label[:60], m.group(0).lower()))
    elif tool in ("quit_app", "close_app"):
        reasons.append("quits %s (unsaved work may be lost)" % args.get("app", "an app"))
    elif tool == "schedule_routine":
        steps = " → ".join("%s %s" % (st.get("tool"), json.dumps(st.get("args") or {}, ensure_ascii=False)[:60])
                           for st in (args.get("steps") or [])[:8] if isinstance(st, dict))
        when = ("every %s min" % args.get("every_minutes")) if args.get("every_minutes") else ("daily at %s" % args.get("daily_time"))
        if args.get("for_minutes"):
            when += " for %s min" % args.get("for_minutes")
        reasons.append("schedules '%s' %s, running without further approval: %s" % (args.get("name"), when, steps))
    elif tool == "terminal":
        cmd = str(args.get("command", ""))
        reasons.append("runs a terminal command: %s" % cmd[:120])
        if RISKY_SHELL.search(cmd):
            reasons.append("command looks destructive or privileged")
    elif tool == "browser_upload_file":
        reasons.append("uploads local files to a website: %s" % ", ".join(map(str, args.get("paths") or []))[:160])
    elif tool in ("browser_click", "browser_type", "browser_select"):
        label = str(args.get("text") or args.get("name") or "")
        m = RISKY_WORDS.search(label)
        if m:
            reasons.append('browser %s "%s" (%s)' % (tool.split("_", 1)[1], label[:60], m.group(0).lower()))
        if tool == "browser_type" and args.get("submit"):
            reasons.append("submits a web form")
    elif tool == "install_chrome_extension":
        src = str(args.get("source", ""))
        kind = "an unpacked extension from " + src if src.startswith(("/", "~", ".")) or args.get("unpacked") else "Chrome extension " + src
        reasons.append("installs %s (extensions can read and change data on websites)" % kind[:120])
    elif tool == "peekaboo_click_ui":
        reasons.append("clicks an exact native accessibility element through Peekaboo: "+str(args.get("verified_label") or "")[:140])
    elif tool == "delegate_coding_edit":
        reasons.append("allows OpenCode to edit files in %s: %s" % (args.get("workspace", ""),
                                                                    str(args.get("objective", ""))[:120]))
    elif tool == "open_app":
        app = str(args.get("app", "")).lower()
        target = str(args.get("target", "")).lower()
        if app in SENSITIVE_APPS or any(app.startswith(s) for s in TERMINALS):
            reasons.append("opens %s" % args.get("app"))
        if target.endswith((".command", ".sh", ".app", ".pkg", ".dmg", ".scpt", ".workflow")):
            reasons.append("opens an executable file")
    return ("risky" if reasons else "normal"), reasons


def needs_approval(mode, level):
    if level == "safe":
        return False
    if mode == "all":
        return True
    if mode == "risky":
        return level == "risky"
    return False


def summarize(tool, args):
    a = args or {}
    if tool == "peekaboo_click_ui":
        return "Peekaboo click: "+str(a.get("verified_label") or "unknown target")[:120]
    if tool == "click_text":
        return 'click "%s"' % str(a.get("text", ""))[:80]
    if tool in ("click", "move_pointer", "inspect_at"):
        return "%s at %s,%s" % (tool.replace("_", " "), a.get("x"), a.get("y"))
    if tool == "drag":
        return "drag %s,%s → %s,%s" % (a.get("from_x"), a.get("from_y"), a.get("to_x"), a.get("to_y"))
    if tool == "type_text":
        t = str(a.get("text", ""))
        return "type %s" % json.dumps(t[:80] + ("…" if len(t) > 80 else ""), ensure_ascii=False)
    if tool == "press_key":
        return "press %s" % a.get("keys", "")
    if tool == "scroll":
        return "scroll dy=%s dx=%s" % (a.get("dy"), a.get("dx", 0))
    if tool in ("delegate_coding", "delegate_coding_edit"):
        return "OpenCode coding (%s): %s" % (a.get("mode", "read-only"), str(a.get("objective", ""))[:80])
    if tool in ("coding_status", "coding_cancel"):
        return "%s %s" % (tool.replace("_", " "), a.get("task_id", ""))
    if tool == "open_app":
        return "open %s" % " ".join(str(x) for x in (a.get("app"), a.get("target")) if x)
    if tool == "focus_app":
        return "focus %s" % a.get("app", "")
    if tool == "window":
        return "window %s %s" % (a.get("action", ""), a.get("app", "front"))
    if tool == "wait":
        return "wait %ss" % a.get("seconds")
    if tool == "install_chrome_extension":
        return "install Chrome extension %s" % str(a.get("source", ""))[:90]
    if tool == "terminal":
        return "terminal: %s" % str(a.get("command", ""))[:100]
    if tool == "quit_app":
        return "quit %s" % a.get("app", "")
    if tool == "schedule_routine":
        return "schedule %s every %s min" % (a.get("name", ""), a.get("every_minutes")) if a.get("every_minutes") \
            else "schedule %s daily %s" % (a.get("name", ""), a.get("daily_time"))
    if tool == "close_app":
        return "quit %s" % a.get("app", "")
    if tool == "write_clipboard":
        return "copy %d chars to clipboard" % len(str(a.get("text", "")))
    if tool.startswith("browser_"):
        what = a.get("text") or a.get("url") or a.get("selector") or ""
        return "browser %s %s" % (tool.split("_", 1)[1].replace("_", " "), str(what)[:80])
    if tool == "run_routine":
        return "run routine %s" % (a.get("name") or a.get("id") or "")
    return tool.replace("_", " ")


class ActionCenter:
    """Thread-safe approval queue + action log.

    capture(width) -> JPEG bytes or None, context(tool, args) -> dict are
    injected so this module stays free of Ghost Pointer specifics.
    """

    def __init__(self, data_dir, capture=None, context=None, approval_timeout=120.0,
                 keep=400, notify=None, trusted=None):
        self.data_dir = data_dir
        self.shot_dir = os.path.join(data_dir, "actions")
        self.log_path = os.path.join(self.shot_dir, "log.jsonl")
        self.settings_path = os.path.join(data_dir, "settings.json")
        self.capture = capture or (lambda width: None)
        self.context = context or (lambda tool, args: {})
        self.approval_timeout = approval_timeout
        self.keep = keep
        self.notify = notify or (lambda event: None)
        # trusted(source) -> True skips approval prompts (pause and logging still apply), e.g. a scheduled
        # routine the user approved as a whole.
        self.trusted = trusted or (lambda source: False)
        # blocked() -> message while the emergency stop is active (set by server.py), else None.
        self.blocked = lambda: None
        self.lock = threading.Lock()
        self.records = OrderedDict()
        self.waiters = {}
        os.makedirs(self.shot_dir, exist_ok=True)
        self.mode = self._load_settings().get("approval_mode", "risky")
        if self.mode not in MODES:
            self.mode = "risky"
        self._load_log()

    # -- persistence ------------------------------------------------------

    def _load_settings(self):
        try:
            with open(self.settings_path) as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_settings(self):
        data = self._load_settings()
        data["approval_mode"] = self.mode
        tmp = self.settings_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, self.settings_path)

    def _load_log(self):
        try:
            with open(self.log_path) as f:
                lines = f.readlines()[-self.keep:]
        except OSError:
            return
        for line in lines:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and rec.get("id"):
                if rec.get("status") in ("pending", "running"):
                    rec["status"] = "interrupted"
                self.records[rec["id"]] = rec

    def _append_log(self, rec):
        try:
            with open(self.log_path, "a") as f:
                f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
        except OSError:
            pass

    def _compact(self):
        """Drop old records/screenshots beyond self.keep. Caller holds lock."""
        while len(self.records) > self.keep:
            old_id, _ = self.records.popitem(last=False)
            for which in ("before", "after"):
                try:
                    os.unlink(self._shot(old_id, which))
                except OSError:
                    pass
        try:
            if os.path.getsize(self.log_path) > 4 * 1024 * 1024:
                tmp = self.log_path + ".tmp"
                with open(tmp, "w") as f:
                    for rec in self.records.values():
                        f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
                os.replace(tmp, self.log_path)
        except OSError:
            pass

    def _shot(self, action_id, which):
        return os.path.join(self.shot_dir, "%s-%s.jpg" % (action_id, which))

    def image_path(self, action_id, which):
        """Validated screenshot path for untrusted ids, or None."""
        if not re.fullmatch(r"[0-9a-f]{12}", action_id or "") or which not in ("before", "after"):
            return None
        return self._shot(action_id, which)

    def _snap(self, action_id, which):
        try:
            data = self.capture(960)
        except Exception:
            data = None
        if not data:
            return False
        try:
            with open(self._shot(action_id, which), "wb") as f:
                f.write(data)
            return True
        except OSError:
            return False

    # -- settings ---------------------------------------------------------

    def set_mode(self, mode):
        if mode not in MODES:
            raise ValueError("mode must be one of " + ", ".join(MODES))
        with self.lock:
            self.mode = mode
            self._save_settings()
            waiting = list(self.waiters.items()) if mode in ("off", "paused") else []
        for action_id, _ in waiting:
            self.decide(action_id, mode == "off", by="mode:" + mode)
        self.notify({"type": "mode", "mode": mode})
        return mode

    # -- lifecycle --------------------------------------------------------

    def begin(self, tool, args, source="agent"):
        """Gate one call. Returns a record dict; record['allowed'] says whether to run it."""
        args = args or {}
        mutating = tool not in READ_ONLY and tool not in META
        ctx = {}
        if mutating:
            try:
                ctx = self.context(tool, args) or {}
            except Exception:
                ctx = {}
        level, reasons = assess(tool, args, ctx)
        shown = args
        if tool == "type_text" and ctx.get("secure_field"):
            shown = dict(args, text="•" * 8)
        rec = {
            "id": uuid.uuid4().hex[:12],
            "tool": tool,
            "args": _clip_args(shown),
            "summary": summarize(tool, shown),
            "redacted": shown is not args,
            "source": str(source or "agent")[:80],
            "level": level,
            "reasons": reasons,
            "frontmost": ctx.get("frontmost") or "",
            "started": time.time(),
            "status": "running",
            "mutating": mutating,
            "before": False,
            "after": False,
        }
        if not mutating:
            rec["allowed"] = True
            return rec

        import control_hold
        if control_hold.held() and not tool.startswith("peekaboo_bg_"):
            rec.update(status="blocked", allowed=False, decision="user-control", error=control_hold.block_message())
            self._store(rec)
            return rec
        with self.lock:
            mode = self.mode
        if mode == "paused":
            rec.update(status="blocked", allowed=False, decision="paused",
                       error="Ghost is paused. Resume it in Activity to allow actions.")
            self._store(rec)
            return rec
        if self._refuse_if_stopped(rec):
            return rec

        rec["before"] = self._snap(rec["id"], "before")
        if needs_approval(mode, level) and self.trusted(rec["source"]):
            rec["decision"], rec["decided_by"] = "approved", "trusted routine"
        elif needs_approval(mode, level):
            ev = threading.Event()
            rec["status"] = "pending"
            rec["expires"] = time.time() + self.approval_timeout
            with self.lock:
                self.waiters[rec["id"]] = (ev, rec)
            self._store(rec, persist=False)
            self.notify({"type": "pending", "action": rec})
            approved = ev.wait(self.approval_timeout)
            with self.lock:
                self.waiters.pop(rec["id"], None)
            if not approved:
                rec.update(decision="timeout", decided_by="timeout")
            if rec.get("decision") != "approved":
                rec.update(status="denied", allowed=False,
                           error="Not approved (%s)." % rec.get("decision", "denied"))
                self._store(rec)
                return rec
            rec["status"] = "running"
            if self._refuse_if_stopped(rec):  # stopped while the approval was pending
                return rec
        rec["allowed"] = True
        self._store(rec, persist=False)
        return rec

    def end(self, action_id, ok=True, error=None, result=None, timing=None):
        with self.lock:
            rec = self.records.get(action_id)
        if not rec:
            return None
        if rec.get("mutating"):
            time.sleep(0.25)
            rec["after"] = self._snap(action_id, "after")
        rec.update(status="ok" if ok else "error", finished=time.time())
        for k in ("exec_start", "exec_end", "lock_wait_ms"):
            if isinstance(timing, dict) and isinstance(timing.get(k), (int, float)):
                rec[k] = timing[k]
        if error:
            rec["error"] = str(error)[:500]
        if result is not None:
            rec["result"] = str(result)[:500]
        self._store(rec)
        return rec

    def _refuse_if_stopped(self, rec):
        try:
            msg = self.blocked()
        except Exception:
            msg = None
        if not msg:
            return False
        rec.update(status="blocked", allowed=False, decision="stopped", error=msg)
        self._store(rec)
        return True

    def deny_pending(self, by="emergency stop"):
        """Deny every approval still waiting (the user pressed stop)."""
        with self.lock:
            ids = list(self.waiters)
        return [i for i in ids if self.decide(i, False, by=by)]

    def decide(self, action_id, approve, by="user"):
        with self.lock:
            entry = self.waiters.get(action_id)
        if not entry:
            return False
        ev, rec = entry
        rec["decision"] = "approved" if approve else "denied"
        rec["decided_by"] = by
        ev.set()
        self.notify({"type": "decided", "id": action_id, "decision": rec["decision"]})
        return True

    def _store(self, rec, persist=True):
        with self.lock:
            self.records[rec["id"]] = rec
            self.records.move_to_end(rec["id"])
            if persist:
                self._append_log({k: v for k, v in rec.items() if k != "allowed"})
                self._compact()

    # -- queries ----------------------------------------------------------

    def pending(self):
        with self.lock:
            return [dict(rec) for _, rec in self.waiters.values()]

    def recent(self, limit=100):
        with self.lock:
            items = list(self.records.values())[-limit:]
        return [dict(r) for r in reversed(items)]

    def get(self, action_id):
        with self.lock:
            rec = self.records.get(action_id)
            return dict(rec) if rec else None


def _clip_args(args):
    out = {}
    for k, v in (args or {}).items():
        if isinstance(v, str) and len(v) > 2000:
            v = v[:2000] + "…"
        out[k] = v
    return out
