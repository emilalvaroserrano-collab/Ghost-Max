"""Saved, replayable desktop routines.

A routine is a list of tool steps (the same tools the agents use) with optional
{param} placeholders, per-step OCR checks and an optional schedule. Steps run
through mcp_ghost.run_tool, so every step passes the approval gate and lands in
the action log like any agent action.
"""

import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta

NOT_STEPS = frozenset({"run_routine", "list_routines", "screenshot", "get_ocr",
                       "computer_status", "list_windows", "list_apps", "inspect_at"})
PARAM_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]{0,40})\}")
NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$")
DEFAULT_TIMEOUT = 8.0
MIN_INTERVAL_MINUTES = 1


class RoutineError(Exception):
    pass


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def substitute(obj, values):
    """Replace {name} in every string of obj with values[name]."""
    if isinstance(obj, str):
        def rep(m):
            key = m.group(1)
            if key not in values:
                raise RoutineError("missing value for {%s}" % key)
            return str(values[key])
        return PARAM_RE.sub(rep, obj)
    if isinstance(obj, list):
        return [substitute(v, values) for v in obj]
    if isinstance(obj, dict):
        return {k: substitute(v, values) for k, v in obj.items()}
    return obj


def placeholders(obj, found=None):
    found = set() if found is None else found
    if isinstance(obj, str):
        found.update(PARAM_RE.findall(obj))
    elif isinstance(obj, list):
        for v in obj:
            placeholders(v, found)
    elif isinstance(obj, dict):
        for v in obj.values():
            placeholders(v, found)
    return found


def _parameterize(obj, literal, name):
    if isinstance(obj, str):
        return obj.replace(literal, "{%s}" % name)
    if isinstance(obj, list):
        return [_parameterize(v, literal, name) for v in obj]
    if isinstance(obj, dict):
        return {k: _parameterize(v, literal, name) for k, v in obj.items()}
    return obj


def steps_from_actions(records, params=None):
    """Turn logged action records into steps.

    params maps a literal value seen in the actions to a parameter name, e.g.
    {"March": "month"} turns every "March" in step args into "{month}".
    """
    steps = []
    for rec in records:
        if rec.get("status") != "ok" or rec.get("tool") in NOT_STEPS:
            continue
        if rec.get("redacted"):
            raise RoutineError("action %s typed into a password field; routines never store secrets" % rec.get("id"))
        steps.append({"tool": rec["tool"], "args": dict(rec.get("args") or {})})
    for literal, name in (params or {}).items():
        if not literal or not NAME_RE.match(name or ""):
            raise RoutineError("bad parameter %r → %r" % (literal, name))
        steps = [dict(s, args=_parameterize(s["args"], literal, name)) for s in steps]
    return steps


def validate(routine, tool_names):
    name = str(routine.get("name") or "").strip()
    if not name:
        raise RoutineError("routine needs a name")
    steps = routine.get("steps")
    if not isinstance(steps, list) or not steps:
        raise RoutineError("routine needs at least one step")
    for i, step in enumerate(steps, 1):
        if not isinstance(step, dict):
            raise RoutineError("step %d is not an object" % i)
        tool = step.get("tool")
        if tool not in tool_names or tool in ("run_routine", "list_routines"):
            raise RoutineError("step %d: unknown or disallowed tool %r" % (i, tool))
        if not isinstance(step.get("args", {}), dict):
            raise RoutineError("step %d: args must be an object" % i)
        if "timeout" in step:
            try:
                t = float(step["timeout"])
            except (TypeError, ValueError):
                raise RoutineError("step %d: timeout must be a number" % i)
            if not 0 <= t <= 120:
                raise RoutineError("step %d: timeout must be 0-120 seconds" % i)
    params = routine.get("params") or []
    if not isinstance(params, list):
        raise RoutineError("params must be a list")
    declared = set()
    for p in params:
        if not isinstance(p, dict) or not NAME_RE.match(str(p.get("name", ""))):
            raise RoutineError("bad param %r" % (p,))
        declared.add(p["name"])
    missing = placeholders(steps) - declared
    if missing:
        raise RoutineError("undeclared params: " + ", ".join(sorted(missing)))
    sched = routine.get("schedule")
    if sched:
        if sched.get("type") == "daily":
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(sched.get("time", ""))):
                raise RoutineError("daily schedule needs time HH:MM")
            days = sched.get("days")
            if days is not None and (not isinstance(days, list) or not all(d in range(7) for d in days)):
                raise RoutineError("days must be a list of 0-6 (Monday=0)")
        elif sched.get("type") == "interval":
            try:
                minutes = float(sched.get("minutes"))
            except (TypeError, ValueError):
                raise RoutineError("interval schedule needs minutes")
            if minutes < MIN_INTERVAL_MINUTES:
                raise RoutineError("interval must be at least %d minutes" % MIN_INTERVAL_MINUTES)
        else:
            raise RoutineError("schedule type must be daily or interval")
        for key in ("until", "start", "for_minutes"):
            if sched.get(key) is not None:
                try:
                    if float(sched[key]) <= 0:
                        raise ValueError
                except (TypeError, ValueError):
                    raise RoutineError("schedule %s must be a positive number" % key)
        if sched.get("max_runs") is not None and (not isinstance(sched["max_runs"], int) or sched["max_runs"] < 1):
            raise RoutineError("max_runs must be a positive whole number")
    return True


