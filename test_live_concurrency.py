"""Concurrency test for voice + background task execution.

Real code paths: gemini_live.relay, live_tasks.LiveTaskManager, mcp_ghost.run_tool, Ghost's
ActionCenter gate (in-process backend from server.py) and the cross-process desktop flock.
Stand-ins: the Gemini Live session (scripted, records timings) and ghostd (each mouse/keyboard
action takes 0.4 s and logs its start/end to a shared file so overlaps are detectable, including
from a second OS process).

Run:  .live-env/bin/python test_live_concurrency.py     (exit code 0 = all checks passed)
"""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace as NS

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="ghost-concurrency-")
os.environ["GHOST_DATA_DIR"] = TMP
os.environ["GHOST_DESKTOP_LOCK"] = os.path.join(TMP, "desktop.lock")
LOG = os.path.join(TMP, "input.log")
ACTION_S = 0.4
sys.path.insert(0, HERE)

import server  # noqa: E402  (installs the in-process gate backend)
import gemini_live  # noqa: E402
import mcp_ghost  # noqa: E402
from google.genai import types  # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print("%s %-62s %s" % ("PASS" if ok else "FAIL", name, detail), flush=True)


# -- ghostd stand-in -------------------------------------------------------------------

INPUT_CMDS = {"click", "move", "type", "key", "drag", "scroll"}
log_lock = threading.Lock()
received = []


def fake_daemon(req, timeout=180):
    cmd = req.get("cmd")
    if cmd == "status":
        return {"ok": True, "frontmost": "TextEdit", "x": 10, "y": 10,
                "screens": [{"x": 0, "y": 0, "w": 1440, "h": 900, "main": True}]}
    if cmd in INPUT_CMDS:
        start = time.time()
        time.sleep(ACTION_S)
        end = time.time()
        with log_lock:
            received.append(req)
            with open(LOG, "a") as f:
                f.write(json.dumps({"who": "main", "cmd": cmd, "start": start, "end": end,
                                    "text": req.get("text")}) + "\n")
        return {"ok": True, "x": 1, "y": 1}
    return {"ok": True}


mcp_ghost.daemon = fake_daemon
server.ACTIONS.capture = lambda w: None
server.ACTIONS.context = lambda tool, args: {}
server.ACTIONS.set_mode("off")

SUBPROC = r'''
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
import mcp_ghost
class Allow:
    def begin(self, tool, args, source): return {"id": "x", "allowed": True, "mutating": True}
    def end(self, *a, **k): pass
mcp_ghost.BACKEND = Allow()
def daemon(req, timeout=180):
    if req.get("cmd") == "click":
        s = time.time(); time.sleep(%s); e = time.time()
        with open(sys.argv[2], "a") as f:
            f.write(json.dumps({"who": "other-process", "cmd": "click", "start": s, "end": e}) + "\n")
    return {"ok": True, "x": 1, "y": 1}
mcp_ghost.daemon = daemon
for i in range(4):
    mcp_ghost.run_tool("click", {"x": 5, "y": 5}, source="other-process")
''' % ACTION_S


# -- Gemini Live stand-in ----------------------------------------------------------------

class FakeSession:
    def __init__(self):
        self.events = asyncio.Queue()
        self.audio_in, self.text_in, self.tool_responses, self.context = [], [], [], []

    async def send_realtime_input(self, audio=None, text=None, video=None, audio_stream_end=None):
        now = time.monotonic()
        if audio is not None:
            self.audio_in.append((now, bytes(audio.data)))
        if text is not None:
            self.text_in.append((now, text))

    async def send_tool_response(self, function_responses):
        now = time.monotonic()
        for r in function_responses:
            self.tool_responses.append((now, r.id, r.name, r.response))

    async def send_client_content(self, turns, turn_complete):
        self.context.append((time.monotonic(), turns[0].parts[0].text, turn_complete))

    def receive(self):
        async def gen():
            while True:
                yield await self.events.get()
        return gen()

    async def user(self, text="Max, go ahead"):
        await self.events.put(NS(tool_call_cancellation=None, tool_call=None, server_content=NS(
            interrupted=False, input_transcription=NS(text=text), output_transcription=None,
            model_turn=None, turn_complete=False, interaction_status=None)))

    async def tool_call(self, *calls):
        await self.events.put(NS(tool_call_cancellation=None, server_content=None,
                                 tool_call=NS(function_calls=[NS(id=i, name=n, args=a) for i, n, a in calls])))
        return time.monotonic()

    async def say(self, chunk=b"\x01\x02" * 400, done=False):
        part = NS(inline_data=NS(mime_type="audio/pcm;rate=24000", data=chunk))
        await self.events.put(NS(tool_call_cancellation=None, tool_call=None, server_content=NS(
            interrupted=False, input_transcription=None, output_transcription=NS(text="ok "),
            model_turn=NS(parts=[part]), turn_complete=done, interaction_status=None)))
        return time.monotonic()


