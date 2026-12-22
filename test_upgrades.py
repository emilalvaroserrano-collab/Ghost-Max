"""Offline tests for the approval gate, action log and routines (no sockets, ghostd or Google)."""
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock
from datetime import datetime

import action_center as ac
import mcp_ghost
import routines as rt


class TargetingTest(unittest.TestCase):
    def test_keyboard_targets_and_reports_unverified(self):
        with mock.patch.object(mcp_ghost, "daemon", return_value={"ok": True, "chars": 1}) as d:
            self.assertRaises(mcp_ghost.ToolError, mcp_ghost.t_type_text, {"text": "x"})
            self.assertRaises(mcp_ghost.ToolError, mcp_ghost.t_press_key, {"keys": "enter", "app": " "})
            d.assert_not_called()
            result = mcp_ghost.t_type_text({"text": "x", "app": "Code"})
            self.assertEqual(d.call_args.args[0]["expect_app"], "Code")
            self.assertIn("unverified", result["outcome"])
            result = mcp_ghost.t_press_key({"keys": "enter", "app": "Code"})
            self.assertEqual(d.call_args.args[0]["expect_app"], "Code")
            self.assertIn("unverified", result["outcome"])
            d.return_value = {"ok": False, "error": "wrong app"}
            self.assertRaises(mcp_ghost.ToolError, mcp_ghost.t_type_text, {"text": "x", "app": "Code"})
            self.assertRaises(mcp_ghost.ToolError, mcp_ghost.t_press_key, {"keys": "enter", "app": "Code"})
class AssessTest(unittest.TestCase):
    def test_read_only_is_safe(self):
        self.assertEqual(ac.assess("screenshot", {})[0], "safe")
        self.assertEqual(ac.assess("get_ocr", {})[0], "safe")

    def test_risky_click_labels(self):
        self.assertEqual(ac.assess("click_text", {"text": "Delete account"})[0], "risky")
        self.assertEqual(ac.assess("click_text", {"text": "Send"})[0], "risky")
        self.assertEqual(ac.assess("click_text", {"text": "Sort order"})[0], "normal")
        self.assertEqual(ac.assess("click", {"x": 1, "y": 2}, {"target_label": "Place order"})[0], "risky")

    def test_keys(self):
        self.assertEqual(ac.assess("press_key", {"keys": "cmd+q"})[0], "risky")
        self.assertEqual(ac.assess("press_key", {"keys": "cmd+c"})[0], "normal")
        self.assertEqual(ac.assess("press_key", {"keys": "return"}, {"frontmost": "TextEdit"})[0], "normal")
        self.assertEqual(ac.assess("press_key", {"keys": "return"}, {"frontmost": "Terminal"})[0], "risky")

    def test_typing(self):
        self.assertEqual(ac.assess("type_text", {"text": "hi"}, {"secure_field": True})[0], "risky")
        self.assertEqual(ac.assess("type_text", {"text": "ls\n"}, {"frontmost": "iTerm2"})[0], "risky")
        self.assertEqual(ac.assess("type_text", {"text": "sudo rm -rf /tmp/x"})[0], "risky")
        self.assertEqual(ac.assess("type_text", {"text": "hello world"})[0], "normal")

    def test_open_app(self):
        self.assertEqual(ac.assess("open_app", {"app": "Terminal"})[0], "risky")
        self.assertEqual(ac.assess("open_app", {"app": "Safari"})[0], "normal")
        self.assertEqual(ac.assess("open_app", {"target": "~/Downloads/x.pkg"})[0], "risky")

    def test_needs_approval(self):
        self.assertFalse(ac.needs_approval("risky", "normal"))
        self.assertTrue(ac.needs_approval("risky", "risky"))
        self.assertTrue(ac.needs_approval("all", "normal"))
        self.assertFalse(ac.needs_approval("all", "safe"))
        self.assertFalse(ac.needs_approval("off", "risky"))


class ActionCenterTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.ctx = {}
        self.center = ac.ActionCenter(self.dir, capture=lambda w: b"\xff\xd8jpeg",
                                      context=lambda t, a: dict(self.ctx), approval_timeout=2)

    def test_read_only_not_logged(self):
        rec = self.center.begin("screenshot", {})
        self.assertTrue(rec["allowed"])
        self.assertEqual(self.center.recent(), [])

    def test_normal_runs_and_logs_screens(self):
        rec = self.center.begin("click_text", {"text": "Open"}, "test")
        self.assertTrue(rec["allowed"])
        self.assertTrue(rec["before"])
        self.center.end(rec["id"], True, result="done")
        got = self.center.get(rec["id"])
        self.assertEqual(got["status"], "ok")
        self.assertTrue(got["after"])
        self.assertTrue(os.path.isfile(self.center.image_path(rec["id"], "after")))

    def test_risky_waits_for_approval(self):
        out = {}
        t = threading.Thread(target=lambda: out.update(self.center.begin("click_text", {"text": "Delete"})))
        t.start()
        for _ in range(100):
            if self.center.pending():
                break
            time.sleep(0.01)
        pending = self.center.pending()
        self.assertEqual(len(pending), 1)
        self.assertTrue(self.center.decide(pending[0]["id"], True))
        t.join(3)
        self.assertTrue(out["allowed"])

    def test_denied_and_timeout(self):
        self.center.approval_timeout = 0.2
        rec = self.center.begin("press_key", {"keys": "cmd+q"})
        self.assertFalse(rec["allowed"])
        self.assertEqual(rec["decision"], "timeout")

    def test_paused_blocks(self):
        self.center.set_mode("paused")
        rec = self.center.begin("scroll", {"dy": 3})
        self.assertFalse(rec["allowed"])
        self.assertEqual(rec["status"], "blocked")
        self.assertTrue(self.center.begin("get_ocr", {})["allowed"])

    def test_mode_persists_and_log_reloads(self):
        self.center.set_mode("all")
        rec = self.center.begin("scroll", {"dy": 1})  # would wait; resolve via thread
        self.assertFalse(rec["allowed"])  # timed out after 2s with nobody approving
        again = ac.ActionCenter(self.dir)
        self.assertEqual(again.mode, "all")
        self.assertEqual(again.get(rec["id"])["status"], "denied")

    def test_password_typing_redacted(self):
        self.center.set_mode("off")
        self.ctx = {"secure_field": True}
        rec = self.center.begin("type_text", {"text": "hunter2"})
        self.assertTrue(rec["allowed"])
        self.assertNotIn("hunter2", json.dumps(rec))
        self.assertTrue(rec["redacted"])

    def test_image_path_validation(self):
        self.assertIsNone(self.center.image_path("../etc/passwd", "before"))
        self.assertIsNone(self.center.image_path("0123456789ab", "x"))
        self.assertTrue(self.center.image_path("0123456789ab", "before").endswith(".jpg"))