def normalize_schedule(sched, now=None):
    """Turn relative limits into absolute ones: for_minutes -> until, start_in_minutes -> start."""
    if not sched:
        return None
    now = now or time.time()
    sched = dict(sched)
    if sched.get("start_in_minutes") is not None:
        sched["start"] = now + float(sched.pop("start_in_minutes")) * 60
    if sched.get("for_minutes") and not sched.get("until"):
        sched["until"] = float(sched.get("start") or now) + float(sched["for_minutes"]) * 60
    return sched


def schedule_over(sched, runs, now):
    if not sched:
        return False
    if sched.get("until") and now >= float(sched["until"]):
        return True
    return bool(sched.get("max_runs")) and runs >= int(sched["max_runs"])


def describe_schedule(sched):
    if not sched:
        return "manual"
    if sched.get("type") == "interval":
        text = "every %g min" % float(sched["minutes"])
    else:
        text = "daily %s" % sched.get("time")
    if sched.get("until"):
        text += " until %s" % datetime.fromtimestamp(float(sched["until"])).strftime("%H:%M")
    if sched.get("max_runs"):
        text += " (max %d runs)" % sched["max_runs"]
    return text


def is_due(schedule, last_fired, now):
    """last_fired / now are epoch seconds. Daily runs fire within an hour of their time."""
    if not schedule or schedule.get("finished") or schedule.get("paused"):
        return False
    if schedule.get("start") and now < float(schedule["start"]):
        return False
    if schedule.get("until") and now >= float(schedule["until"]):
        return False
    if schedule.get("type") == "interval":
        # A second of slack so a 5 s scheduler tick never skips a whole interval.
        return now - (last_fired or 0) >= float(schedule["minutes"]) * 60 - 1
    if schedule.get("type") == "daily":
        local = datetime.fromtimestamp(now)
        days = schedule.get("days")
        if days is not None and local.weekday() not in days:
            return False
        hh, mm = (int(x) for x in schedule["time"].split(":"))
        target = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if not (target <= local < target + timedelta(hours=1)):
            return False
        return (last_fired or 0) < target.timestamp()
    return False


def resolve_params(routine, given):
    values = {}
    for p in routine.get("params") or []:
        name = p["name"]
        if given and given.get(name) not in (None, ""):
            values[name] = str(given[name])
        elif p.get("default") not in (None, ""):
            values[name] = str(p["default"])
        else:
            raise RoutineError("routine %r needs a value for %s" % (routine.get("name"), name))
    return values


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

