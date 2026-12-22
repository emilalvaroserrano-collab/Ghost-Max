"""Background execution of desktop tasks for the voice session (and the API).

The voice relay never waits for desktop actions: it submits them here and
answers the model at once. One worker thread runs tasks in FIFO order (each step
also takes the cross-process desktop lock via mcp_ghost.run_tool), publishes
progress events to subscribers, and supports pause / resume / cancel / modify.

Safety rules (P0):
  - Cancelling a running task also aborts the step in progress (on_abort ->
    ghostd "abort"), so a long type_text stops mid-way instead of finishing.
  - A step that ghostd halts (the user pressed Escape or the stop button, took
    over the mouse/keyboard, or focus left the target) cancels that task and
    every queued one: the user has taken control.
  - Tasks belong to an owner (a voice connection); when that connection ends,
    its tasks are cancelled (cancel_owner). While its link is reconnecting they
    are paused and hold before their next step.
  - Task state is persisted; after a restart, tasks that were active are marked
    "interrupted" and are never resumed automatically.
"""

import itertools
import json
import os
import threading
import time

ACTIVE = ("queued", "running", "paused")
FINAL = ("completed", "failed", "cancelled", "interrupted")


class TaskError(ValueError):
    pass


class LiveTaskManager:
    def __init__(self, execute, keep=50, store=None, on_abort=None):
        """execute(tool, args, source) -> result; raises on failure.
        on_abort(reason) stops the desktop command in progress (ghostd abort)."""
        self.execute = execute
        self.keep = keep
        self.on_abort = on_abort
        self.cond = threading.Condition()
        self.tasks = {}            # id -> task
        self.order = []            # FIFO of queued ids
        self.counter = itertools.count(1)
        self.subscribers = []
        self.worker = None
        self.store = None
        if store:
            self.attach_store(store)

    # -- persistence ----------------------------------------------------------------

    def attach_store(self, path):
        """Load earlier task history from path and keep it up to date. Tasks that were still
        active when the process stopped become 'interrupted' (never resumed by themselves)."""
        with self.cond:
            self.store = path
            try:
                with open(path) as f:
                    saved = json.load(f)
            except (OSError, ValueError):
                saved = {}
            top = 0
            for t in saved.get("tasks", []):
                if not isinstance(t, dict) or "id" not in t or t["id"] in self.tasks:
                    continue
                t = {**t, "cancel": False, "pause": False}
                if t.get("status") in ACTIVE:
                    t["status"], t["finished"] = "interrupted", t.get("finished") or time.time()
                    t["error"] = t.get("error") or "Ghost restarted while this task was active; it was not resumed."
                self.tasks[t["id"]] = t
                try:
                    top = max(top, int(str(t["id"]).lstrip("t")))
                except ValueError:
                    pass
            self.counter = itertools.count(max(top + 1, next(self.counter)))
            self._prune()
            self._save()

    def _save(self):
        """Caller holds self.cond."""
        if not self.store:
            return
        rows = [{k: v for k, v in t.items() if k not in ("cancel", "pause")}
                for t in sorted(self.tasks.values(), key=lambda x: x["created"])]
        tmp = self.store + ".tmp"
        try:
            os.makedirs(os.path.dirname(self.store) or ".", exist_ok=True)
            with open(tmp, "w") as f:
                json.dump({"tasks": rows}, f, default=str)
            os.replace(tmp, self.store)
        except OSError:
            pass

    # -- events -------------------------------------------------------------------

    def subscribe(self, fn):
        with self.cond:
            self.subscribers.append(fn)
        return lambda: self._unsubscribe(fn)

    def _unsubscribe(self, fn):
        with self.cond:
            if fn in self.subscribers:
                self.subscribers.remove(fn)

    def _emit(self, event, task):
        payload = dict(event, task=self.public(task))
        for fn in list(self.subscribers):
            try:
                fn(payload)
            except Exception:
                pass

    # -- public API ---------------------------------------------------------------

    def submit(self, title, steps, source="voice", owner=None):
        steps = self._clean_steps(steps)
        with self.cond:
            tid = "t%d" % next(self.counter)
            task = {"id": tid, "title": str(title or steps[0]["tool"])[:120], "source": source, "owner": owner,
                    "status": "queued", "steps": steps, "step": 0, "results": [], "error": None, "reason": None,
                    "created": time.time(), "started": None, "finished": None, "cancel": False, "pause": False}
            self.tasks[tid] = task
            self.order.append(tid)
            self._prune()
            self._ensure_worker()
            self.cond.notify_all()
            position = len(self.order) - 1 + (1 if self._running() else 0)
            self._save()
        self._emit({"type": "queued", "position": position}, task)
        return self.public(task)

    def cancel(self, ref="all", reason="cancelled"):
        """Cancel one task (or all). A running task's step in progress is aborted at once."""
        hit = self._cancel_where(lambda t: ref in ("all", t["id"]), reason)
        if not hit and ref != "all" and ref not in self.tasks:
            raise TaskError("no task %r" % ref)
        return hit

    def cancel_owner(self, owner, reason="session ended"):
        return self._cancel_where(lambda t: owner is not None and t.get("owner") == owner, reason)

    def _cancel_where(self, match, reason):
        hit, abort = [], False
        with self.cond:
            for t in self.tasks.values():
                if t["status"] in ACTIVE and match(t):
                    t["cancel"], t["reason"] = True, t["reason"] or reason
                    if t["status"] == "running" or (t["status"] == "paused" and t["started"]):
                        hit.append((t, "cancelling"))
                        abort = abort or t["status"] == "running"
                    else:
                        t["status"], t["finished"] = "cancelled", time.time()
                        if t["id"] in self.order:
                            self.order.remove(t["id"])
                        hit.append((t, "cancelled"))
            self.cond.notify_all()
            self._save()
        if abort and self.on_abort:
            try:
                self.on_abort(reason)
            except Exception:
                pass
        for t, what in hit:
            self._emit({"type": what, "reason": reason}, t)
        return [{"id": t["id"], "status": what} for t, what in hit]

    def pause(self, ref="all", reason="paused"):
        """Hold tasks before their next step (the step in progress finishes)."""
        return self._set_pause(lambda t: ref in ("all", t["id"]), True, reason, ref)

    def resume(self, ref="all"):
        return self._set_pause(lambda t: ref in ("all", t["id"]), False, None, ref)

    def pause_owner(self, owner, reason="paused"):
        return self._set_pause(lambda t: owner is not None and t.get("owner") == owner, True, reason)

    def resume_owner(self, owner):
        return self._set_pause(lambda t: owner is not None and t.get("owner") == owner, False, None)

    def _set_pause(self, match, on, reason, ref=None):
        hit = []
        with self.cond:
            for t in self.tasks.values():
                if t["status"] in ACTIVE and match(t) and t["pause"] != on:
                    t["pause"] = on
                    t["pause_reason"] = reason
                    if t["status"] == "queued" and on:
                        t["status"] = "paused"
                    elif t["status"] == "paused" and not on and not t["started"]:
                        t["status"] = "queued"
                    hit.append(t)
            self.cond.notify_all()
            self._save()
        if not hit and ref not in (None, "all") and ref not in self.tasks:
            raise TaskError("no task %r" % ref)
        for t in hit:
            self._emit({"type": "paused" if on else "resumed", "reason": reason}, t)
        return [{"id": t["id"], "status": t["status"], "paused": t["pause"]} for t in hit]

    def modify(self, ref, steps=None, append=None, args=None):
        """Change work that has not started yet: replace remaining steps, append steps,
        or merge args into the next pending step."""
        with self.cond:
            t = self.tasks.get(ref)
            if not t:
                raise TaskError("no task %r" % ref)
            if t["status"] not in ACTIVE:
                raise TaskError("task %s already %s" % (ref, t["status"]))
            first_pending = self._first_pending(t)
            if steps is not None:
                t["steps"] = t["steps"][:first_pending] + self._clean_steps(steps)
            if append:
                t["steps"] = t["steps"] + self._clean_steps(append)
            if args:
                if first_pending >= len(t["steps"]):
                    raise TaskError("task %s has no pending step to change" % ref)
                t["steps"][first_pending] = dict(t["steps"][first_pending],
                                                 args=dict(t["steps"][first_pending]["args"], **args))
            snapshot = self.public(t)
            self._save()
        self._emit({"type": "modified"}, t)
        return snapshot

    def status(self, ref=None):
        with self.cond:
            if ref:
                if ref not in self.tasks:
                    raise TaskError("no task %r" % ref)
                return [self.public(self.tasks[ref])]
            return [self.public(t) for t in sorted(self.tasks.values(), key=lambda x: x["created"])][-12:]

    def busy(self):
        with self.cond:
            return any(t["status"] in ACTIVE for t in self.tasks.values())
    def taking_control(self):
        with self.cond:
            return any(t["status"] in ("queued", "running") and not t["pause"] for t in self.tasks.values())

    def wait_idle(self, timeout):
        deadline = time.time() + timeout
        with self.cond:
            while any(t["status"] in ("queued", "running") and not t["pause"] for t in self.tasks.values()):
                left = deadline - time.time()
                if left <= 0:
                    return False
                self.cond.wait(left)
        return True

    def recent_summary(self, limit=5):
        with self.cond:
            done = [t for t in self.tasks.values() if t["status"] not in ACTIVE][-limit:]
            active = [t for t in self.tasks.values() if t["status"] in ACTIVE]
        lines = ["- %s %s: %s (%d/%d steps)%s" % (t["id"], t["status"], t["title"], t["step"], len(t["steps"]),
                                                  (" error: " + t["error"]) if t["error"] else "") for t in done + active]
        return "\n".join(lines)

    @staticmethod
    def _first_pending(t):
        return t["step"] + (1 if t["status"] == "running" else 0)

    @staticmethod
    def public(t):
        cur = t["steps"][t["step"]] if t["step"] < len(t["steps"]) else None
        active = t["status"] in ACTIVE
        return {"id": t["id"], "title": t["title"], "status": t["status"], "source": t["source"],
                "owner": t.get("owner"), "paused": bool(t.get("pause")) and active,
                "step": t["step"], "total": len(t["steps"]),
                "current": cur and {"tool": cur["tool"], "args": cur["args"]} if t["status"] == "running" else None,
                "pending": [s["tool"] for s in t["steps"][LiveTaskManager._first_pending(t):]] if active else [],
                "last_result": t["results"][-1] if t["results"] else None, "error": t["error"],
                "reason": t.get("reason"),
                "elapsed_s": round((t["finished"] or time.time()) - (t["started"] or t["created"]), 1)}

    # -- worker -------------------------------------------------------------------

    @staticmethod
    def _clean_steps(steps):
        if not isinstance(steps, list) or not steps:
            raise TaskError("a task needs at least one step")
        out = []
        for s in steps:
            if not isinstance(s, dict) or not isinstance(s.get("tool"), str):
                raise TaskError("each step needs a tool name")
            args = s.get("args") or {}
            if not isinstance(args, dict):
                raise TaskError("step args must be an object")
            out.append({"tool": s["tool"], "args": dict(args)})
        return out

    def _running(self):
        return any(t["status"] == "running" for t in self.tasks.values())

    def _prune(self):
        done = [tid for tid, t in self.tasks.items() if t["status"] not in ACTIVE]
        for tid in done[:-self.keep]:
            self.tasks.pop(tid, None)

    def _ensure_worker(self):
        if self.worker and self.worker.is_alive():
            return
        self.worker = threading.Thread(target=self._loop, name="live-tasks", daemon=True)
        self.worker.start()

    def _next(self):
        """Caller holds self.cond: the first queued task that is not paused."""
        for tid in list(self.order):
            t = self.tasks.get(tid)
            if not t or t["status"] not in ("queued", "paused"):
                self.order.remove(tid)
                continue
            if not t["pause"]:
                self.order.remove(tid)
                return t
        return None

    def _loop(self):
        while True:
            with self.cond:
                t = self._next()
                while t is None:
                    self.cond.wait()
                    t = self._next()
                t["status"], t["started"] = "running", time.time()
                self._save()
            self._emit({"type": "started"}, t)
            self._run(t)
            with self.cond:
                self._save()
                self.cond.notify_all()
            self._emit({"type": t["status"], "reason": t.get("reason")}, t)

    def _run(self, t):
        while True:
            with self.cond:
                while t["pause"] and not t["cancel"]:
                    if t["status"] != "paused":
                        t["status"] = "paused"
                        self._save()
                    self.cond.wait(0.5)
                if t["status"] == "paused":
                    t["status"] = "running"
                if t["cancel"]:
                    t["status"], t["finished"] = "cancelled", time.time()
                    return
                if t["step"] >= len(t["steps"]):
                    t["status"], t["finished"] = "completed", time.time()
                    return
                step = dict(t["steps"][t["step"]])
            self._emit({"type": "step_started", "index": t["step"], "tool": step["tool"], "args": step["args"]}, t)
            started = time.time()
            halted = None
            try:
                result = self.execute(step["tool"], step["args"], "voice-task:" + t["id"])
                summary = _summarize(result)
                ok, err = True, None
            except Exception as e:  # surfaced to the model; the task stops here
                summary, ok, err = None, False, str(e)[:300]
                if getattr(e, "halt", False):
                    halted = e
            with self.cond:
                t["results"].append({"tool": step["tool"], "ok": ok, "summary": summary, "error": err,
                                     "seconds": round(time.time() - started, 2)})
                if halted is not None or (not ok and t["cancel"]):
                    # Stopped by the user / safety controller, or by our own cancel: not a failure,
                    # and never retried.
                    t["status"], t["finished"] = "cancelled", time.time()
                    t["error"] = err
                    t["reason"] = t["reason"] or getattr(halted, "reason", None) or "cancelled"
                    self._save()
                elif not ok:
                    t["status"], t["error"], t["finished"] = "failed", "%s: %s" % (step["tool"], err), time.time()
                else:
                    t["step"] += 1
            if halted is not None and getattr(halted, "latched", False):
                # The user took control: nothing queued may run after this.
                self._cancel_where(lambda x: x is not t, "stopped: " + str(getattr(halted, "reason", "stopped")))
            if not ok:
                if t["status"] == "failed":
                    self._emit({"type": "step_failed", "index": t["step"], "tool": step["tool"], "error": err}, t)
                return
            self._emit({"type": "step_done", "index": t["step"] - 1, "tool": step["tool"], "summary": summary}, t)


def _summarize(result):
    if isinstance(result, list):
        text = " ".join(c.get("text", "") for c in result if isinstance(c, dict) and c.get("type") == "text")
        return (text or "[image]")[:240]
    if isinstance(result, dict):
        keep = {k: v for k, v in result.items() if k not in ("image_b64",) and not isinstance(v, (list, dict))}
        return str(keep)[:240]
    return str(result)[:240]
