"""Autonomous task engine: OBSERVE → PLAN → ACT → VERIFY → RECOVER, persisted in SQLite."""

import base64
import hashlib
import json
import math
import threading
import time
from pathlib import Path

import httpx

from . import config, context, ghost, procs, registry, system
from .db import scrub

PROMPT = (Path(__file__).with_name("prompt.md")).read_text()
ACT_KINDS = ("act", "browser")
TERMINAL = {"completed", "failed", "cancelled"}


def image_part(b64, mime="image/jpeg"):
    return {"type": "image_url", "image_url": {"url": "data:%s;base64,%s" % (mime, b64)}}


class TaskContext:
    def __init__(self, runner, tid, objective, model):
        self.runner, self.tid, self.objective, self.model = runner, tid, objective, model
        self.messages, self.steps = [], []
        self.last_call = None
        self.cancelled = False
        self.paused = threading.Event()
        self.paused.set()  # set = running
        self.pause_reason = None
        self.done = None  # {"status", "summary", "evidence"}
        self.last_pointer = None
        self.last_screen = None
        self.failures = 0

    # -- task-management tools (called by registry) ----------------------------

    def task_tool(self, name, a):
        db = self.runner.db
        if name == "create_task":
            self.steps = [{"step": i, "text": s, "status": "pending", "note": ""} for i, s in enumerate(a["steps"])]
            db.update_task(self.tid, steps=self.steps)
            return {"ok": True, "steps": len(self.steps)}
        if name == "update_task":
            if not 0 <= a["step"] < len(self.steps):
                raise registry.ToolFailed("no step %d (plan has %d)" % (a["step"], len(self.steps)))
            self.steps[a["step"]].update(status=a["status"], note=a.get("note", ""))
            db.update_task(self.tid, steps=self.steps)
            return {"ok": True, "steps": self.steps}
        if name == "verify_action":
            obs = self.observe(force=True, width=1600)
            text = ghost.run_tool("get_ocr", {"max_items": 300})[0]["text"].lower()
            out = {"ok": True}
            if a.get("expect_text"):
                out["expected_visible"] = a["expect_text"].lower() in text
            if a.get("absent_text"):
                out["absent_confirmed"] = a["absent_text"].lower() not in text
            out["verified"] = all(v for k, v in out.items() if k in ("expected_visible", "absent_confirmed"))
            if obs:
                out["image_b64"] = obs
            return out
        if name == "retry_action":
            if not self.last_call:
                raise registry.ToolFailed("nothing to retry")
            tool, args = self.last_call
            args = dict(args, **(a.get("arguments") or {}))
            return dict(registry.execute(tool, args, self), retried=tool)
        if name == "save_checkpoint":
            db.save_checkpoint(self.tid, a["name"], self.messages, self.steps)
            return {"ok": True, "saved": a["name"]}
        if name == "restore_checkpoint":
            cp = db.checkpoint(self.tid, a["name"])
            if not cp:
                raise registry.ToolFailed("no checkpoint %r" % a["name"])
            self.messages[:] = cp["messages"]
            self.steps = cp["steps"]
            return {"ok": True, "restored": a["name"]}
        if name == "pause_execution":
            self.pause(a["reason"])
            return {"ok": True, "paused": a["reason"]}
        if name == "resume_execution":
            self.resume()
            return {"ok": True}
        if name == "cancel_execution":
            self.done = {"status": "cancelled", "summary": a["reason"], "evidence": ""}
            return {"ok": True}
        if name == "complete_task":
            self.done = {"status": "completed", "summary": a["summary"], "evidence": a["evidence"]}
            return {"ok": True}
        raise registry.ToolFailed("unknown task tool " + name)

    # -- control ----------------------------------------------------------------

    def pause(self, reason):
        self.pause_reason = reason
        self.paused.clear()
        self.runner.db.update_task(self.tid, status="paused", error=reason)
        self.runner.db.add_event(self.tid, "paused", {"reason": reason})

    def resume(self):
        self.pause_reason = None
        self.last_pointer = None
        self.runner.db.update_task(self.tid, status="running", error=None)
        self.paused.set()

    # -- perception ---------------------------------------------------------------

    def observe(self, force=False, width=None):
        """Screenshot (base64) if the screen changed since last observation, else None."""
        try:
            data, _, _ = ghost.mcp().capture_jpeg(max_width=width or config.SCREEN_WIDTH, quality=60)
        except Exception:
            return None
        digest = hashlib.sha1(data).hexdigest()
        if not force and digest == self.last_screen:
            return None
        self.last_screen = digest
        return base64.b64encode(data).decode()

    def pointer(self):
        try:
            p = ghost.status()
            return float(p.get("x", 0)), float(p.get("y", 0))
        except Exception:
            return None

    def user_took_over(self):
        now = self.pointer()
        if not now or not self.last_pointer:
            return False
        return math.dist(now, self.last_pointer) > config.TAKEOVER_PX


