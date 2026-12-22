#!/usr/bin/env python3
"""End-to-end concurrency check on the real Mac: real Ghost server, real ghostd, real pointer.

  cd ~/.ghostpointer/agent && python3 e2e_live_concurrency.py            # tasks + 2nd process
  cd ~/.ghostpointer/agent && .live-env/bin/python e2e_live_concurrency.py --gemini   # + real voice session

The pointer moves in small squares (harmless). Keep Activity's approval mode at "Ask if risky"
or "Never ask" so the moves are not held for approval.
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:%s" % os.environ.get("GHOST_AGENT_PORT", "8765")
HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print("%s %-56s %s" % ("PASS" if ok else "FAIL", name, detail), flush=True)


def api(path, body=None, timeout=30):
    req = urllib.request.Request(BASE + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="GET" if body is None else "POST")
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read()), (time.monotonic() - t0) * 1000


def square(x, y, size=60):
    return [{"tool": "move_pointer", "args": {"x": x + dx, "y": y + dy, "human": True, "speed": 1.5}}
            for dx, dy in ((0, 0), (size, 0), (size, size), (0, size))]


SECOND_PROCESS = r'''
import sys, time
sys.path.insert(0, sys.argv[1])
import mcp_ghost
for i in range(4):
    mcp_ghost.run_tool("move_pointer", {"x": 900 + 40 * (i % 2), "y": 500 + 40 * (i // 2), "human": True, "speed": 1.5},
                       source="e2e-second-process")
'''


def run_tasks():
    health, _ = api("/api/health")
    check("Ghost server reachable", health.get("ok"), "pid %s" % health.get("pid"))
    st, _ = api("/api/status")
    ghost_ok = (st.get("ghost") or {}).get("online")
    check("ghostd running", bool(ghost_ok), json.dumps(st.get("ghost"))[:100])
    mode = api("/api/actions/pending")[0].get("mode")
    if mode in ("all", "paused"):
        print("Approval mode is %r: set Activity to 'Ask if risky' and rerun." % mode)
        sys.exit(2)
    t_begin = time.time()

    a, ms_a = api("/api/live/tasks", {"title": "e2e square A", "steps": square(300, 300) * 2})
    b, _ = api("/api/live/tasks", {"title": "e2e square B", "steps": square(500, 300)})
    c, _ = api("/api/live/tasks", {"title": "e2e square C (to cancel)", "steps": square(700, 300) * 3})
    check("tasks queued instantly", ms_a < 300, "%.0f ms" % ms_a)

    proc = subprocess.Popen([sys.executable, "-c", SECOND_PROCESS, HERE])

    # While everything runs: status stays fast and shows live progress.
    lat, seen_steps = [], set()
    modified = cancelled = False
    deadline = time.time() + 180
    while time.time() < deadline:
        data, ms = api("/api/live/tasks")
        lat.append(ms)
        by = {t["id"]: t for t in data["tasks"]}
        ta, tb, tc = by.get(a["task"]["id"]), by.get(b["task"]["id"]), by.get(c["task"]["id"])
        if ta and ta["status"] == "running":
            seen_steps.add(ta["step"])
        if not modified and tb and tb["status"] == "queued":
            api("/api/live/tasks/modify", {"task_id": tb["id"], "args": {"x": 520, "y": 320}})
            modified = True
        if not cancelled and tc and tc["status"] == "running" and tc["step"] >= 1:
            api("/api/live/tasks/cancel", {"task_id": tc["id"]})
            cancelled = True
        if all(t and t["status"] not in ("queued", "running") for t in (ta, tb, tc)) and proc.poll() is not None:
            break
        time.sleep(0.1)
    proc.wait(60)

    lat.sort()
    check("status API stays responsive during execution", lat[int(len(lat) * 0.95) - 1] < 300,
          "p95 %.0f ms over %d polls" % (lat[int(len(lat) * 0.95) - 1], len(lat)))
    check("live progress visible while running", len(seen_steps) >= 3, "saw steps %s" % sorted(seen_steps))
    final = {t["id"]: t for t in api("/api/live/tasks")[0]["tasks"]}
    check("task A completed", final[a["task"]["id"]]["status"] == "completed",
          "%s/%s" % (final[a["task"]["id"]]["step"], final[a["task"]["id"]]["total"]))
    check("task B modified before running and completed", modified and final[b["task"]["id"]]["status"] == "completed")
    tc = final[c["task"]["id"]]
    check("task C cancelled part-way", cancelled and tc["status"] == "cancelled" and tc["step"] < tc["total"],
          "%s/%s" % (tc["step"], tc["total"]))
    check("second process (OpenCode path) finished", proc.returncode == 0, "exit %s" % proc.returncode)

    acts = [x for x in api("/api/actions?limit=200")[0]["actions"]
            if x.get("tool") == "move_pointer" and x.get("started", 0) >= t_begin - 1 and "exec_start" in x]
    acts.sort(key=lambda x: x["exec_start"])
    bad = [(p, q) for p, q in zip(acts, acts[1:]) if q["exec_start"] < p["exec_end"] - 0.001]
    sources = sorted({x["source"].split(":")[0] for x in acts})
    waits = [x.get("lock_wait_ms", 0) for x in acts]
    check("real pointer actions never overlapped", not bad and len(acts) >= 12 and "e2e-second-process" in sources,
          "%d actions from %s, max lock wait %d ms, overlaps %d" % (len(acts), sources, max(waits or [0]), len(bad)))


def run_gemini():
    import asyncio
    import websockets

    async def go():
        info, _ = api("/api/live")
        if not info.get("configured"):
            check("Gemini key configured", False, "save a key with the key icon first")
            return
        async with websockets.connect("ws://127.0.0.1:%s/api/live/ws" % BASE.rsplit(":", 1)[1],
                                      origin="http://127.0.0.1:%s" % BASE.rsplit(":", 1)[1]) as ws:
            await ws.send(json.dumps({"screen": False, "ocr": False}))
            events, started = [], time.monotonic()

            async def reader():
                async for m in ws:
                    if isinstance(m, str):
                        events.append((time.monotonic(), json.loads(m)))
            rd = asyncio.create_task(reader())

            async def wait(pred, t):
                end = time.monotonic() + t
                while time.monotonic() < end:
                    hit = next(((tt, e) for tt, e in events if pred(e)), None)
                    if hit:
                        return hit
                    await asyncio.sleep(0.05)
                return None, None

            ready = await wait(lambda e: e.get("kind") == "ready", 25)
            check("Gemini Live connected", ready[0] is not None, (events[-1][1].get("text", "") if events else "")[:120])
            if not ready[0]:
                rd.cancel()
                return
            t0 = time.monotonic()
            await ws.send(json.dumps({"text": "Move the mouse pointer slowly around a small square four times using "
                                              "move_pointer near x 400 y 400. Do it in one go."}))
            task_ev = await wait(lambda e: e.get("kind") == "task" and e.get("event") == "started", 40)
            check("voice request became a background task", task_ev[0] is not None,
                  "%.1f s" % ((task_ev[0] or t0) - t0))
            n_before = len(events)
            t_q = time.monotonic()
            await ws.send(json.dumps({"text": "Quick question while that runs: what is 12 times 12?"}))
            await asyncio.sleep(8)
            running = [e for _, e in events[n_before:] if e.get("kind") == "task" and e.get("event") in ("step_done", "step_started")]
            replied = [e for tt, e in events if tt > t_q and e.get("kind") == "assistant"]
            check("voice answered a question during the task", bool(replied) and bool(running),
                  "".join(e.get("text", "") for e in replied)[:80])
            done = await wait(lambda e: e.get("kind") == "task" and e.get("event") in ("completed", "failed"), 120)
            check("task finished while connected", done[0] is not None, str((done[1] or {}).get("event")))
            rd.cancel()
    asyncio.run(go())


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--gemini", action="store_true", help="also test a real Gemini Live session (needs quota)")
    a = ap.parse_args()
    run_tasks()
    if a.gemini:
        run_gemini()
    print("\n%d/%d checks passed" % (sum(RESULTS), len(RESULTS)))
    sys.exit(0 if all(RESULTS) else 1)
