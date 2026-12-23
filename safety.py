"""Emergency-stop watchdog for the Ghost server (independent of every AI model).

ghostd enforces the stop itself (see ghostd/main.swift "Safety controller"): it
latches when the user presses Escape during automation, takes over the mouse or
keyboard, presses the stop button, or when focus leaves the window being typed
into; while latched it refuses all mouse/keyboard input.

This monitor makes the rest of Ghost follow that state:
  - polls ghostd several times a second; on a new stop it cancels every voice
    task, routine run and other registered worker (on_stop handlers), records
    the event, and notifies subscribers (the voice relay, the UI);
  - tells ghostd automation is busy while tasks are active, so Escape between
    steps (screenshots, model thinking) still stops;
  - stop() / resume() are what the UI's stop button and "Resume Max" call;
  - keeps a local latch too, so a stop from the UI holds even if ghostd is down
    or too old to support the safety commands.
Nothing is ever resumed automatically: resume() only lifts the block; cancelled
tasks stay cancelled.
"""

import json
import os
import threading
import time

REASONS = {
    "escape": "you pressed Escape",
    "user_mouse": "you took over the mouse",
    "user_keyboard": "you started typing",
    "focus_lost": "the window being typed into lost focus",
    "ui": "you pressed Stop",
    "remote": "Stop was pressed remotely",
    "client_disconnected": "the controlling session disconnected",
}


def describe(reason):
    return REASONS.get(reason or "", reason or "emergency stop")