class FakeBrowser:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.sent = []
        self.close_code = None

    async def send(self, m):
        self.sent.append((time.monotonic(), m))

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self.incoming.get()
        if item is None:
            raise StopAsyncIteration
        return item

    def json_events(self, kind=None):
        out = []
        for t, m in self.sent:
            if isinstance(m, str):
                d = json.loads(m)
                if kind is None or d.get("kind") == kind:
                    out.append((t, d))
        return out


async def wait_for(pred, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        await asyncio.sleep(0.01)
    return False


def response_for(session, call_id):
    return next(((t, r) for t, i, n, r in session.tool_responses if i == call_id), (None, None))


async def scenario():
    sess, br = FakeSession(), FakeBrowser()
    relay = asyncio.create_task(gemini_live.relay(br, sess, "models/test", screen=False, ocr=False, memory=None))
    await asyncio.sleep(0.05)

    # 1. A 5-step desktop task is acknowledged immediately, not after ~2 s of work.
    await sess.user()
    t_call = await sess.tool_call(("c1", "click", {"x": 100, "y": 100}), ("c2", "type_text", {"text": "draft", "app": "Code"}),
                                  ("c3", "press_key", {"keys": "enter", "app": "Code"}), ("c4", "click", {"x": 200, "y": 200}),
                                  ("c5", "click", {"x": 300, "y": 300}))
    await wait_for(lambda: response_for(sess, "c5")[0], 2)
    t_ack, r = response_for(sess, "c5")
    ack_ms = (t_ack - t_call) * 1000 if t_ack else 1e9
    check("actions acknowledged before execution finishes", ack_ms < 300 and r.get("status") == "started",
          "%.0f ms, task %s" % (ack_ms, r and r.get("task_id")))
    t1 = r["task_id"]
    await sess.say(done=True)  # the model says "OK, working on it" and finishes its turn, as a real one does

    # 2. Concurrent load from a routine thread and a second OS process, all fighting for the mouse.
    proc = subprocess.Popen([sys.executable, "-c", SUBPROC, HERE, LOG])
    routine = threading.Thread(target=lambda: [mcp_ghost.run_tool("click", {"x": 9, "y": 9}, "routine:demo") for _ in range(3)])
    routine.start()

    # 3. Mic audio keeps streaming to Gemini in real time while the task runs.
    lat = []
    for i in range(40):
        chunk = bytes([i % 256]) * 640
        sent_at = time.monotonic()
        await br.incoming.put(chunk)
        await wait_for(lambda: any(c == chunk for _, c in sess.audio_in), 1)
        got = next((t for t, c in sess.audio_in if c == chunk), None)
        lat.append(((got or 1e9) - sent_at) * 1000)
        await asyncio.sleep(0.02)
    task_running = gemini_live.TASKS.status(t1)[0]["status"] in ("queued", "running")
    check("mic audio forwarded during task (40 chunks)", max(lat) < 60 and len(sess.audio_in) >= 40,
          "max %.1f ms, avg %.1f ms, task still %s" % (max(lat), sum(lat) / len(lat), "active" if task_running else "done"))

    # 3b. Silent progress context is sent while the task is still running (before the next user turn).
    await wait_for(lambda: any(not tc and ("progress" in txt or "step" in txt) for _, txt, tc in sess.context), 3)

    # 4. Gemini's speech keeps reaching the browser during the task.
    await sess.user()
    t_say = await sess.say()
    await wait_for(lambda: any(t >= t_say and m.get("text", "").strip() == "ok" for t, m in br.json_events("assistant")), 1)
    t_reply = next((t for t, m in br.json_events("assistant") if t >= t_say and m.get("text", "").strip() == "ok"), None)
    await asyncio.sleep(0.05)
    check("busy transcript without PCM", t_reply is not None and not any(isinstance(m, bytes) and t >= t_say for t, m in br.sent) and gemini_live.TASKS.status(t1)[0]["status"] in ("queued", "running"))

    # 5. A new spoken/typed instruction gets through mid-task.
    t_txt = time.monotonic()
    await br.incoming.put(json.dumps({"text": "also open Notes after that"}))
    await wait_for(lambda: any(x == "also open Notes after that" for _, x in sess.text_in), 1)
    t_got = next((t for t, x in sess.text_in if x == "also open Notes after that"), None)
    check("new instruction delivered mid-task", t_got is not None and (t_got - t_txt) * 1000 < 60,
          "%.1f ms" % (((t_got or 1e9) - t_txt) * 1000))

    # 6. Progress query answers instantly with live state.
    t_q = await sess.tool_call(("q1", "task_status", {"task_id": t1}))
    await wait_for(lambda: response_for(sess, "q1")[0], 1)
    t_a, r = response_for(sess, "q1")
    st = (r or {}).get("tasks", [{}])[0]
    check("task_status answers instantly mid-task", t_a and (t_a - t_q) * 1000 < 150 and st.get("status") in ("running", "queued"),
          "%.0f ms, %s step %s/%s" % (((t_a or 1e9) - t_q) * 1000, st.get("status"), st.get("step"), st.get("total")))

    # 7. Modify: a queued second task gets new arguments before it runs; the running task gets a step appended.
    await sess.tool_call(("d1", "type_text", {"text": "old text", "app": "Code"}))
    await wait_for(lambda: response_for(sess, "d1")[0], 1)
    t2 = response_for(sess, "d1")[1]["task_id"]
    await sess.tool_call(("m1", "modify_task", {"task_id": t2, "args": {"text": "new text"}}),
                         ("m2", "modify_task", {"task_id": t1, "append": [{"tool": "press_key", "args": {"keys": "cmd+s", "app": "Code"}}]}))
    await wait_for(lambda: response_for(sess, "m2")[0], 1)
    m1, m2 = response_for(sess, "m1")[1], response_for(sess, "m2")[1]
    check("modify_task accepted for queued + running tasks", "task" in (m1 or {}) and "task" in (m2 or {}),
          "t2 pending=%s, t1 total=%s" % ((m1 or {}).get("task", {}).get("pending"), (m2 or {}).get("task", {}).get("total")))

    # 8. Cancel: a third long task is stopped after it starts; the rest of it never runs.
    await sess.tool_call(*[("k%d" % i, "click", {"x": 400 + i, "y": 400}) for i in range(6)])
    await wait_for(lambda: response_for(sess, "k5")[0], 1)
    t3 = response_for(sess, "k5")[1]["task_id"]
    await wait_for(lambda: gemini_live.TASKS.status(t3)[0]["status"] == "running", 20)
    await sess.tool_call(("x1", "cancel_task", {"task_id": t3}))
    await wait_for(lambda: gemini_live.TASKS.status(t3)[0]["status"] == "cancelled", 10)
    s3 = gemini_live.TASKS.status(t3)[0]
    check("cancel_task stops a running task early", s3["status"] == "cancelled" and s3["step"] < 6,
          "%d/6 steps ran" % s3["step"])

    # 9. Observation waits for queued actions (barrier) and still answers.
    await wait_for(lambda: not gemini_live.TASKS.busy(), 20)
    await sess.tool_call(("b1", "click", {"x": 1, "y": 1}), ("b2", "click", {"x": 2, "y": 2}), ("b3", "click", {"x": 3, "y": 3}))
    await wait_for(lambda: response_for(sess, "b3")[0], 1)
    t4 = response_for(sess, "b3")[1]["task_id"]
    t_obs = await sess.tool_call(("o1", "computer_status", {}))
    await wait_for(lambda: response_for(sess, "o1")[0], 10)
    t_o, r_o = response_for(sess, "o1")
    done4 = gemini_live.TASKS.status(t4)[0]
    waited = (t_o or 1e9) - t_obs
    check("observation waits for queued actions to land", t_o is not None and "result" in (r_o or {}) and
          done4["status"] == "completed" and waited >= 3 * 0.4 * 0.9,
          "answered after %.2f s, %s %s" % (waited, t4, done4["status"]))
    await sess.say(done=True)

    # 10. Completion is announced to the model once it is idle; progress went silently.
    await sess.say(done=True)  # model finishes its turn -> idle
    await wait_for(lambda: any(tc and t1 in txt and "completed" in txt for _, txt, tc in sess.context), 8)
    finals = [txt for _, txt, tc in sess.context if tc]
    progress = [txt for _, txt, tc in sess.context if not tc]
    check("completion announced to model (turn_complete)", any(t1 in f and "completed" in f for f in finals),
          (finals[0][:90] + "…") if finals else "none")
    check("progress sent as silent context", any("progress" in p or "step" in p for p in progress), "%d notes" % len(progress))

    # 11. Browser saw live task events and per-step tool updates.
    kinds = {d["event"] for _, d in br.json_events("task")}
    tool_ids = {d["id"] for _, d in br.json_events("tool")}
    check("browser received real-time task events", {"queued", "started", "step_done", "completed", "cancelled"} <= kinds,
          ", ".join(sorted(kinds)))
    check("per-step tool updates for UI", any(i.startswith(t1 + ".") for i in tool_ids), "%d step ids" % len(tool_ids))

    # 12. Modified args really executed; appended step ran.
    texts = [q.get("text") for q in received if q.get("cmd") == "type"]
    keys = [q.get("keys") for q in received if q.get("cmd") == "key"]
    check("modified args executed (queued task)", "new text" in texts and "old text" not in texts, str(texts))
    check("appended step executed (running task)", "cmd+s" in keys, str(keys))

    # 13. Session never disconnected; mic path still live after all of it.
    last = b"\xff" * 640
    await br.incoming.put(last)
    await wait_for(lambda: any(c == last for _, c in sess.audio_in), 1)
    check("voice session stayed connected throughout", not relay.done() and any(c == last for _, c in sess.audio_in))

    routine.join(30)
    proc.wait(60)

    # 14. The voice connection drops mid-task: nothing it started keeps driving the desktop.
    await wait_for(lambda: not gemini_live.TASKS.busy(), 20)
    await sess.user()
    await sess.tool_call(*[("z%d" % i, "click", {"x": 600 + i, "y": 600}) for i in range(8)])
    await wait_for(lambda: response_for(sess, "z7")[0], 1)
    t5 = response_for(sess, "z7")[1]["task_id"]
    await wait_for(lambda: gemini_live.TASKS.status(t5)[0]["status"] == "running", 10)
    await br.incoming.put(None)
    try:
        await asyncio.wait_for(relay, 5)
    except Exception:
        pass
    await wait_for(lambda: gemini_live.TASKS.status(t5)[0]["status"] == "cancelled", 3)
    s5 = gemini_live.TASKS.status(t5)[0]
    ran_before = s5["step"]
    await asyncio.sleep(ACTION_S * 3)
    check("voice disconnect cancels its running task", s5["status"] == "cancelled" and s5["step"] < 8 and
          gemini_live.TASKS.status(t5)[0]["step"] == ran_before,
          "%s after %d/8 steps (%s)" % (s5["status"], s5["step"], s5.get("reason")))
    return proc.returncode


def overlaps():
    rows = [json.loads(l) for l in open(LOG)]
    rows.sort(key=lambda r: r["start"])
    bad = [(a, b) for a, b in zip(rows, rows[1:]) if b["start"] < a["end"] - 1e-4]
    return rows, bad


def main():
    rc = asyncio.run(scenario())
    rows, bad = overlaps()
    who = sorted({r["who"] for r in rows})
    sources = {}
    for a in server.ACTIONS.recent(200):
        sources[a["source"].split(":")[0]] = sources.get(a["source"].split(":")[0], 0) + 1
    check("second OS process ran its clicks", rc == 0 and any(r["who"] == "other-process" for r in rows),
          "exit %s" % rc)
    check("mouse/keyboard actions never overlapped (all sources)", not bad and len(rows) >= 15,
          "%d actions from %s; sources %s; overlaps %d" % (len(rows), who, sources, len(bad)))
    passed = sum(RESULTS)
    print("\n%d/%d checks passed" % (passed, len(RESULTS)))
    sys.exit(0 if passed == len(RESULTS) else 1)


if __name__ == "__main__":
    main()