class RoutineHelpersTest(unittest.TestCase):
    def test_substitute_and_placeholders(self):
        steps = [{"tool": "type_text", "args": {"text": "report {month} {year}"}}]
        self.assertEqual(rt.placeholders(steps), {"month", "year"})
        out = rt.substitute(steps, {"month": "May", "year": "2027"})
        self.assertEqual(out[0]["args"]["text"], "report May 2027")
        with self.assertRaises(rt.RoutineError):
            rt.substitute(steps, {"month": "May"})

    def test_steps_from_actions(self):
        recs = [
            {"id": "a", "tool": "click_text", "args": {"text": "File"}, "status": "ok"},
            {"id": "b", "tool": "screenshot", "args": {}, "status": "ok"},
            {"id": "c", "tool": "type_text", "args": {"text": "March sales"}, "status": "ok"},
            {"id": "d", "tool": "click_text", "args": {"text": "Oops"}, "status": "error"},
        ]
        steps = rt.steps_from_actions(recs, {"March": "month"})
        self.assertEqual([s["tool"] for s in steps], ["click_text", "type_text"])
        self.assertEqual(steps[1]["args"]["text"], "{month} sales")
        with self.assertRaises(rt.RoutineError):
            rt.steps_from_actions([{"id": "p", "tool": "type_text", "args": {}, "status": "ok", "redacted": True}])

    def test_validate(self):
        names = {"click_text", "type_text", "run_routine"}
        ok = {"name": "x", "steps": [{"tool": "click_text", "args": {"text": "{a}"}}], "params": [{"name": "a"}]}
        self.assertTrue(rt.validate(ok, names))
        bad = [
            {"name": "", "steps": ok["steps"], "params": ok["params"]},
            {"name": "x", "steps": [], "params": []},
            {"name": "x", "steps": [{"tool": "run_routine", "args": {}}]},
            {"name": "x", "steps": ok["steps"], "params": []},
            dict(ok, schedule={"type": "interval", "minutes": 0.5}),
            dict(ok, schedule={"type": "interval", "minutes": 2, "max_runs": 0}),
            dict(ok, schedule={"type": "daily", "time": "25:00"}),
        ]
        for b in bad:
            with self.assertRaises(rt.RoutineError, msg=b):
                rt.validate(b, names)

    def test_is_due(self):
        at = lambda hh, mm: datetime(2027, 3, 3, hh, mm).timestamp()  # a Wednesday
        daily = {"type": "daily", "time": "09:00"}
        self.assertFalse(rt.is_due(daily, None, at(8, 59)))
        self.assertTrue(rt.is_due(daily, None, at(9, 0)))
        self.assertFalse(rt.is_due(daily, at(9, 0), at(9, 30)))
        self.assertFalse(rt.is_due(daily, None, at(10, 30)))
        self.assertFalse(rt.is_due(dict(daily, days=[0]), None, at(9, 5)))
        every = {"type": "interval", "minutes": 30}
        self.assertTrue(rt.is_due(every, None, at(9, 0)))
        self.assertFalse(rt.is_due(every, at(9, 0), at(9, 20)))
        self.assertTrue(rt.is_due(every, at(9, 0), at(9, 31)))


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = rt.RoutineStore(os.path.join(self.dir, "r.json"), {"click_text", "type_text", "wait"})
        self.calls = []
        self.screen = "Inbox Compose"

        def run_tool(tool, args, source):
            self.calls.append((tool, args, source))
            if tool == "click_text" and args["text"] == "Compose":
                self.screen += " New message"
            return {"ok": True}

        self.runner = rt.RoutineRunner(self.store, run_tool, lambda: self.screen, sleep=lambda s: None, settle=0)

    def test_run_ok_with_params_and_expect(self):
        self.store.save({"name": "Mail", "params": [{"name": "who", "default": "Sam"}], "steps": [
            {"tool": "click_text", "args": {"text": "Compose"}, "expect": "New message"},
            {"tool": "type_text", "args": {"text": "Hi {who}"}},
        ]})
        run = self.runner.wait(self.runner.start("mail", {"who": "Ana"})["id"], 5)
        self.assertEqual(run["status"], "ok", run)
        self.assertEqual(self.calls[1][1]["text"], "Hi Ana")
        self.assertEqual(self.calls[0][2], "routine:Mail")
        self.assertEqual(self.store.get("Mail")["last_status"], "ok")

    def test_missing_target_fails(self):
        self.store.save({"name": "Bad", "steps": [{"tool": "click_text", "args": {"text": "Nope"}, "timeout": 0.05}]})
        run = self.runner.wait(self.runner.start("Bad")["id"], 5)
        self.assertEqual(run["status"], "error")
        self.assertIn("never appeared", run["error"])
        self.assertEqual(self.calls, [])

    def test_duplicate_names_rejected(self):
        self.store.save({"name": "A", "steps": [{"tool": "wait", "args": {"seconds": 0}}]})
        with self.assertRaises(rt.RoutineError):
            self.store.save({"name": "a", "steps": [{"tool": "wait", "args": {"seconds": 0}}]})

    def test_scheduler_fires_once(self):
        self.store.save({"name": "Tick", "steps": [{"tool": "wait", "args": {"seconds": 0}}],
                         "schedule": {"type": "interval", "minutes": 5}})
        sched = rt.Scheduler(self.store, self.runner)
        now = time.time()
        self.assertEqual(sched.tick(now), ["Tick"])
        self.assertEqual(sched.tick(now + 10), [])