class SafetyMonitor:
    def __init__(self, query, command, log_dir=None, interval=0.15, log=None):
        """query() -> ghostd safety dict or None; command(cmd, **kw) -> reply dict or None."""
        self.query = query
        self.command = command
        self.interval = interval
        self.log = log or (lambda msg: None)
        self.log_path = os.path.join(log_dir, "safety.jsonl") if log_dir else None
        self.lock = threading.RLock()
        self.on_stop = []          # fn(event): cancel workers
        self.manual_takeover = None
        self.takeover_latched = False
        self.subscribers = []      # fn(event): notify UIs / voice sessions
        self.busy_fns = []         # fn() -> bool: is any automation active?
        self.takeover_fns = []
        self._takeover_active = False
        self._last_takeover = 0.
        self.daemon = None         # last ghostd safety state
        self.daemon_ok = False
        self.local = None          # {"reason", "detail", "since", "source"} when stopped locally
        self.seen_seq = None
        self.events = []
        self.thread = None
        self._last_busy = 0.0

    # -- wiring ---------------------------------------------------------------------

    def add_stop_handler(self, fn):
        self.on_stop.append(fn)

    def set_manual_takeover_handler(self, fn):
        self.manual_takeover=fn

    def add_busy_check(self, fn):
        self.busy_fns.append(fn)
    def add_takeover_check(self, fn):
        self.takeover_fns.append(fn)

    def subscribe(self, fn):
        with self.lock:
            self.subscribers.append(fn)
        return lambda: self._unsubscribe(fn)

    def _unsubscribe(self, fn):
        with self.lock:
            if fn in self.subscribers:
                self.subscribers.remove(fn)

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._loop, name="safety-watchdog", daemon=True)
        self.thread.start()

    # -- state ----------------------------------------------------------------------

    def stopped(self):
        with self.lock:
            return bool(self.local) or bool(self.daemon and self.daemon.get("stopped") and not self.takeover_latched)

    def status(self):
        with self.lock:
            d = self.daemon or {}
            stopped = self.stopped()
            reason = (self.local or {}).get("reason") or (d.get("reason") if d.get("stopped") else None)
            since = (self.local or {}).get("since") or (d.get("since") if d.get("stopped") else None)
            return {"stopped": stopped, "reason": reason, "text": describe(reason) if stopped else "",
                    "since": since, "daemon_ok": self.daemon_ok,
                    "monitor": {"tap": d.get("tap"), "keys": d.get("tap_sees_keys"),
                                "mouse": d.get("tap_sees_mouse"), "listen_access": d.get("listen_access")},
                    "running": d.get("running"), "automation_active": bool(d.get("automation_active")), "takeover_paused": self.takeover_latched,
                    "last_stop": next((e.get("cancelled") for e in reversed(self.events)
                                       if e.get("type") == "stopped"), None) if stopped else None,
                    "events": self.events[-10:]}

    def blocked_error(self):
        """Message for a desktop action refused while stopped, or None."""
        if not self.stopped():
            return None
        st = self.status()
        return ("Max is stopped (%s). Desktop actions are blocked until the user resumes Max. Do not retry; "
                "wait for the user's next instruction." % st["text"])

    # -- control --------------------------------------------------------------------

    def stop(self, reason="ui", detail="", source="ui"):
        """Emergency stop: latch ghostd (ends the input in progress, releases held keys/buttons),
        then cancel every worker. Works even if ghostd is unreachable."""
        reply = self.command("estop", reason=reason, detail=detail)
        st = (reply or {}).get("safety")
        with self.lock:
            self.takeover_latched=False
            self.local = {"reason": reason, "detail": detail, "since": time.time(), "source": source}
            if st:
                self.daemon, self.daemon_ok = st, True
                self.seen_seq = st.get("stop_seq")
        self._fire({"type": "stopped", "reason": reason, "detail": detail, "source": source,
                    "daemon": bool(st)})
        return self.status()

    def resume(self, by="ui"):
        """The user lifts the stop. Cancelled tasks stay cancelled."""
        was = self.status()
        reply = self.command("arm")
        st = (reply or {}).get("safety")
        with self.lock:
            self.local = None
            self.takeover_latched=False
            if st:
                self.daemon, self.daemon_ok = st, True
        if was["stopped"]:
            self._record({"type": "resumed", "by": by, "was": was["reason"]})
            self._notify({"type": "resumed", "by": by, "was": was["reason"]})
        return self.status()

    def give_back_control(self):
        with self.lock:
            if self.local or (self.daemon and self.daemon.get("stopped") and not self.takeover_latched):
                return False
            if not self.takeover_latched:
                return True
            reply=self.command("arm")
            st=(reply or {}).get("safety")
            if not st or st.get("stopped") is not False:
                return False
            self.daemon=st;self.daemon_ok=True;self.takeover_latched=False
        event={"type":"control_returned","by":"user","at":time.time()}
        self._record(event);self._notify(event)
        return True

    # -- watchdog -------------------------------------------------------------------

    def poll_once(self):
        st = self.query()
        fire = None
        with self.lock:
            self.daemon_ok = st is not None
            if st is None:
                return
            prev = self.daemon or {}
            self.daemon = st
            seq = st.get("stop_seq")
            if self.seen_seq is None:
                self.seen_seq = seq
                if st.get("stopped"):  # stopped before Ghost started: make the workers follow it
                    fire = st
            elif seq is not None and seq != self.seen_seq:
                self.seen_seq = seq
                if st.get("stopped"):
                    fire = st
            if not st.get("stopped") and prev.get("stopped") and not self.local:
                self.takeover_latched=False
                self._record({"type": "resumed", "by": "ghostd"})
        if fire:
            ev={"type":"stopped","reason":fire.get("reason"),"detail":fire.get("detail"),"source":"ghostd","daemon":True}
            # The native daemon remains physically latched. A manual takeover
            # preserves pending jobs instead of treating it as an emergency Stop.
            paused=False
            if self.manual_takeover and not self.local and ev["reason"] in ("user_mouse","user_keyboard"):
                try:
                    self.manual_takeover(ev)
                    with self.lock:self.takeover_latched=True
                    paused=True
                    notice=dict(ev,type="control_taken",text="User has mouse and keyboard control. Wait for Give Back Control before foreground actions.",at=time.time())
                    self._record(notice);self._notify(notice)
                except Exception as e:self.log("manual takeover could not be held: "+str(e))
            if not paused:self._fire(ev)
        if any(self._safe(fn) for fn in self.busy_fns) and time.time() - self._last_busy > 1.0:
            self._last_busy = time.time()
            self.command("busy", seconds=3)
        taking = any(self._safe(fn) for fn in self.takeover_fns)
        now = time.monotonic()
        if taking and (not self._takeover_active or now - self._last_takeover > 0.5):
            self.command("takeover_busy", seconds=1.5)
            self._last_takeover = now
        elif not taking and self._takeover_active:
            self.command("takeover_busy", seconds=0)
        self._takeover_active = taking

    def _loop(self):
        while True:
            try:
                self.poll_once()
            except Exception as e:
                self.log("safety watchdog error: %s" % e)
            time.sleep(self.interval)

    @staticmethod
    def _safe(fn):
        try:
            return bool(fn())
        except Exception:
            return False

    def _fire(self, event):
        event = dict(event, text=describe(event.get("reason")), at=time.time())
        self.log("SAFETY stop: %s (%s) source=%s" % (event.get("reason"), event.get("detail") or "",
                                                       event.get("source")))
        cancelled = []
        for fn in list(self.on_stop):
            try:
                cancelled.append(fn(event))
            except Exception as e:
                self.log("safety stop handler failed: %s" % e)
        event["cancelled"] = [c for c in cancelled if c]
        self._record(event)
        self._notify(event)

    def _notify(self, event):
        for fn in list(self.subscribers):
            try:
                fn(event)
            except Exception:
                pass

    def _record(self, event):
        event = dict(event, at=event.get("at") or time.time())
        with self.lock:
            self.events = (self.events + [event])[-50:]
        if self.log_path:
            try:
                os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
                with open(self.log_path, "a") as f:
                    f.write(json.dumps(event, default=str) + "\n")
            except OSError:
                pass
