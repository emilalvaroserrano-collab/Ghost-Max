"""Regression tests for the P0 runaway-input fixes (stdlib only, offline, no real input).

  python3 -m unittest test_safety

GhostdControlTest builds ghostd/main.swift and runs it HEADLESS on a private socket
(GHOSTD_HOME): only `wait` commands run and every typing request is refused before it
types, so no mouse or keyboard event is ever posted. It is skipped when swiftc is missing
or Unix sockets cannot be bound (sandboxes).
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="ghost-safety-")
os.environ.setdefault("GHOST_DESKTOP_LOCK", os.path.join(TMP, "desktop.lock"))
os.environ.setdefault("GHOST_DATA_DIR", TMP)
sys.path.insert(0, HERE)

import action_center  # noqa: E402
import live_tasks  # noqa: E402
import mcp_ghost  # noqa: E402
import safety  # noqa: E402


def wait_until(pred, timeout=3.0, step=0.01):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return pred()


# ---------------------------------------------------------------------------------------
# ghostd (real daemon, headless)
# ---------------------------------------------------------------------------------------

def _can_bind_unix(path):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.bind(path)
        return True
    except OSError:
        return False
    finally:
        s.close()
        try:
            os.unlink(path)
        except OSError:
            pass


class GhostdControlTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = None
        for base in ("/tmp", tempfile.gettempdir()):  # short path: sun_path is 104 bytes
            try:
                cls.home = tempfile.mkdtemp(prefix="gd-", dir=base)
                break
            except OSError:
                continue
        if not cls.home or len(cls.home) > 80:
            raise unittest.SkipTest("no short writable temp dir for the test socket")
        cls.sock = os.path.join(cls.home, "ghost.sock")
        if not shutil.which("swiftc"):
            raise unittest.SkipTest("swiftc not installed")
        if not _can_bind_unix(cls.sock):
            raise unittest.SkipTest("cannot bind Unix sockets here (sandbox)")
        binary = os.path.join(cls.home, "ghostd")
        build = subprocess.run(["swiftc", "-O", "-swift-version", "5", "-module-cache-path",
                                os.path.join(cls.home, "mc"), "-o", binary, os.path.join(HERE, "ghostd", "main.swift")],
                               capture_output=True, text=True, timeout=600)
        if build.returncode != 0:
            raise AssertionError("ghostd build failed:\n" + build.stderr[-3000:])
        env = dict(os.environ, GHOSTD_HOME=cls.home, GHOSTD_HEADLESS="1")
        cls.proc = subprocess.Popen([binary], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not wait_until(lambda: os.path.exists(cls.sock), 10):
            cls.proc.kill()
            raise AssertionError("headless ghostd did not start")

    @classmethod
    def tearDownClass(cls):
        proc = getattr(cls, "proc", None)
        if proc:
            proc.kill()
            proc.wait(5)
        shutil.rmtree(cls.home, ignore_errors=True)

    def call(self, req, timeout=10):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(self.sock)
        try:
            s.sendall((json.dumps(req) + "\n").encode())
            buf = b""
            while b"\n" not in buf:
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
            return json.loads(buf.split(b"\n")[0])
        finally:
            s.close()

    def setUp(self):
        self.call({"cmd": "arm"})

    def run_bg(self, req):
        out = {}
        th = threading.Thread(target=lambda: out.update(self.call(req), _t=time.time()))
        th.start()
        return th, out

    def test_stop_is_answered_while_input_runs_and_ends_it(self):
        th, out = self.run_bg({"cmd": "wait", "ms": 8000})
        self.assertTrue(wait_until(lambda: self.call({"cmd": "safety"})["safety"]["running"] == "wait"))
        t0 = time.time()
        r = self.call({"cmd": "estop", "reason": "escape"}, timeout=2)
        self.assertLess(time.time() - t0, 0.5, "stop waited behind the running command")
        self.assertTrue(r["safety"]["stopped"])
        th.join(3)
        self.assertFalse(th.is_alive(), "running command did not end after the stop")
        self.assertLess(out["_t"] - t0, 0.5)
        self.assertFalse(out["ok"])
        self.assertTrue(out["aborted"] and out["stopped"])
        self.assertEqual(out["reason"], "escape")

    def test_latched_stop_refuses_all_input_until_resumed(self):
        self.call({"cmd": "estop", "reason": "ui"})
        for req in ({"cmd": "type", "text": "should never be typed"}, {"cmd": "click", "at": [5, 5]},
                    {"cmd": "key", "keys": "cmd+a"}, {"cmd": "wait", "ms": 10}):
            r = self.call(req)
            self.assertFalse(r["ok"], req)
            self.assertTrue(r["stopped"], req)
            self.assertIn("Do not retry", r["error"])
        self.assertTrue(self.call({"cmd": "status"}).get("ok") is not None)  # control still answers
        self.call({"cmd": "arm"})
        self.assertTrue(self.call({"cmd": "wait", "ms": 10})["ok"])

    def test_abort_ends_command_without_latching(self):
        th, out = self.run_bg({"cmd": "wait", "ms": 8000})
        self.assertTrue(wait_until(lambda: self.call({"cmd": "safety"})["safety"]["running"] == "wait"))
        r = self.call({"cmd": "abort", "reason": "cancelled"})
        self.assertTrue(r["aborted"])
        th.join(3)
        self.assertTrue(out.get("aborted"))
        self.assertFalse(out.get("stopped"))
        self.assertFalse(self.call({"cmd": "safety"})["safety"]["stopped"])
        self.assertTrue(self.call({"cmd": "wait", "ms": 10})["ok"])

    def test_client_hangup_aborts_its_command(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(self.sock)
        s.sendall(b'{"cmd":"wait","ms":8000}\n')
        self.assertTrue(wait_until(lambda: self.call({"cmd": "safety"})["safety"]["running"] == "wait"))
        s.close()  # the controller died
        self.assertTrue(wait_until(lambda: self.call({"cmd": "safety"})["safety"]["running"] is None, 1.0),
                        "command kept running after its client disconnected")

    def test_typing_refused_when_wrong_app_is_frontmost(self):
        r = self.call({"cmd": "type", "text": "x", "expect_app": "NoSuchApp-7f3a"})
        self.assertFalse(r["ok"])
        self.assertNotIn("chars", r)

    def test_click_refused_when_wrong_app_is_expected(self):
        r = self.call({"cmd": "click", "at": [5, 5], "expect_app": "NoSuchApp-7f3a"})
        self.assertFalse(r["ok"])
        self.assertTrue(r.get("focus_mismatch"))
        self.assertNotIn("x", r)

    def test_clicktext_refused_when_wrong_app_is_expected(self):
        r = self.call({"cmd": "clicktext", "text": "anything", "expect_app": "NoSuchApp-7f3a"})
        self.assertFalse(r["ok"])
        self.assertTrue(r.get("focus_mismatch"))

    def test_busy_marks_automation_active(self):
        self.call({"cmd": "busy", "seconds": 2})
        self.assertTrue(self.call({"cmd": "safety"})["safety"]["automation_active"])


# ---------------------------------------------------------------------------------------
# mcp_ghost gate
# ---------------------------------------------------------------------------------------

class Allow:
    def __init__(self):
        self.ended = []

    def begin(self, tool, args, source):
        return {"id": "a1", "allowed": True, "mutating": tool not in action_center.READ_ONLY}

    def end(self, action_id, ok, error=None, result=None, timing=None):
        self.ended.append((ok, error))


class McpGateTest(unittest.TestCase):
    def setUp(self):
        self.saved = (mcp_ghost.daemon, mcp_ghost.BACKEND, dict(mcp_ghost.TOOLS_BY_NAME))
        self.backend = mcp_ghost.BACKEND = Allow()
        self.ran = []

    def tearDown(self):
        mcp_ghost.daemon, mcp_ghost.BACKEND = self.saved[0], self.saved[1]
        mcp_ghost.TOOLS_BY_NAME.clear()
        mcp_ghost.TOOLS_BY_NAME.update(self.saved[2])

    def fake(self, safety_state=None, reply=None):
        def daemon(req, timeout=180):
            self.ran.append(req["cmd"])
            if req["cmd"] == "safety":
                return {"ok": True, "safety": safety_state or {"stopped": False}}
            res = reply or {"ok": True}
            if not res.get("ok") and (res.get("stopped") or res.get("aborted")):
                raise mcp_ghost.InputHalted(res)
            return res
        mcp_ghost.daemon = daemon

    def test_halted_reply_raises_input_halted(self):
        self.fake(reply={"ok": False, "aborted": True, "stopped": True, "reason": "user_mouse", "typed": 3,
                         "error": "Stopped part-way"})
        with self.assertRaises(mcp_ghost.InputHalted) as cm:
            mcp_ghost.run_tool("type_text", {"text": "hello", "app": "TextEdit"}, "test")
        self.assertTrue(cm.exception.halt and cm.exception.latched)
        self.assertEqual(cm.exception.reason, "user_mouse")
        self.assertEqual(self.backend.ended[-1][0], False)

    def test_type_text_passes_expected_app(self):
        sent = []
        self.fake()
        inner = mcp_ghost.daemon
        mcp_ghost.daemon = lambda req, timeout=180: (sent.append(req), inner(req, timeout))[1]
        mcp_ghost.run_tool("type_text", {"text": "hi", "app": "Code"}, "test")
        self.assertEqual([r for r in sent if r["cmd"] == "type"][0]["expect_app"], "Code")

    def test_stopped_blocks_tools_that_bypass_ghostd(self):
        self.fake(safety_state={"stopped": True, "reason": "escape"})
        called = []
        mcp_ghost.TOOLS_BY_NAME["open_app"] = dict(mcp_ghost.TOOLS_BY_NAME["open_app"],
                                                   handler=lambda a: called.append(a))
        with self.assertRaises(mcp_ghost.InputHalted):
            mcp_ghost.run_tool("open_app", {"app": "Safari"}, "test")
        self.assertEqual(called, [], "open_app ran while Max was stopped")

    def test_read_only_tools_still_work_when_stopped(self):
        self.fake(safety_state={"stopped": True, "reason": "escape"},
                  reply={"ok": True, "frontmost": "Finder", "x": 1, "y": 1, "screens": []})
        mcp_ghost.run_tool("computer_status", {}, "test")

    def test_gate_stop_decision_is_a_halt(self):
        class Stopped(Allow):
            def begin(self, tool, args, source):
                return {"id": "a2", "allowed": False, "decision": "stopped", "error": "Max is stopped (escape)."}
        mcp_ghost.BACKEND = Stopped()
        self.fake()
        with self.assertRaises(mcp_ghost.InputHalted):
            mcp_ghost.run_tool("click", {"x": 1, "y": 1}, "test")


# ---------------------------------------------------------------------------------------
# task manager
# ---------------------------------------------------------------------------------------

class SlowExec:
    """execute() stand-in: each step blocks until aborted or `step_s` passes."""

    def __init__(self, step_s=2.0):
        self.step_s = step_s
        self.aborted = threading.Event()
        self.calls = []
        self.latch_next = False

    def __call__(self, tool, args, source):
        self.calls.append(tool)
        if self.aborted.wait(self.step_s):
            self.aborted.clear()
            raise mcp_ghost.InputHalted({"aborted": True, "stopped": self.latch_next, "reason":
                                         "user_mouse" if self.latch_next else "cancelled", "error": "Stopped part-way"})
        return {"ok": True}

    def abort(self, reason):
        self.aborted.set()


class TaskManagerTest(unittest.TestCase):
    def make(self, step_s=2.0, store=None):
        ex = SlowExec(step_s)
        return ex, live_tasks.LiveTaskManager(ex, store=store, on_abort=ex.abort)

    def test_cancel_aborts_the_running_step(self):
        ex, tm = self.make(step_s=5)
        t = tm.submit("type", [{"tool": "type_text", "args": {"text": "x" * 500}}, {"tool": "press_key"}])
        self.assertTrue(wait_until(lambda: tm.status(t["id"])[0]["status"] == "running" and ex.calls))
        t0 = time.time()
        tm.cancel(t["id"], reason="cancelled by user")
        self.assertTrue(wait_until(lambda: tm.status(t["id"])[0]["status"] == "cancelled", 1.0))
        self.assertLess(time.time() - t0, 1.0)
        self.assertEqual(ex.calls, ["type_text"], "a step after the cancel ran")

    def test_user_takeover_cancels_every_queued_task(self):
        ex, tm = self.make(step_s=5)
        ex.latch_next = True
        a = tm.submit("a", [{"tool": "type_text"}])
        b = tm.submit("b", [{"tool": "click"}])
        self.assertTrue(wait_until(lambda: tm.status(a["id"])[0]["status"] == "running"))
        ex.abort("user")  # ghostd halts the step: the user took over
        self.assertTrue(wait_until(lambda: tm.status(b["id"])[0]["status"] == "cancelled", 1.0))
        self.assertEqual(tm.status(a["id"])[0]["status"], "cancelled")
        self.assertEqual(ex.calls, ["type_text"])

    def test_owner_disconnect_cancels_only_its_tasks(self):
        ex, tm = self.make(step_s=0.3)
        tm.pause("all")
        mine = tm.submit("mine", [{"tool": "click"}], owner="live-1")
        other = tm.submit("other", [{"tool": "click"}], owner="live-2")
        tm.cancel_owner("live-1", reason="voice session disconnected")
        self.assertTrue(wait_until(lambda: tm.status(mine["id"])[0]["status"] == "cancelled", 1.0))
        self.assertEqual(tm.status(mine["id"])[0]["reason"], "voice session disconnected")
        tm.resume(other["id"])
        self.assertTrue(wait_until(lambda: tm.status(other["id"])[0]["status"] == "completed"))

    def test_paused_task_holds_until_resumed(self):
        ex, tm = self.make(step_s=0.05)
        t = tm.submit("t", [{"tool": "click"}])
        tm.pause(t["id"])
        time.sleep(0.3)
        self.assertIn(tm.status(t["id"])[0]["status"], ("paused", "queued"))
        self.assertTrue(tm.status(t["id"])[0]["paused"] or tm.status(t["id"])[0]["status"] == "paused")
        self.assertFalse(tm.taking_control())
        tm.resume(t["id"])
        self.assertTrue(wait_until(lambda: tm.status(t["id"])[0]["status"] == "completed"))

    def test_restart_marks_active_tasks_interrupted_and_never_runs_them(self):
        path = os.path.join(TMP, "tasks-restart.json")
        ex, tm = self.make(step_s=5, store=path)
        t = tm.submit("long", [{"tool": "type_text"}, {"tool": "click"}])
        self.assertTrue(wait_until(lambda: tm.status(t["id"])[0]["status"] == "running"))
        ex2, tm2 = self.make(step_s=0.01, store=path)  # "restart": a new manager reads the same file
        st = tm2.status(t["id"])[0]
        self.assertEqual(st["status"], "interrupted")
        time.sleep(0.2)
        self.assertEqual(ex2.calls, [])
        new = tm2.submit("next", [{"tool": "click"}])
        self.assertNotEqual(new["id"], t["id"])
        ex.abort("cleanup")


# ---------------------------------------------------------------------------------------
# watchdog + gate
# ---------------------------------------------------------------------------------------

class FakeDaemon:
    def __init__(self):
        self.state = {"stopped": False, "stop_seq": 0, "reason": ""}
        self.commands = []
        self.up = True

    def query(self):
        return dict(self.state) if self.up else None

    def command(self, cmd, **kw):
        self.commands.append((cmd, kw))
        if not self.up:
            return None
        if cmd == "estop":
            self.state.update(stopped=True, reason=kw.get("reason"), stop_seq=self.state["stop_seq"] + 1)
        elif cmd == "arm":
            self.state.update(stopped=False, reason="")
        return {"ok": True, "safety": dict(self.state)}


class SafetyMonitorTest(unittest.TestCase):
    def setUp(self):
        self.d = FakeDaemon()
        self.mon = safety.SafetyMonitor(self.d.query, self.d.command, log_dir=TMP)
        self.fired, self.notes = [], []
        self.mon.add_stop_handler(lambda ev: self.fired.append(ev) or {"tasks": ["t1"]})
        self.mon.subscribe(self.notes.append)
        self.mon.poll_once()

    def test_daemon_stop_cancels_workers_once(self):
        self.d.state.update(stopped=True, reason="escape", stop_seq=1)
        self.mon.poll_once()
        self.mon.poll_once()
        self.assertEqual(len(self.fired), 1)
        self.assertEqual(self.fired[0]["reason"], "escape")
        self.assertTrue(self.mon.stopped())
        self.assertIn("Escape", self.mon.blocked_error())
        self.assertEqual(self.notes[-1]["type"], "stopped")

    def test_mouse_takeover_preserves_jobs_until_explicit_give(self):
        held=[]
        self.mon.set_manual_takeover_handler(lambda ev:held.append(ev["reason"]))
        self.d.state.update(stopped=True, reason="user_mouse", stop_seq=1)
        self.mon.poll_once()
        self.assertEqual(held,["user_mouse"])
        self.assertEqual(self.fired,[])
        self.assertTrue(self.mon.takeover_latched)
        self.assertFalse(self.mon.stopped())
        self.assertTrue(self.d.state["stopped"])
        self.assertEqual(self.notes[-1]["type"],"control_taken")
        self.assertTrue(self.mon.give_back_control())
        self.assertFalse(self.d.state["stopped"])
        self.assertFalse(self.mon.takeover_latched)
        self.assertEqual(self.notes[-1]["type"],"control_returned")
        self.assertFalse(self.fired)

    def test_emergency_stop_overrides_manual_handoff(self):
        self.mon.set_manual_takeover_handler(lambda ev:None)
        self.d.state.update(stopped=True,reason="user_keyboard",stop_seq=1)
        self.mon.poll_once()
        self.mon.stop(reason="ui")
        self.assertTrue(self.mon.stopped())
        self.assertEqual(len(self.fired),1)
        self.assertFalse(self.mon.give_back_control())
        self.assertTrue(self.d.state["stopped"])

    def test_ui_stop_holds_even_when_ghostd_is_down(self):
        self.d.up = False
        self.mon.stop(reason="ui")
        self.assertTrue(self.mon.stopped())
        self.assertEqual(len(self.fired), 1)
        self.mon.resume()
        self.assertFalse(self.mon.stopped())

    def test_resume_never_restarts_anything(self):
        self.mon.stop(reason="ui")
        self.mon.resume()
        self.assertIn(("arm", {}), self.d.commands)
        self.assertEqual(len(self.fired), 1)
        self.assertEqual(self.notes[-1]["type"], "resumed")

    def test_busy_heartbeat(self):
        self.mon.add_busy_check(lambda: True)
        self.mon.poll_once()
        self.assertTrue(any(c == "busy" for c, _ in self.d.commands))
    def test_takeover_lease(self):
        active = [False]
        self.mon.add_busy_check(lambda: True)
        self.mon.add_takeover_check(lambda: active[0])
        self.mon.poll_once()
        self.assertFalse(any(c == "takeover_busy" for c, _ in self.d.commands))
        active[0] = True
        self.mon.poll_once()
        self.assertIn(("takeover_busy", {"seconds": 1.5}), self.d.commands)
        active[0] = False
        self.mon.poll_once()
        self.assertEqual(self.d.commands[-1], ("takeover_busy", {"seconds": 0}))

    def test_gate_refuses_desktop_actions_while_stopped(self):
        ac = action_center.ActionCenter(tempfile.mkdtemp(dir=TMP))
        ac.set_mode("off")
        ac.blocked = self.mon.blocked_error
        self.mon.stop(reason="escape")
        rec = ac.begin("click", {"x": 1, "y": 1}, "test")
        self.assertFalse(rec["allowed"])
        self.assertEqual(rec["decision"], "stopped")
        self.assertTrue(ac.begin("screenshot", {}, "test")["allowed"])

    def test_stop_denies_pending_approvals(self):
        ac = action_center.ActionCenter(tempfile.mkdtemp(dir=TMP), approval_timeout=5)
        ac.set_mode("all")
        out = {}
        th = threading.Thread(target=lambda: out.update(ac.begin("click", {"x": 1, "y": 1}, "test")))
        th.start()
        self.assertTrue(wait_until(lambda: ac.pending()))
        ac.deny_pending()
        th.join(2)
        self.assertFalse(out["allowed"])


class FullStopTest(unittest.TestCase):
    """The Stop button reaches chat turns and MAX (its tasks and terminal commands), not just input."""

    @classmethod
    def setUpClass(cls):
        try:
            import server  # needs google-genai (.live-env)
        except ImportError as e:
            raise unittest.SkipTest("server.py not importable here: %s" % e)
        cls.server = server

    def test_stop_interrupts_busy_chats_and_max(self):
        srv = self.server
        hub = srv.EventHub()
        hub.mark_max_chat_turn("s-busy")
        hub.mark_max_chat_turn("s-done")
        hub.broadcast({"type": "session.execution.started", "data": {"sessionID": "s-busy"}})
        hub.broadcast({"type": "session.execution.started", "data": {"sessionID": "s-external-tui"}})
        hub.broadcast({"type": "session.execution.started", "data": {"sessionID": "s-done"}})
        hub.broadcast({"type": "session.idle", "data": {"sessionID": "s-done"}})
        self.assertEqual(set(hub.busy_sessions()), {"s-busy","s-external-tui"})
        self.assertEqual(hub.max_chat_sessions(), ["s-busy"])
        interrupted, max_calls = [], []

        def oc_request(method, path, body=None, timeout=60):
            interrupted.append(path)
            return {}

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"ok": True, "tasks": ["m1"], "terminal_commands": ["npm run dev"]}).encode()

        def urlopen(req, timeout=None):
            max_calls.append(req.full_url)
            return Resp()
        saved = (srv.HUB, srv.oc_request, srv.urllib.request.urlopen)
        srv.HUB, srv.oc_request, srv.urllib.request.urlopen = hub, oc_request, urlopen
        try:
            out = srv._stop_workers({"reason": "ui"})
        finally:
            srv.HUB, srv.oc_request, srv.urllib.request.urlopen = saved
        self.assertEqual(interrupted, ["/api/session/s-busy/interrupt"])
        self.assertEqual(out["chats"], ["s-busy"])
        self.assertTrue(max_calls and max_calls[0].endswith("/v1/agent/stop-all"))
        self.assertEqual(out["max_tasks"], ["m1"])
        self.assertEqual(out["terminal_commands"], ["npm run dev"])

    def test_stop_still_completes_when_max_is_not_running(self):
        srv = self.server
        saved = srv.MAX_URL
        srv.MAX_URL = "http://127.0.0.1:9"  # nothing listens there
        try:
            out = srv._stop_workers({"reason": "escape"})
        finally:
            srv.MAX_URL = saved
        self.assertEqual(out["terminal_commands"], [])


if __name__ == "__main__":
    unittest.main()