class FakeBackend:
    def __init__(self, allow=True, mutating=True, down=False):
        self.allow, self.mutating, self.down = allow, mutating, down
        self.ended = []

    def begin(self, tool, args, source):
        if self.down:
            raise ConnectionError("down")
        return {"id": "x", "allowed": self.allow, "mutating": self.mutating, "error": "nope"}

    def end(self, action_id, ok, error=None, result=None, timing=None):
        self.ended.append((action_id, ok))


class RunToolTest(unittest.TestCase):
    def setUp(self):
        self.saved = mcp_ghost.BACKEND
        self.handler = mcp_ghost.TOOLS_BY_NAME["wait"]["handler"]

    def tearDown(self):
        mcp_ghost.BACKEND = self.saved

    def test_denied_raises(self):
        mcp_ghost.BACKEND = FakeBackend(allow=False)
        with self.assertRaises(mcp_ghost.ToolError):
            mcp_ghost.run_tool("press_key", {"keys": "cmd+q"})

    def test_allowed_runs_and_ends(self):
        be = mcp_ghost.BACKEND = FakeBackend()
        out = mcp_ghost.run_tool("wait", {"seconds": 0})
        self.assertTrue(out["ok"])
        self.assertEqual(be.ended, [("x", True)])

    def test_server_down_allows_only_safe(self):
        mcp_ghost.BACKEND = FakeBackend(down=True)
        self.assertTrue(mcp_ghost.run_tool("wait", {"seconds": 0})["ok"])
        with self.assertRaises(mcp_ghost.ToolError):
            mcp_ghost.run_tool("scroll", {"dy": 1})

    def test_routine_tools_registered(self):
        self.assertIn("run_routine", mcp_ghost.TOOLS_BY_NAME)
        self.assertIn("list_routines", mcp_ghost.TOOLS_BY_NAME)


class FakeChrome:
    """Simulates the screens of a Chrome Web Store / chrome://extensions install via ghostd commands."""

    def __init__(self, screens, transitions):
        self.screen = screens[0]
        self.screens = screens
        self.transitions = transitions  # {(screen, clicked_text): next_screen}
        self.log = []

    def items(self):
        return [{"text": t, "conf": 0.9, "cx": 100 + i * 10, "cy": 50 + i * 20, "w": 80, "h": 14}
                for i, t in enumerate(self.screen)]

    def daemon(self, req, timeout=0):
        cmd = req["cmd"]
        self.log.append(req)
        if cmd == "ocr":
            return {"ok": True, "items": self.items()}
        if cmd == "click":
            x, y = req["at"]
            for it in self.items():
                if abs(it["cx"] - x) < 60 and abs(it["cy"] - y) < 1:
                    nxt = self.transitions.get((tuple(self.screen), it["text"]))
                    if nxt is not None:
                        self.screen = nxt
                    break
            return {"ok": True, "x": x, "y": y}
        if cmd in ("key", "type"):
            nxt = self.transitions.get((tuple(self.screen), cmd + ":" + req.get("keys", req.get("text", ""))))
            if nxt is not None:
                self.screen = nxt
            return {"ok": True}
        return {"ok": True}


