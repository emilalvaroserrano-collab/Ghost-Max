"""Offline regression tests for desktop focus binding and stale-coordinate refusal."""
import unittest
import mcp_ghost


class FocusGuardTest(unittest.TestCase):
    def setUp(self):
        self.saved_daemon = mcp_ghost.daemon
        self.saved_obs = dict(mcp_ghost.FOCUS_OBS)
        mcp_ghost.FOCUS_OBS.update(app="", window="", at=0.0)
        self.state = {"frontmost": "Calculator"}
        self.calls = []

        def daemon(req, timeout=180):
            self.calls.append(dict(req))
            if req.get("cmd") == "status":
                return {"ok": True, "frontmost": self.state["frontmost"], "x": 0, "y": 0,
                        "screens": [{"x": 0, "y": 0, "w": 1728, "h": 1117, "main": True}]}
            if req.get("cmd") == "click":
                return {"ok": True, "x": req["at"][0], "y": req["at"][1]}
            if req.get("cmd") in ("clicktext", "move", "drag", "scroll", "key"):
                return {"ok": True, "text": req.get("text", "")}
            return {"ok": True}
        mcp_ghost.daemon = daemon

    def tearDown(self):
        mcp_ghost.daemon = self.saved_daemon
        mcp_ghost.FOCUS_OBS.clear()
        mcp_ghost.FOCUS_OBS.update(self.saved_obs)

    def test_click_refused_when_focus_changed_after_observation(self):
        mcp_ghost.t_computer_status({})
        self.assertEqual(mcp_ghost.FOCUS_OBS["app"], "Calculator")
        self.state["frontmost"] = "TextEdit"
        with self.assertRaises(mcp_ghost.ToolError) as cm:
            mcp_ghost.t_click({"x": 10, "y": 10})
        self.assertIn("focus changed from Calculator to TextEdit", str(cm.exception))
        self.assertFalse(any(c.get("cmd") == "click" for c in self.calls),
                         "click must not be posted after focus changed")

    def test_click_with_expected_app_and_window_passes_binding(self):
        self.state["frontmost"] = "Calculator"
        mcp_ghost.t_click({"x": 10, "y": 10, "app": "Calculator", "window": "Calculator"})
        clicks = [c for c in self.calls if c.get("cmd") == "click"]
        self.assertEqual(len(clicks), 1)
        self.assertEqual(clicks[0].get("expect_app"), "Calculator")
        self.assertEqual(clicks[0].get("expect_window"), "Calculator")
        self.assertEqual(self.calls[0].get("cmd"), "status")

    def test_click_text_and_scroll_also_check_focus(self):
        mcp_ghost.t_computer_status({})
        self.state["frontmost"] = "Safari"
        for fn, args in ((mcp_ghost.t_click_text, {"text": "Open"}),
                         (mcp_ghost.t_scroll, {"dy": 100})):
            with self.assertRaises(mcp_ghost.ToolError) as cm:
                fn(args)
            self.assertIn("focus changed", str(cm.exception))
        self.assertFalse(any(c.get("cmd") in ("clicktext", "scroll") for c in self.calls))

    def test_type_and_key_pass_expected_window(self):
        self.state["frontmost"] = "TextEdit"
        mcp_ghost.t_type_text({"text": "hello", "app": "TextEdit", "window": "Untitled"})
        mcp_ghost.t_press_key({"keys": "enter", "app": "TextEdit", "window": "Untitled"})
        types = [c for c in self.calls if c.get("cmd") == "type"]
        keys = [c for c in self.calls if c.get("cmd") == "key"]
        self.assertEqual(types[0].get("expect_app"), "TextEdit")
        self.assertEqual(types[0].get("expect_window"), "Untitled")
        self.assertEqual(keys[0].get("expect_window"), "Untitled")