class RoutineStore:
    def __init__(self, path, tool_names):
        self.path = path
        self.tool_names = frozenset(tool_names)
        self.lock = threading.Lock()

    def _read(self):
        try:
            with open(self.path) as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _write(self, items):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(items, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.path)

    def list(self):
        with self.lock:
            return self._read()

    def get(self, ref):
        ref = str(ref or "").strip().lower()
        for r in self.list():
            if r.get("id") == ref or str(r.get("name", "")).strip().lower() == ref:
                return r
        return None

    def save(self, routine):
        clean = {
            "id": routine.get("id") or uuid.uuid4().hex[:10],
            "name": str(routine.get("name") or "").strip()[:80],
            "description": str(routine.get("description") or "").strip()[:400],
            "params": routine.get("params") or [],
            "steps": routine.get("steps") or [],
            "schedule": routine.get("schedule") or None,
            "trusted": bool(routine.get("trusted", False)),
        }
        validate(clean, self.tool_names)
        clean["schedule"] = normalize_schedule(clean["schedule"])
        with self.lock:
            items = self._read()
            for r in items:
                if r.get("id") != clean["id"] and r.get("name", "").lower() == clean["name"].lower():
                    raise RoutineError("a routine named %r already exists" % clean["name"])
            existing = next((r for r in items if r.get("id") == clean["id"]), None)
            if existing:
                for keep in ("created", "last_run", "last_status", "last_fired", "scheduled_runs", "last_result", "scheduled_ui"):
                    if keep in existing:
                        clean[keep] = existing[keep]
                if clean["schedule"] != existing.get("schedule"):
                    clean["scheduled_runs"] = 0
                    clean.pop("last_fired", None)
                items = [clean if r.get("id") == clean["id"] else r for r in items]
            else:
                clean["created"] = time.time()
                items.append(clean)
            self._write(items)
        return clean

    def patch(self, routine_id, **fields):
        with self.lock:
            items = self._read()
            for r in items:
                if r.get("id") == routine_id:
                    r.update(fields)
            self._write(items)

    def delete(self, routine_id):
        with self.lock:
            items = self._read()
            kept = [r for r in items if r.get("id") != routine_id]
            if len(kept) == len(items):
                return False
            self._write(kept)
            return True


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

class RoutineRunner:
    """Runs one routine at a time on a background thread."""

    def __init__(self, store, run_tool, ocr, sleep=time.sleep, settle=0.4):
        self.store = store
        self.run_tool = run_tool
        self.ocr = ocr
        self.sleep = sleep
        self.settle = settle
        self.lock = threading.Lock()
        self.runs = {}
        self.active = None

    def _wait_for_text(self, text, timeout, run):
        needle = text.lower()
        deadline = time.time() + timeout
        while True:
            if run.get("cancel"):
                raise RoutineError("cancelled")
            try:
                if needle in self.ocr().lower():
                    return True
            except Exception:
                pass
            if time.time() >= deadline:
                return False
            self.sleep(0.6)

    def start(self, ref, params=None, source="user"):
        routine = self.store.get(ref)
        if not routine:
            raise RoutineError("no routine named %r" % ref)
        values = resolve_params(routine, params or {})
        steps = substitute(routine["steps"], values)
        with self.lock:
            if self.active and self.runs[self.active]["status"] == "running":
                raise RoutineError("routine %r is already running" % self.runs[self.active]["name"])
            run = {
                "id": uuid.uuid4().hex[:10], "routine_id": routine["id"], "name": routine["name"],
                "params": values, "source": source, "status": "running", "step": 0,
                "total": len(steps), "log": [], "started": time.time(), "done": threading.Event(),
            }
            self.runs[run["id"]] = run
            self.active = run["id"]
            for old in list(self.runs)[:-30]:
                self.runs.pop(old, None)
        threading.Thread(target=self._run, args=(run, steps), name="routine-" + run["id"], daemon=True).start()
        return self.public(run)

    def _run(self, run, steps):
        label = "routine:" + run["name"]
        try:
            for i, step in enumerate(steps, 1):
                if run.get("cancel"):
                    raise RoutineError("cancelled")
                run["step"] = i
                tool, args = step["tool"], step.get("args") or {}
                timeout = float(step.get("timeout", DEFAULT_TIMEOUT))
                if tool == "click_text" and args.get("text") and timeout > 0:
                    if not self._wait_for_text(str(args["text"]), timeout, run):
                        raise RoutineError('step %d: "%s" never appeared on screen' % (i, args["text"]))
                result = self.run_tool(tool, args, label)
                entry = {"step": i, "tool": tool, "ok": True}
                if tool == "delegate_coding" and isinstance(result, dict) and result.get("task_id"):
                    task_id=result["task_id"]
                    entry["task_id"]=task_id
                    deadline=time.monotonic()+300
                    while True:
                        if run.get("cancel"):
                            self.run_tool("coding_cancel",{"task_id":task_id},label)
                            raise RoutineError("cancelled")
                        st=self.run_tool("coding_status",{"task_id":task_id},label).get("task",{})
                        if st.get("status")=="completed":
                            entry["result"]=str(st.get("result") or "Completed")[:4000];break
                        if st.get("status") in ("failed","cancelled"):
                            raise RoutineError(str(st.get("error") or st.get("status")))
                        if time.monotonic()>=deadline:
                            self.run_tool("coding_cancel",{"task_id":task_id},label)
                            raise RoutineError("Scheduled coding task timed out")
                        self.sleep(1)
                elif tool in ("computer_status","list_apps","list_windows"):
                    entry["result"]=json.dumps(result,ensure_ascii=False,default=str)[:4000]
                if step.get("expect"):
                    if not self._wait_for_text(str(step["expect"]), max(timeout, 1.0), run):
                        raise RoutineError('step %d: expected "%s" after %s' % (i, step["expect"], tool))
                    entry["verified"] = step["expect"]
                run["log"].append(entry)
                self.sleep(self.settle)
            run["status"] = "ok"
        except Exception as e:
            run["status"] = "cancelled" if str(e) == "cancelled" else "error"
            run["error"] = str(e)[:400]
            run["log"].append({"step": run["step"], "ok": False, "error": run["error"]})
        finally:
            run["finished"] = time.time()
            try:
                self.store.patch(run["routine_id"], last_run=run["finished"], last_status=run["status"], last_result=("\n".join(x.get("result","") for x in run["log"] if x.get("result")) or run.get("error")))
            except Exception:
                pass
            run["done"].set()

    def cancel(self, run_id):
        run = self.runs.get(run_id)
        if not run or run["status"] != "running":
            return False
        run["cancel"] = True
        return True

    def cancel_all(self):
        with self.lock:
            ids = [rid for rid, r in self.runs.items() if r["status"] == "running"]
        return [rid for rid in ids if self.cancel(rid)]

    def wait(self, run_id, timeout):
        run = self.runs.get(run_id)
        if not run:
            raise RoutineError("unknown run")
        run["done"].wait(timeout)
        return self.public(run)

    def public(self, run):
        return {k: v for k, v in run.items() if k not in ("done", "cancel")}

    def recent(self):
        with self.lock:
            return [self.public(r) for r in reversed(list(self.runs.values()))]


