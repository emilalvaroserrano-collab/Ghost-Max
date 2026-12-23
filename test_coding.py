"""Offline tests for the structured OpenCode coding worker and voice tool wiring."""
import json
import os
import tempfile
import time
import unittest
from types import SimpleNamespace

TMP = tempfile.mkdtemp(prefix="ghost-coding-")
os.environ.setdefault("GHOST_DATA_DIR", TMP)
os.environ.setdefault("GHOST_DESKTOP_LOCK", os.path.join(TMP, "desktop.lock"))

import server
import mcp_ghost
import gemini_live as live


def wait_until(pred, timeout=4.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


class FakeOC:
    def __init__(self):
        self.calls = []
        self.messages = []
        self.ready = False
        self.interrupted = []
        self.prompted = []

    def __call__(self, method, path, body=None, timeout=120, raw=False):
        self.calls.append((method, path, body))
        if method == "POST" and path == "/api/session":
            return {"data": {"id": "ses_test"}}
        if method == "POST" and path.endswith("/prompt"):
            self.prompted.append((path, body))
            self.ready = True
            return {"data": {"id": "m-user"}}
        if method == "POST" and path.endswith("/interrupt"):
            self.interrupted.append(path)
            return {"data": {}}
        return {}


class FakeActions:
    def __init__(self, allowed=True):
        self.allowed = allowed
        self.begins = []
        self.ends = []

    def begin(self, tool, args, source="agent"):
        self.begins.append((tool, args, source))
        if self.allowed:
            return {"id": "a1", "allowed": True}
        return {"id": "a1", "allowed": False, "error": "Not approved (denied)."}

    def end(self, action_id, ok=True, error=None, result=None, timing=None):
        self.ends.append((action_id, ok, error, result))


class CodingWorkerTest(unittest.TestCase):
    def make_worker(self, oc, get_messages, actions=None, poll_s=0.02, timeout_s=5):
        return server.CodingWorker(hub=None, actions=actions, oc_request_fn=oc, poll_s=poll_s,
                                   timeout_s=timeout_s, get_messages=get_messages,
                                   allowed_workspace=server.CODING_WORKSPACE)

    def test_workspace_must_be_ghost_max_only(self):
        oc = FakeOC()
        w = self.make_worker(oc, lambda sid: [])
        for bad in ("/tmp", os.path.expanduser("~/.ghostpointer/agent"), "", os.path.expanduser("~/workstation/max-os")):
            with self.assertRaises(server.CodingError):
                w.submit(workspace=bad, objective="lookup")
        self.assertEqual(oc.calls, [])

    def test_read_only_job_returns_real_result_and_progress(self):
        oc = FakeOC()
        msgs = [
            {"id": "a1", "type": "assistant", "content": [
                {"type": "tool", "name": "read", "state": {"status": "completed"}},
                {"type": "text", "text": "The stopped-agent guard is _stopped_error; run_tool calls it."}]},
            {"id": "i1", "type": "idle", "outcome": "succeeded"},
        ]
        w = self.make_worker(oc, lambda sid: msgs if oc.ready else [])
        t = w.submit(workspace=server.CODING_WORKSPACE,
                     objective="Read-only lookup of the stopped-agent guard in mcp_ghost.py")
        self.assertTrue(t["ok"])
        self.assertTrue(t["task_id"].startswith("c"))
        self.assertEqual(t["session_id"], "ses_test")
        self.assertTrue(wait_until(lambda: w.status(t["task_id"])["task"]["status"] == "completed"))
        st = w.status(t["task_id"])["task"]
        self.assertIn("_stopped_error", st["result"])
        self.assertIn("run_tool", st["result"])
        self.assertTrue(st["progress"])
        self.assertIsNotNone(st["elapsed_s"])
        self.assertIsNotNone(st["first_progress_s"])
        self.assertEqual(st["error"], None)
        prompt = oc.prompted[0][1]["text"]
        self.assertIn("Do not create, edit, delete or move any files", prompt)
        self.assertIn("Ghost-Max", prompt)

    def test_edit_mode_requires_approval(self):
        oc = FakeOC()
        w = self.make_worker(oc, lambda sid: [], actions=FakeActions(allowed=False))
        with self.assertRaises(server.CodingError):
            w.submit(workspace=server.CODING_WORKSPACE, objective="Edit mcp_ghost.py", mode="edit")
        self.assertEqual(oc.calls, [])
        actions = FakeActions(allowed=True)
        msgs = [{"id": "i1", "type": "idle", "outcome": "succeeded"}]
        w2 = self.make_worker(oc, lambda sid: msgs if oc.ready else [], actions=actions)
        t = w2.submit(workspace=server.CODING_WORKSPACE, objective="Edit mcp_ghost.py", mode="edit")
        self.assertEqual(actions.begins[0][0], "delegate_coding_edit")
        self.assertTrue(wait_until(lambda: w2.status(t["task_id"])["task"]["status"] == "completed"))
        self.assertTrue(actions.ends)
        self.assertTrue(actions.ends[0][1])

    def test_cancel_interrupts_and_marks_cancelled(self):
        oc = FakeOC()
        w = self.make_worker(oc, lambda sid: [])
        t = w.submit(workspace=server.CODING_WORKSPACE, objective="long job")
        res = w.cancel(t["task_id"])
        self.assertEqual(res["cancelled"][0]["task_id"], t["task_id"])
        self.assertEqual(w.status(t["task_id"])["task"]["status"], "cancelled")
        self.assertTrue(any(p.endswith("/interrupt") for p in oc.interrupted))
        time.sleep(0.05)
        self.assertEqual(w.status(t["task_id"])["task"]["status"], "cancelled")

    def test_voice_tool_schemas_include_delegate_coding(self):
        schemas = live.tool_schemas()
        self.assertIn("delegate_coding", schemas)
        self.assertIn("coding_status", schemas)
        self.assertIn("coding_cancel", schemas)
        self.assertIn("delegate_coding", mcp_ghost.TOOLS_BY_NAME)
        decls = live.config(minimal=True).tools[1].function_declarations
        self.assertIn("delegate_coding", [d.name for d in decls])

    def test_gemini_invoke_routes_to_coding_worker(self):
        class FakeWorker:
            def __init__(self):
                self.calls = []
            def submit(self, **kw):
                self.calls.append(("submit", kw))
                return {"ok": True, "task_id": "c9", "session_id": "ses9"}
        fw = FakeWorker()
        old = live.CODING_WORKER
        live.CODING_WORKER = fw
        try:
            out = live.invoke(SimpleNamespace(name="delegate_coding", args={
                "workspace": server.CODING_WORKSPACE, "objective": "lookup", "mode": "read-only"}))
        finally:
            live.CODING_WORKER = old
        self.assertIn("c9", out[0]["text"])
        self.assertEqual(fw.calls[0][0], "submit")
        self.assertEqual(fw.calls[0][1]["source"], "gemini-live")


if __name__ == "__main__":
    unittest.main()