class TaskRunner:
    def __init__(self, db, router):
        self.db, self.router = db, router
        self.live = {}
        self.lock = threading.Lock()
        self.http = httpx.Client(timeout=10)

    # -- public API -------------------------------------------------------------

    def start(self, objective, model=None, max_steps=None):
        model = model or config.SERVICE_MODEL
        tid = self.db.create_task(objective, model)
        self._spawn(tid, objective, model, max_steps or config.AGENT_MAX_STEPS)
        return tid

    def cancel(self, tid, reason="cancelled by user"):
        ctx = self.live.get(tid)
        if ctx:
            ctx.cancelled = True
            ctx.paused.set()
        procs.kill(owner=tid, reason=reason)
        t = self.db.task(tid)
        if t and t["status"] not in TERMINAL:
            self.db.update_task(tid, status="cancelled", error=reason)
        return bool(t)

    def stop_all(self, reason="emergency stop"):
        """Full stop: cancel every running MAX task and kill every shell command MAX started."""
        with self.lock:
            tids = list(self.live)
        for tid in tids:
            self.cancel(tid, reason)
        killed = procs.kill(reason=reason)
        return {"tasks": tids, "terminal_commands": killed}

    def watch_ghost_stop(self, interval=0.3):
        """Follow Ghost's emergency stop (Stop button, Escape, user takeover) even while the model is
        thinking or a shell command runs, independent of the Ghost web server."""
        def loop():
            seen = None
            while True:
                try:
                    st = ghost.mcp().safety_state(timeout=1.0)
                except Exception:
                    st = None
                if st:
                    seq = st.get("stop_seq")
                    if st.get("stopped") and seq != seen and (self.live or procs.running()):
                        self.stop_all("emergency stop (%s)" % (st.get("reason") or "stopped"))
                    seen = seq if st.get("stopped") else None
                time.sleep(interval)
        threading.Thread(target=loop, name="maxos-stop-watch", daemon=True).start()

    def pause(self, tid, reason="paused by user"):
        ctx = self.live.get(tid)
        if ctx:
            ctx.pause(reason)
        return bool(ctx)

    def resume(self, tid):
        ctx = self.live.get(tid)
        if ctx:
            ctx.resume()
            return True
        t = self.db.task(tid, with_messages=True)
        if t and t["status"] in ("paused", "interrupted", "needs_input"):
            self._spawn(tid, t["objective"], t["model"], config.AGENT_MAX_STEPS, restore=t)
            return True
        return False

    def resume_interrupted(self):
        try:
            halted = ghost.stopped()
        except Exception:
            halted = None
        for t in self.db.tasks("running") + self.db.tasks("queued"):
            self.db.update_task(t["id"], status="interrupted", error="MAX restarted")
            if config.RESUME_TASKS and not halted:  # never restart computer control while Ghost is stopped
                self.resume(t["id"])

    # -- engine -----------------------------------------------------------------

    def _spawn(self, tid, objective, model, max_steps, restore=None):
        ctx = TaskContext(self, tid, objective, model)
        if restore:
            ctx.messages = restore.get("messages") or []
            ctx.steps = restore.get("steps") or []
        with self.lock:
            self.live[tid] = ctx
        threading.Thread(target=self._run, args=(ctx, max_steps, bool(restore)), name="maxos-" + tid,
                         daemon=True).start()

    def _memory(self, objective):
        notes = []
        for k in self.db.search_knowledge(objective, 6):
            notes.append("- [%s] %s" % (k["kind"], k["text"]))
        for t in self.db.similar_tasks(objective, 3):
            notes.append("- [past task, %s] %s → %s" % (t["status"], t["objective"][:120], (t["result"] or "")[:200]))
        try:
            r = self.http.post(config.GHOST_URL + "/api/memory/recall", json={"query": objective, "limit": 6}).json()
            notes += ["- [user memory] %s" % f["text"] for f in r.get("facts", [])]
        except Exception:
            pass
        return "\n".join(notes)

    def _summarize(self, model, dropped):
        provider, mid = self.router.resolve(model)
        resp = provider.chat(mid, [
            {"role": "system", "content": "Summarise this computer-use progress in under 120 words: steps done, "
                                          "current app/page state, what remains. No speculation."},
            {"role": "user", "content": context.transcript(dropped)}], temperature=0.1, max_tokens=300)
        return (resp["choices"][0]["message"].get("content") or "").strip()

    def _initial(self, ctx):
        mem = self._memory(ctx.objective)
        system_msg = PROMPT + ("\n\n## Relevant memory\n" + mem if mem else "")
        parts = [{"type": "text", "text": "Objective: %s" % ctx.objective}]
        try:
            front = ghost.run_tool("list_windows", {})
            parts.append({"type": "text", "text": "Frontmost app: %s" % front.get("frontmost")})
        except Exception:
            pass
        shot = ctx.observe(force=True)
        if shot:
            parts.append({"type": "text", "text": "Current screen:"})
            parts.append(image_part(shot))
        ctx.messages = [{"role": "system", "content": system_msg}, {"role": "user", "content": parts}]

    def _run(self, ctx, max_steps, restored):
        db = self.db
        db.update_task(ctx.tid, status="running", error=None)
        try:
            if not restored or not ctx.messages:
                self._initial(ctx)
            else:
                ctx.messages.append({"role": "user", "content": "[MAX resumed after an interruption. "
                                     "Re-check the screen state before continuing.]"})
                shot = ctx.observe(force=True)
                if shot:
                    ctx.messages.append({"role": "user", "content": [image_part(shot)]})
            nudges = 0
            for step in range(max_steps):
                ctx.paused.wait()
                if ctx.cancelled or ctx.done:
                    break
                budget = system.budget()
                context_limit = min(budget["context"], config.CONTEXT)
                tools = registry.openai_tools()
                out_tokens = config.PLAN_TOKENS if step == 0 else config.ACTION_TOKENS
                ctx.messages = context.fit(ctx.messages, int(context_limit * 0.9),
                                           budget["max_images"], summarize=lambda d: self._summarize(ctx.model, d),
                                           tools=tools, reserve=out_tokens)
                provider, mid = self.router.resolve(ctx.model)
                started = time.time()
                resp = provider.chat(mid, ctx.messages, tools=tools,
                                     temperature=config.TEMPERATURE, max_tokens=out_tokens,
                                     extra={"num_ctx": context_limit})
                msg = resp["choices"][0]["message"]
                calls = msg.get("tool_calls") or []
                assistant = {"role": "assistant", "content": msg.get("content") or ""}
                if calls:
                    assistant["tool_calls"] = calls
                ctx.messages.append(assistant)
                db.add_event(ctx.tid, "model", {"step": step, "latency_s": round(time.time() - started, 2),
                                                "content": (msg.get("content") or "")[:500],
                                                "calls": [c["function"]["name"] for c in calls]})
                if not calls:
                    nudges += 1
                    if nudges >= 3:
                        ctx.done = {"status": "needs_input", "summary": msg.get("content") or "", "evidence": ""}
                        break
                    ctx.messages.append({"role": "user", "content": "Continue using tools. When the objective is "
                                         "verified call complete_task; if you need the user call pause_execution."})
                    continue
                nudges = 0
                self._run_calls(ctx, calls)
                db.update_task(ctx.tid, messages=ctx.messages, steps=ctx.steps, step_count=step + 1)
            else:
                ctx.done = ctx.done or {"status": "failed", "summary": "step limit reached (%d)" % max_steps,
                                        "evidence": ""}
            self._finish(ctx)
        except Exception as e:
            db.add_event(ctx.tid, "error", {"error": str(e)[:1000]})
            db.update_task(ctx.tid, status="failed", error=str(e)[:500], messages=ctx.messages, steps=ctx.steps)
        finally:
            with self.lock:
                self.live.pop(ctx.tid, None)

    def _run_calls(self, ctx, calls):
        db = self.db
        images, acted = [], False
        for call in calls:
            name = call["function"]["name"]
            raw = call["function"].get("arguments") or "{}"
            kind = registry.BY_NAME.get(name, {}).get("kind")
            if kind in ACT_KINDS and ctx.user_took_over():
                ctx.pause("user took over the pointer")
                ctx.paused.wait()
                if ctx.cancelled:
                    return
            record = {"tool": name}
            try:
                args = registry.validate(name, raw)
                record["args"] = {k: ("[typed %d chars]" % len(v) if name == "keyboard_type" and k == "text" else v)
                                  for k, v in args.items()}
                result = registry.execute(name, args, ctx)
                img = result.pop("image_b64", None)
                if img:
                    images.append(img)
                payload = {"ok": True, **result}
                if name not in ("retry_action",) and kind != "task":
                    ctx.last_call = (name, args)
                acted = acted or kind in ACT_KINDS
            except ghost.Halted as e:
                # The user took control (Escape / Stop / mouse / keyboard / focus change): end the task.
                # It is never resumed automatically.
                payload = {"ok": False, "stopped": True, "error": str(e)}
                ctx.cancelled = True
                ctx.done = {"status": "cancelled", "summary": "Stopped by the user's emergency stop: " + str(e)[:300],
                            "evidence": ""}
            except ghost.Blocked as e:
                payload = {"ok": False, "blocked": True, "error": str(e)}
                if "paused" in str(e).lower():
                    ctx.pause("Ghost is paused: " + str(e))
            except registry.ToolFailed as e:
                ctx.failures += 1
                payload = {"ok": False, "error": str(e)}
                app = ""
                try:
                    app = ghost.status().get("frontmost", "")
                except Exception:
                    pass
                db.add_knowledge("failure", "%s@%s" % (name, app), "%s failed in %s: %s" % (name, app or "?", str(e)[:300]))
            record["result"] = scrub({k: v for k, v in payload.items() if k != "image_b64"})
            db.add_event(ctx.tid, "tool", record)
            ctx.messages.append({"role": "tool", "tool_call_id": call.get("id", name), "name": name,
                                 "content": json.dumps(payload, ensure_ascii=False)[:6000]})
            if kind in ACT_KINDS:
                ctx.last_pointer = ctx.pointer()
            if ctx.done or ctx.cancelled:
                break
        if acted and not images:
            time.sleep(0.6)
            shot = ctx.observe(width=1600 if ctx.failures else None)
            if shot:
                images.append(shot)
            else:
                ctx.messages.append({"role": "user", "content": "[Observation: the screen did not change.]"})
        if images:
            ctx.messages.append({"role": "user", "content": [{"type": "text", "text": "Observation after your actions:"}]
                                 + [image_part(i) for i in images[-2:]]})

    def _finish(self, ctx):
        db = self.db
        done = ctx.done or {"status": "cancelled" if ctx.cancelled else "failed", "summary": "", "evidence": ""}
        result = (done.get("summary") or "") + ("\nEvidence: " + done["evidence"] if done.get("evidence") else "")
        db.update_task(ctx.tid, status=done["status"], result=result.strip(), messages=ctx.messages, steps=ctx.steps)
        db.add_event(ctx.tid, "finished", done)
        if done["status"] == "completed":
            used = []
            for m in ctx.messages:
                for c in m.get("tool_calls") or []:
                    n = c["function"]["name"]
                    if registry.BY_NAME.get(n, {}).get("kind") in ACT_KINDS and (not used or used[-1] != n):
                        used.append(n)
            db.add_knowledge("workflow", ctx.objective[:200],
                             "To '%s': %s. Outcome: %s" % (ctx.objective[:150], " → ".join(used[:30]), done["summary"][:200]))