class ChromeExtensionTest(unittest.TestCase):
    ID = "cjpalhdlnbpafiamejdnhcphjbkeiagm"

    def setUp(self):
        self.patches = [
            mock.patch.object(mcp_ghost.time, "sleep", lambda s: None),
            mock.patch.object(mcp_ghost.subprocess, "run",
                              lambda *a, **k: mock.Mock(returncode=0, stdout=b"", stderr=b"")),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def run_with(self, chrome, args):
        with mock.patch.object(mcp_ghost, "daemon", chrome.daemon):
            return mcp_ghost.t_install_chrome_extension(args)

    def test_extension_id_parsing(self):
        url = "https://chromewebstore.google.com/detail/ublock-origin/%s?hl=en" % self.ID
        self.assertEqual(mcp_ghost.extension_id(url), self.ID)
        self.assertEqual(mcp_ghost.extension_id(self.ID), self.ID)
        self.assertIsNone(mcp_ghost.extension_id("ublock origin"))

    def test_store_install(self):
        store = ["uBlock Origin", "Add to Chrome"]
        dialog = ["Add \"uBlock Origin\"?", "Add extension", "Cancel"]
        done = ["uBlock Origin has been added to Chrome", "Remove from Chrome"]
        chrome = FakeChrome([store], {(tuple(store), "Add to Chrome"): dialog,
                                      (tuple(dialog), "Add extension"): done})
        out = self.run_with(chrome, {"source": "https://chromewebstore.google.com/detail/x/" + self.ID})
        self.assertEqual(out["status"], "installed")
        self.assertEqual(chrome.screen, done)

    def test_store_already_installed(self):
        chrome = FakeChrome([["uBlock Origin", "Remove from Chrome"]], {})
        self.assertEqual(self.run_with(chrome, {"source": self.ID})["status"], "already_installed")

    def test_store_blocked(self):
        chrome = FakeChrome([["uBlock Origin", "Blocked by admin"]], {})
        with self.assertRaises(mcp_ghost.ToolError):
            self.run_with(chrome, {"source": self.ID})

    def test_name_without_id_asks_to_search(self):
        with self.assertRaisesRegex(mcp_ghost.ToolError, "chromewebstore.google.com/search"):
            mcp_ghost.t_install_chrome_extension({"source": "ublock origin"})

    def test_unpacked_enables_dev_mode_and_loads(self):
        folder = tempfile.mkdtemp()
        with open(os.path.join(folder, "manifest.json"), "w") as f:
            json.dump({"manifest_version": 3, "name": "My Helper", "version": "1.0"}, f)
        ext_page = ["Extensions", "Developer mode"]
        dev_on = ["Extensions", "Developer mode", "Load unpacked"]
        picker = ["Select", "Cancel"]
        loaded = ["Extensions", "My Helper", "Load unpacked"]
        chrome = FakeChrome([ext_page], {})
        dev = chrome.items()[1]

        def daemon(req, timeout=0):
            if req["cmd"] == "click" and chrome.screen == ext_page:
                self.assertGreater(req["at"][0], dev["cx"] + dev["w"] / 2)  # clicked the toggle, right of label
                chrome.screen = dev_on
                return {"ok": True}
            if req["cmd"] == "click" and chrome.screen == dev_on:
                chrome.screen = picker
                return {"ok": True}
            if req["cmd"] == "key" and req["keys"] == "enter" and chrome.screen == picker:
                daemon.enters = getattr(daemon, "enters", 0) + 1
                if daemon.enters == 2:
                    chrome.screen = loaded
                return {"ok": True}
            return chrome.daemon(req, timeout)

        with mock.patch.object(mcp_ghost, "daemon", daemon):
            out = mcp_ghost.t_install_chrome_extension({"source": folder})
        self.assertEqual(out["status"], "loaded_unpacked")
        self.assertEqual(out["name"], "My Helper")
        typed = [r["text"] for r in chrome.log if r["cmd"] == "type"]
        self.assertIn("chrome://extensions", typed)
        self.assertIn(os.path.abspath(folder), typed)

    def test_unpacked_needs_manifest(self):
        with self.assertRaisesRegex(mcp_ghost.ToolError, "manifest.json"):
            mcp_ghost.t_install_chrome_extension({"source": tempfile.mkdtemp()})

    def test_always_risky(self):
        level, reasons = ac.assess("install_chrome_extension", {"source": self.ID})
        self.assertEqual(level, "risky")
        self.assertTrue(any("extension" in r for r in reasons))


class MemoryTest(unittest.TestCase):
    def setUp(self):
        import memory as mem
        self.mem = mem
        self.dir = tempfile.mkdtemp()
        self.store = mem.MemoryStore(self.dir)

    def test_remember_dedupe_forget(self):
        a = self.store.remember("User prefers Safari for banking", ["browser"])
        b = self.store.remember("user prefers safari for banking")
        self.assertTrue(b["duplicate"])
        self.assertEqual(len(self.store.recall()), 1)
        self.assertTrue(self.store.forget(a["id"]))
        self.assertEqual(self.store.recall(), [])

    def test_refuses_secrets(self):
        for secret in ("my password is hunter2", "key AIzaSyA1234567890abcdefghijklmnop",
                       "AQ.Ab8RN6IiQzj4kZk9hg1p76t6SFiK_DNphw", "otp: 123456"):
            with self.assertRaises(self.mem.MemoryStoreError, msg=secret):
                self.store.remember(secret)

    def test_recall_ranking(self):
        self.store.remember("Work email is in Outlook")
        self.store.remember("Favourite music app is Spotify")
        hits = self.store.recall("open my music")
        self.assertEqual(hits[0]["text"], "Favourite music app is Spotify")

    def test_turns_listeners_and_context(self):
        seen = []
        unsub = self.store.subscribe(seen.append)
        self.store.add_turn("gemini-live", "live-1", "user", "open spotify")
        self.store.add_turn("chat", "ses_1", "user", "check email <ghost-context>secret ctx</ghost-context>")
        unsub()
        self.store.add_turn("chat", "ses_1", "assistant", "Done")
        self.assertEqual(len(seen), 2)
        self.assertEqual(self.store.recent()[1]["text"], "check email")
        self.store.remember("User's name is Emil")
        ctx = self.store.context_text(exclude_session="ses_1")
        self.assertIn("User's name is Emil", ctx)
        self.assertIn("voice] User: open spotify", ctx)
        self.assertNotIn("check email", ctx)
        later = self.store.context_text(since=time.time() + 1, facts=False)
        self.assertEqual(later, "")

    def test_persistence_and_window(self):
        self.store.remember("Keep me")
        self.store.add_turn("chat", "s", "user", "hello")
        again = self.mem.MemoryStore(self.dir)
        self.assertEqual([f["text"] for f in again.recall()], ["Keep me"])
        self.assertEqual(again.recent()[0]["text"], "hello")
        old = self.mem.MemoryStore(self.dir, short_hours=0)
        self.assertEqual(old.recent(), [])

    def test_strip_context(self):
        txt = "do it\n\n<ghost-context>\nstuff\n</ghost-context>"
        self.assertEqual(self.mem.strip_context(txt).strip(), "do it")

    def test_memory_tools_are_not_desktop_actions(self):
        for tool in ("remember", "recall", "forget", "recent_conversation"):
            self.assertEqual(ac.assess(tool, {})[0], "safe")
            self.assertIn(tool, mcp_ghost.TOOLS_BY_NAME)


class MaxGateRulesTest(unittest.TestCase):
    def test_max_actions(self):
        self.assertEqual(ac.assess("terminal", {"command": "ls"})[0], "risky")
        self.assertEqual(ac.assess("close_app", {"app": "Pages"})[0], "risky")
        self.assertEqual(ac.assess("browser_upload_file", {"paths": ["/tmp/a.pdf"]})[0], "risky")
        self.assertEqual(ac.assess("browser_click", {"text": "Place order"})[0], "risky")
        self.assertEqual(ac.assess("browser_click", {"text": "Next page"})[0], "normal")
        self.assertEqual(ac.assess("browser_type", {"text": "q", "submit": True})[0], "risky")
        self.assertEqual(ac.assess("write_clipboard", {"text": "x"})[0], "normal")
        self.assertIn("terminal", ac.summarize("terminal", {"command": "ls -la"}))


class ScheduleLoopTest(unittest.TestCase):
    """'every 2 min open VS Code, wait 5 s, close it, for 1 hour'."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = rt.RoutineStore(os.path.join(self.dir, "r.json"), {"open_app", "wait", "quit_app"})
        self.calls = []
        self.runner = rt.RoutineRunner(self.store, lambda t, a, s: self.calls.append((t, a, s)) or {"ok": True},
                                       lambda: "", sleep=lambda s: None, settle=0)
        self.sched = rt.Scheduler(self.store, self.runner)
        self.t0 = 1_800_000_000.0
        with mock.patch.object(rt.time, "time", lambda: self.t0):
            self.r = self.store.save({"name": "vscode-loop", "trusted": True, "steps": [
                {"tool": "open_app", "args": {"app": "Visual Studio Code"}},
                {"tool": "wait", "args": {"seconds": 5}},
                {"tool": "quit_app", "args": {"app": "Visual Studio Code"}}],
                "schedule": {"type": "interval", "minutes": 2, "for_minutes": 60}})

    def tick(self, offset):
        fired = self.sched.tick(self.t0 + offset)
        for run in self.runner.recent():
            self.runner.wait(run["id"], 5)
        return fired

    def test_runs_every_two_minutes_for_an_hour_then_finishes(self):
        self.assertEqual(self.r["schedule"]["until"], self.t0 + 3600)
        fired = 0
        for second in range(0, 3700, 5):
            fired += len(self.tick(second))
        self.assertEqual(fired, 30)  # t=0,120,...,3480
        r = self.store.get("vscode-loop")
        self.assertTrue(r["schedule"]["finished"])
        self.assertEqual(r["scheduled_runs"], 30)
        self.assertEqual([c[0] for c in self.calls[:3]], ["open_app", "wait", "quit_app"])
        self.assertTrue(all(c[2] == "routine:vscode-loop" for c in self.calls))
        self.assertEqual(self.tick(3800), [])

    def test_max_runs_start_delay_and_stop(self):
        with mock.patch.object(rt.time, "time", lambda: self.t0):
            self.store.save(dict(self.r, schedule={"type": "interval", "minutes": 1, "max_runs": 2, "start_in_minutes": 3}))
        self.assertEqual(self.tick(60), [])          # not started yet
        self.assertEqual(self.tick(180), ["vscode-loop"])
        self.assertEqual(self.tick(240), ["vscode-loop"])
        self.assertEqual(self.tick(300), [])         # max_runs reached
        self.assertTrue(self.store.get("vscode-loop")["schedule"]["finished"])
        with mock.patch.object(rt.time, "time", lambda: self.t0):
            self.store.save(dict(self.r, schedule={"type": "interval", "minutes": 1}))
        self.assertTrue(self.sched.stop_schedule("vscode-loop"))
        self.assertEqual(self.tick(400), [])

    def test_describe(self):
        self.assertIn("every 2 min until", rt.describe_schedule(self.r["schedule"]))


class TrustedRoutineTest(unittest.TestCase):
    def test_trusted_routine_skips_prompt_but_pause_still_blocks(self):
        center = ac.ActionCenter(tempfile.mkdtemp(), approval_timeout=0.2,
                                 trusted=lambda src: src == "routine:vscode-loop")
        rec = center.begin("quit_app", {"app": "Visual Studio Code"}, "routine:vscode-loop")
        self.assertTrue(rec["allowed"])
        self.assertEqual(rec["decided_by"], "trusted routine")
        self.assertFalse(center.begin("quit_app", {"app": "Visual Studio Code"}, "opencode")["allowed"])
        center.set_mode("paused")
        self.assertFalse(center.begin("quit_app", {"app": "X"}, "routine:vscode-loop")["allowed"])

    def test_schedule_and_quit_are_risky(self):
        level, reasons = ac.assess("schedule_routine", {"name": "vscode-loop", "every_minutes": 2, "for_minutes": 60,
                                                        "steps": [{"tool": "open_app", "args": {"app": "VS Code"}}]})
        self.assertEqual(level, "risky")
        self.assertIn("every 2 min for 60 min", reasons[0])
        self.assertEqual(ac.assess("quit_app", {"app": "Music"})[0], "risky")
        self.assertEqual(ac.assess("stop_schedule", {"name": "x"})[0], "normal")


class QuitAndScheduleToolTest(unittest.TestCase):
    def test_quit_app_waits_until_closed(self):
        states = iter(["true", "true", "false"])

        def run(cmd, **kw):
            out = next(states) if "is running" in cmd[-1] else ""
            return mock.Mock(returncode=0, stdout=out.encode(), stderr=b"")
        with mock.patch.object(mcp_ghost.subprocess, "run", run), mock.patch.object(mcp_ghost.time, "sleep", lambda s: None):
            self.assertEqual(mcp_ghost.t_quit_app({"app": "Visual Studio Code"})["quit"], True)
        with self.assertRaises(mcp_ghost.ToolError):
            mcp_ghost.t_quit_app({"app": 'bad"name'})

    def test_schedule_tool_builds_trusted_interval_routine(self):
        got = {}

        class BE:
            def schedule(self, routine):
                got.update(routine)
                return {"routine": routine, "description": "every 2 min until 15:00"}
        with mock.patch.object(mcp_ghost, "BACKEND", BE()):
            out = mcp_ghost.t_schedule_routine({"name": "vscode-loop", "every_minutes": 2, "for_minutes": 60,
                                                "steps": [{"tool": "open_app", "args": {"app": "Visual Studio Code"}}]})
        self.assertEqual(got["schedule"], {"type": "interval", "minutes": 2, "for_minutes": 60})
        self.assertTrue(got["trusted"])
        self.assertEqual(out["schedule"], "every 2 min until 15:00")


class ClipboardCenterTest(unittest.TestCase):
    def setUp(self):
        import clipboard_center as cc
        self.cc = cc
        self.mac = {"text": ""}
        self.center = cc.ClipboardCenter(reader=lambda: self.mac["text"],
                                         writer=lambda t: self.mac.__setitem__("text", t))

    def test_set_records_history_and_writes_mac(self):
        e = self.center.set("hello phone", source="remote")
        self.assertEqual(self.mac["text"], "hello phone")
        self.assertEqual(self.center.list()[0]["source"], "remote")
        self.assertNotIn("digest", self.center.list()[0])
        self.center.set("second")
        self.center.set("hello phone")  # duplicate moves to top, not repeated
        self.assertEqual([h["text"] for h in self.center.list()], ["hello phone", "second"])
        self.assertTrue(self.center.delete(self.center.list()[1]["id"]))

    def test_mac_copies_are_picked_up_once(self):
        self.mac["text"] = "copied on mac"
        cur = self.center.current()
        self.center.current()
        self.assertEqual(cur["text"], "copied on mac")
        self.assertEqual(len(self.center.list()), 1)
        self.assertEqual(self.center.list()[0]["source"], "mac")

    def test_restore_sensitive_and_limits(self):
        e = self.center.set("password: hunter2")
        self.assertTrue(self.center.list()[0]["sensitive"])
        self.mac["text"] = "other"
        self.center.restore(e["id"])
        self.assertEqual(self.mac["text"], "password: hunter2")
        with self.assertRaises(ValueError):
            self.center.set("x" * (self.cc.MAX_TEXT + 1))
        with self.assertRaises(KeyError):
            self.center.restore("nope")
        for i in range(40):
            self.center.set("item %d" % i)
        self.assertEqual(len(self.center.list()), self.cc.MAX_HISTORY)
        self.center.clear()
        self.assertEqual(self.center.list(), [])


if __name__ == "__main__":
    unittest.main()