class Scheduler:
    def __init__(self, store, runner, log=lambda msg: None, every=5.0):
        self.store = store
        self.runner = runner
        self.log = log
        self.every = every
        self.thread = None
        self.control_lock = threading.RLock()
        self.can_start = lambda: True

    def tick(self, now=None):
        with self.control_lock:
            return self._tick(now)

    def _tick(self, now=None):
        now = now or time.time()
        fired = []
        for r in self.store.list():
            sched = r.get("schedule")
            if not sched or sched.get("finished") or sched.get("paused"):
                continue
            runs = int(r.get("scheduled_runs") or 0)
            if schedule_over(sched, runs, now):
                self.store.patch(r["id"], schedule=dict(sched, finished=True))
                self.log("schedule for %s finished after %d runs" % (r.get("name"), runs))
                continue
            if not is_due(sched, r.get("last_fired"), now):
                continue
            if not self.can_start():
                continue
            self.store.patch(r["id"], last_fired=now)
            try:
                self.runner.start(r["id"], {}, source="schedule")
                self.store.patch(r["id"], scheduled_runs=runs + 1)
                fired.append(r["name"])
            except Exception as e:
                self.log("scheduled routine %s not started: %s" % (r.get("name"), e))
        return fired

    def stop_schedule(self, ref):
        r = self.store.get(ref)
        if not r or not r.get("schedule"):
            return False
        self.store.patch(r["id"], schedule=dict(r["schedule"], finished=True))
        return True

    def start(self):
        def loop():
            while True:
                try:
                    self.tick()
                except Exception as e:
                    self.log("scheduler error: %s" % e)
                time.sleep(self.every)
        self.thread = threading.Thread(target=loop, name="routine-scheduler", daemon=True)
        self.thread.start()
