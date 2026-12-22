"""Offline tests for MAX OS: no GPU, ports, Ollama, MLX or ghostd needed (fakes stand in)."""

import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ["MAXOS_HOME"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402

from maxos import agent, config, context, db as dbmod, ghost, providers, registry, system  # noqa: E402
from maxos.server import create_app  # noqa: E402

SPEC_TOOLS = """capture_screen capture_window capture_region get_screen_dimensions get_active_window
get_accessibility_tree detect_ui_elements extract_screen_text find_ui_element get_mouse_position
mouse_move mouse_hover mouse_click mouse_double_click mouse_right_click mouse_drag mouse_scroll
keyboard_type keyboard_press keyboard_shortcut open_application close_application switch_application
list_running_applications read_clipboard write_clipboard execute_terminal_command
browser_open browser_navigate browser_get_dom browser_get_accessibility_tree browser_screenshot
browser_find_element browser_click browser_hover browser_type browser_scroll browser_select
browser_upload_file browser_download_file browser_get_tabs browser_switch_tab browser_wait_for_element
browser_extract_content browser_go_back browser_go_forward
create_task update_task verify_action retry_action save_checkpoint restore_checkpoint pause_execution
resume_execution cancel_execution complete_task""".split()


def call(name, args, cid=None):
    return {"id": cid or "call_" + name, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


class ScriptedProvider:
    """Returns queued assistant messages; records requests."""

    name = "ollama"

    def __init__(self, script=None):
        self.script = list(script or [])
        self.requests = []

    def health(self):
        return {"ok": True}

    def models(self):
        return ["ollama:fake"]

    def unload(self, model=None):
        self.unloaded = model

    def chat(self, model, messages, tools=None, temperature=None, max_tokens=None, stream=False, extra=None):
        self.requests.append({"model": model, "messages": messages, "tools": tools, "extra": extra})
        msg = self.script.pop(0) if self.script else {"content": "ok"}
        if not stream:
            return providers.completion(model, msg.get("content"), msg.get("tool_calls"),
                                        {"prompt_tokens": 10, "completion_tokens": 5})

        def gen():
            cid = "c1"
            yield providers.chunk(model, cid, {"role": "assistant"})
            for word in (msg.get("content") or "").split(" "):
                yield providers.chunk(model, cid, {"content": word + " "})
            yield providers.chunk(model, cid, {}, "stop")
        return gen()


class FakeGhost:
    def __init__(self):
        self.calls = []
        self.pointer = {"x": 100.0, "y": 100.0}
        self.block = None

    def run_tool(self, name, args):
        if self.block:
            raise ghost.Blocked(self.block)
        self.calls.append((name, args))
        if name == "list_windows":
            return {"frontmost": "TextEdit", "windows": [{"app": "TextEdit", "title": "Untitled"}]}
        if name == "get_ocr":
            return [{"type": "text", "text": "OCR 1 item\n(10,10) (5x5) \"Saved\""}]
        if name in ("click", "move_pointer") and "x" in args:
            self.pointer = {"x": args["x"], "y": args["y"]}
        return {"ok": True}

    def status(self):
        return dict(self.pointer, frontmost="TextEdit")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db = dbmod.DB(os.path.join(self.tmp, "t.db"))
        self.fg = FakeGhost()
        self.patches = [
            mock.patch.object(ghost, "run_tool", self.fg.run_tool),
            mock.patch.object(ghost, "status", self.fg.status),
            mock.patch.object(ghost, "main_screen", lambda: (self.fg.status(), {"x": 0, "y": 0, "w": 1000, "h": 500})),
            mock.patch.object(agent.TaskContext, "observe", lambda self, force=False, width=None: "aW1n"),
            mock.patch.object(agent.TaskRunner, "_memory", lambda self, o: ""),
            mock.patch.object(system, "budget", lambda mem=None: {"context": 32768, "max_images": 3,
                                                                    "allow_large_models": True, "reason": "test"}),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def wait_status(self, tid, statuses, timeout=5):
        end = time.time() + timeout
        while time.time() < end:
            t = self.db.task(tid)
            if t and t["status"] in statuses:
                return t
            time.sleep(0.05)
        return self.db.task(tid)


class RegistryTest(Base):
    def test_all_spec_tools_registered_with_valid_schemas(self):
        self.assertEqual(sorted(registry.BY_NAME), sorted(SPEC_TOOLS))
        self.assertEqual(len(registry.openai_tools()), len(SPEC_TOOLS))

    def test_validation(self):
        with self.assertRaisesRegex(registry.ToolFailed, "unknown tool"):
            registry.validate("rm_everything", {})
        with self.assertRaisesRegex(registry.ToolFailed, "required"):
            registry.validate("mouse_drag", {"from_x": 1})
        with self.assertRaisesRegex(registry.ToolFailed, "Additional properties"):
            registry.validate("keyboard_press", {"key": "enter", "evil": 1})
        with self.assertRaisesRegex(registry.ToolFailed, "not valid JSON"):
            registry.validate("keyboard_press", "{oops")
        self.assertEqual(registry.validate("keyboard_press", '{"key": "enter"}'), {"key": "enter"})

    def test_normalised_coordinates(self):
        registry.execute("mouse_click", {"nx": 500, "ny": 1000})
        self.assertEqual(self.fg.calls[-1], ("click", {"x": 500.0, "y": 500.0}))

    def test_task_tools_need_agent_context(self):
        with self.assertRaisesRegex(registry.ToolFailed, "only available inside"):
            registry.execute("complete_task", {"summary": "x", "evidence": "seen it"})

    def test_terminal_goes_through_gate(self):
        seen = {}

        def guarded(name, args, fn):
            seen["gate"] = name
            return fn()
        with mock.patch.object(ghost, "guarded", guarded):
            out = registry.execute("execute_terminal_command", {"command": "echo hi; exit 3"})
        self.assertEqual(seen["gate"], "terminal")
        self.assertEqual(out["exit_code"], 3)
        self.assertEqual(out["stdout"].strip(), "hi")

    def test_terminal_killed_by_emergency_stop(self):
        flips = {"n": 0}

        def stopped():
            flips["n"] += 1
            return "ui" if flips["n"] > 1 else None
        t0 = time.time()
        with mock.patch.object(ghost, "guarded", lambda name, args, fn: fn()), \
                mock.patch.object(ghost, "stopped", stopped):
            with self.assertRaises(ghost.Halted):
                registry.execute("execute_terminal_command", {"command": "sleep 30", "timeout": 60})
        self.assertLess(time.time() - t0, 5)


class ProviderTest(unittest.TestCase):
    def test_parse_tool_calls(self):
        text = 'Sure.<think>hmm</think> <tool_call>{"name": "mouse_click", "arguments": {"x": 1, "y": 2}}</tool_call>'
        content, calls = providers.parse_tool_calls(text)
        self.assertEqual(content, "Sure.")
        self.assertEqual(calls[0]["function"]["name"], "mouse_click")
        self.assertEqual(json.loads(calls[0]["function"]["arguments"]), {"x": 1, "y": 2})

    def test_mlx_stream_holds_back_tool_markup(self):
        p = providers.MLXProvider()
        p.model = p.processor = object()
        pieces = ["Opening ", "it", "<tool_", 'call>{"name": "open_application", "arguments": {"app": "Notes"}}', "</tool_call>"]
        chunks = list(p._stream("m", lambda *a, **k: iter(pieces), "prompt", {}))
        text = "".join(c["choices"][0]["delta"].get("content", "") for c in chunks)
        self.assertNotIn("<tool", text)
        self.assertEqual(text.strip(), "Opening it")
        calls = [c for c in chunks if c["choices"][0]["delta"].get("tool_calls")]
        self.assertEqual(calls[0]["choices"][0]["delta"]["tool_calls"][0]["function"]["name"], "open_application")
        self.assertEqual(chunks[-1]["choices"][0]["finish_reason"], "tool_calls")

    def test_mlx_convert_images_and_tools(self):
        tmp = tempfile.mkdtemp()
        msgs = [{"role": "user", "content": [{"type": "text", "text": "look"},
                                             {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}}]},
                {"role": "assistant", "content": None, "tool_calls": [call("capture_screen", {})]},
                {"role": "tool", "content": '{"ok": true}', "tool_call_id": "x"}]
        hf, images = providers.MLXProvider._convert(msgs, tmp)
        self.assertEqual(len(images), 1)
        self.assertEqual(hf[0]["content"][1], {"type": "image"})
        self.assertEqual(hf[1]["tool_calls"][0]["function"]["arguments"], {})

    def test_router_aliases_and_switch(self):
        r = providers.Router(ollama=ScriptedProvider(), mlx=providers.MLXProvider())
        prov, model = r.resolve("max-computer-use-1")
        self.assertEqual(model, "qwen3-vl:30b-a3b-instruct")
        self.assertIs(r.resolve("mlx:qwen3-vl-8b")[0], r.mlx)
        self.assertEqual(r.switch("max-fast"), "ollama:qwen3-vl:8b-instruct")
        self.assertEqual(r.ollama.unloaded, "qwen3-vl:30b-a3b-instruct")


class ContextTest(unittest.TestCase):
    def img(self, tag):
        return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + tag}}

    def test_prune_keeps_newest_images_and_dedupes(self):
        msgs = [{"role": "user", "content": [self.img("A")]}, {"role": "user", "content": [self.img("B")]},
                {"role": "user", "content": [self.img("B")]}, {"role": "user", "content": [self.img("C")]}]
        out = context.prune_images(msgs, keep=2)
        kinds = [m["content"][0].get("type") for m in out]
        self.assertEqual(kinds, ["text", "text", "image_url", "image_url"])

    def test_fit_keeps_objective_and_tool_pairs(self):
        msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "objective"}]
        for i in range(40):
            msgs.append({"role": "assistant", "content": "x" * 400, "tool_calls": [call("mouse_click", {"x": i, "y": 1}, "c%d" % i)]})
            msgs.append({"role": "tool", "tool_call_id": "c%d" % i, "content": "y" * 400})
        out = context.fit(msgs, 2000, summarize=lambda d: "did %d things" % len(d))
        self.assertEqual(out[1]["content"], "objective")
        self.assertIn("[Summary of earlier progress]", out[2]["content"])
        self.assertNotEqual(out[3]["role"], "tool")
        self.assertLessEqual(context.estimate_tokens(out), 2000)


class DBTest(unittest.TestCase):
    def setUp(self):
        self.db = dbmod.DB(os.path.join(tempfile.mkdtemp(), "t.db"))

    def test_knowledge_search_and_secret_scrub(self):
        self.db.add_knowledge("failure", "mouse_click@Safari", "click on Login missed; use find_ui_element first")
        self.db.add_knowledge("preference", "browser", "User banks in Safari. password: hunter2")
        hits = self.db.search_knowledge("Safari login")
        self.assertTrue(hits)
        self.assertFalse(any("hunter2" in h["text"] for h in hits))
        with self.assertRaises(ValueError):
            self.db.add_knowledge("nonsense", "k", "t")

    def test_tasks_checkpoints_and_similarity(self):
        tid = self.db.create_task("Export March sales report from Numbers", "m")
        self.db.update_task(tid, status="completed", result="Exported to Desktop")
        self.db.save_checkpoint(tid, "before-export", [{"role": "user", "content": "x"}], [])
        self.assertEqual(self.db.checkpoint(tid, "before-export")["messages"][0]["content"], "x")
        self.assertEqual(self.db.similar_tasks("sales report")[0]["id"], tid)


class AgentTest(Base):
    def run_task(self, script, objective="Type hello in TextEdit"):
        prov = ScriptedProvider(script)
        runner = agent.TaskRunner(self.db, providers.Router(ollama=prov, mlx=providers.MLXProvider()))
        tid = runner.start(objective)
        return runner, prov, tid

    def test_completes_with_verification_and_learns_workflow(self):
        runner, prov, tid = self.run_task([
            {"tool_calls": [call("create_task", {"steps": ["focus TextEdit", "type", "verify"]})]},
            {"tool_calls": [call("switch_application", {"app": "TextEdit"}), call("keyboard_type", {"text": "hello"})]},
            {"tool_calls": [call("verify_action", {"expect_text": "Saved"})]},
            {"tool_calls": [call("complete_task", {"summary": "Typed hello", "evidence": "OCR shows Saved"})]},
        ])
        t = self.wait_status(tid, {"completed", "failed"})
        self.assertEqual(t["status"], "completed", t)
        self.assertIn("OCR shows Saved", t["result"])
        self.assertEqual(len(t["steps"]), 3)
        events = self.db.events(tid)
        typed = [e for e in events if e["kind"] == "tool" and e["data"]["tool"] == "keyboard_type"][0]
        self.assertEqual(typed["data"]["args"]["text"], "[typed 5 chars]")
        verify = [e for e in events if e["kind"] == "tool" and e["data"]["tool"] == "verify_action"][0]
        self.assertTrue(verify["data"]["result"]["verified"])
        self.assertTrue(self.db.search_knowledge("TextEdit hello", kinds=["workflow"]))
        # screenshots go into user messages (Ollama tool messages can't carry images)
        last_req = prov.requests[-1]["messages"]
        self.assertTrue(any(m["role"] == "user" and isinstance(m["content"], list) and
                            any(p.get("type") == "image_url" for p in m["content"]) for m in last_req[2:]))

    def test_invalid_args_are_reported_back_to_model(self):
        runner, prov, tid = self.run_task([
            {"tool_calls": [call("mouse_drag", {"from_x": 1})]},
            {"tool_calls": [call("cancel_execution", {"reason": "cannot"})]},
        ])
        t = self.wait_status(tid, {"cancelled", "failed", "completed"})
        self.assertEqual(t["status"], "cancelled")
        tool_msgs = [m for m in prov.requests[1]["messages"] if m["role"] == "tool"]
        self.assertIn("invalid arguments", tool_msgs[0]["content"])

    def test_gate_pause_pauses_task_and_cancel_stops_it(self):
        self.fg.block = "Ghost is paused. Resume it in Activity to allow actions."
        runner, prov, tid = self.run_task([{"tool_calls": [call("mouse_click", {"x": 5, "y": 5})]}])
        t = self.wait_status(tid, {"paused"})
        self.assertEqual(t["status"], "paused")
        runner.cancel(tid)
        t = self.wait_status(tid, {"cancelled"})
        self.assertEqual(t["status"], "cancelled")

    def test_user_takeover_pauses(self):
        runner, prov, tid = self.run_task([
            {"tool_calls": [call("mouse_click", {"x": 10, "y": 10})]},
            {"tool_calls": [call("mouse_click", {"x": 20, "y": 20})]},
        ])
        time.sleep(0.3)
        self.fg.pointer = {"x": 900.0, "y": 400.0}  # user grabs the mouse
        t = self.wait_status(tid, {"paused"})
        self.assertEqual(t["status"], "paused")
        self.assertIn("took over", t["error"])
        runner.cancel(tid)

    def test_resume_after_restart(self):
        tid = self.db.create_task("Open Notes", "max-computer-use-1")
        self.db.update_task(tid, status="running", messages=[{"role": "system", "content": "s"},
                                                            {"role": "user", "content": "Objective: Open Notes"}])
        prov = ScriptedProvider([{"tool_calls": [call("complete_task", {"summary": "Notes open", "evidence": "window"})]}])
        runner = agent.TaskRunner(self.db, providers.Router(ollama=prov, mlx=providers.MLXProvider()))
        runner.resume_interrupted()
        t = self.wait_status(tid, {"completed"})
        self.assertEqual(t["status"], "completed")
        self.assertTrue(any("resumed after an interruption" in str(m.get("content")) for m in prov.requests[0]["messages"]))


class APITest(Base):
    def setUp(self):
        super().setUp()
        self.prov = ScriptedProvider()
        self.app = create_app(providers.Router(ollama=self.prov, mlx=providers.MLXProvider()), self.db,
                              start_background=False)
        self.c = TestClient(self.app)

    def test_stop_all_kills_terminal_commands(self):
        import threading
        from maxos import procs
        out = {}
        th = threading.Thread(target=lambda: out.update(procs.run_shell("sleep 30", timeout=60, owner="tx")))
        th.start()
        for _ in range(150):
            if procs.running():
                break
            time.sleep(0.02)
        r = self.c.post("/v1/agent/stop-all").json()
        th.join(5)
        self.assertTrue(r["ok"])
        self.assertEqual(r["terminal_commands"], ["sleep 30"])
        self.assertTrue(out.get("stopped"))

    def test_health_models_tools_metrics(self):
        self.assertIn("service", self.c.get("/health").json())
        ids = [m["id"] for m in self.c.get("/v1/models").json()["data"]]
        self.assertIn("max-computer-use-1", ids)
        self.assertEqual(len(self.c.get("/v1/tools").json()["data"]), len(SPEC_TOOLS))
        with mock.patch.object(system, "snapshot", lambda: {"memory": {"pressure": "normal"}}):
            m = self.c.get("/v1/system/metrics").json()
        self.assertIn("budget", m)

    def test_chat_passthrough_with_tools_and_images(self):
        self.prov.script = [{"tool_calls": [call("mouse_click", {"x": 1, "y": 2})]}]
        r = self.c.post("/v1/chat/completions", headers={"x-conversation-id": "conv1"}, json={
            "model": "max-computer-use-1", "tools": registry.openai_tools(["act"]),
            "messages": [{"role": "user", "content": [{"type": "text", "text": "click it"},
                                                      {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAA"}}]}]})
        body = r.json()
        self.assertEqual(body["model"], "max-computer-use-1")
        self.assertEqual(body["choices"][0]["finish_reason"], "tool_calls")
        self.assertEqual(self.prov.requests[0]["model"], "qwen3-vl:30b-a3b-instruct")
        self.assertEqual(len(self.db.conversation("conv1")), 2)

    def test_streaming(self):
        self.prov.script = [{"content": "hello there"}]
        r = self.c.post("/v1/chat/completions", json={"model": "max-computer-use-1", "stream": True,
                                                      "messages": [{"role": "user", "content": "hi"}]})
        lines = [l for l in r.text.splitlines() if l.startswith("data:")]
        self.assertEqual(lines[-1], "data: [DONE]")
        text = "".join(json.loads(l[5:])["choices"][0]["delta"].get("content", "") for l in lines[:-1])
        self.assertEqual(text.strip(), "hello there")
        self.assertEqual(self.prov.requests[0]["extra"]["num_ctx"], 32768)

    def test_extended_context_rejected_when_not_allowed(self):
        with mock.patch.object(system, "budget", lambda mem=None: {"context": 32768, "max_images": 3,
                                                                    "allow_large_models": False, "reason": "test"}):
            r = self.c.post("/v1/chat/completions", json={"model": "max-computer-use-1", "stream": True,
                                                          "max_context": 131072,
                                                          "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.prov.requests, [])

    def test_agent_task_endpoints(self):
        self.prov.script = [{"tool_calls": [call("complete_task", {"summary": "done", "evidence": "verified"})]}]
        tid = self.c.post("/v1/agent/tasks", json={"objective": "say done"}).json()["id"]
        t = self.wait_status(tid, {"completed"})
        self.assertEqual(t["status"], "completed")
        got = self.c.get("/v1/agent/tasks/" + tid).json()
        self.assertTrue(got["events"])
        self.assertEqual(self.c.post("/v1/agent/tasks/%s/cancel" % tid).status_code, 200)
        self.assertEqual(self.c.get("/v1/agent/tasks/nope").status_code, 404)
        self.assertEqual(self.c.post("/v1/agent/tasks", json={}).status_code, 400)

    def test_test_form_page(self):
        self.assertIn("Submit form", self.c.get("/test/form").text)


class BudgetTest(unittest.TestCase):
    def test_budget_reacts_to_pressure(self):
        real = system.budget.__wrapped__ if hasattr(system.budget, "__wrapped__") else system.budget
        self.assertEqual(real({"pressure": "normal", "available_gb": 20, "swap_used_mb": 0})["context"], config.CONTEXT)
        self.assertEqual(real({"pressure": "warning", "available_gb": 20, "swap_used_mb": 0})["context"], 16384)
        self.assertFalse(real({"pressure": "critical", "available_gb": 1})["allow_large_models"])
        self.assertEqual(real({"pressure": "normal", "available_gb": 20, "swap_used_mb": 4096})["max_images"], 1)


class OllamaNativeTest(unittest.TestCase):
    def test_to_native_converts_images_and_tool_calls(self):
        msgs = [{"role": "user", "content": [{"type": "text", "text": "see"},
                                             {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}]},
                {"role": "assistant", "content": "", "tool_calls": [call("mouse_click", {"x": 1, "y": 2})]},
                {"role": "tool", "name": "mouse_click", "tool_call_id": "c", "content": "{}"}]
        out = providers.OllamaProvider.to_native(msgs)
        self.assertEqual(out[0], {"role": "user", "content": "see", "images": ["QUJD"]})
        self.assertEqual(out[1]["tool_calls"][0]["function"]["arguments"], {"x": 1, "y": 2})
        self.assertEqual(out[2]["tool_name"], "mouse_click")

    def test_large_context_uses_native_endpoint(self):
        prov = providers.OllamaProvider(base="http://ollama.test")
        sent = {}

        def post(url, json=None, **kw):
            sent["url"], sent["body"] = url, json
            return mock.Mock(status_code=200, json=lambda: {"message": {"content": "COPPERTIDE"},
                                                            "prompt_eval_count": 60000, "eval_count": 3})
        prov.client.post = post
        out = prov.chat("m", [{"role": "user", "content": "x"}], extra={"num_ctx": 65536})
        self.assertTrue(sent["url"].endswith("/api/chat"))
        self.assertEqual(sent["body"]["options"]["num_ctx"], 65536)
        self.assertEqual(out["choices"][0]["message"]["content"], "COPPERTIDE")
        self.assertEqual(out["usage"]["prompt_tokens"], 60000)

    def test_stream_with_num_ctx_uses_native_endpoint(self):
        prov = providers.OllamaProvider(base="http://ollama.test")
        lines = [
            json.dumps({"message": {"role": "assistant", "content": "hel"}, "done": False}),
            json.dumps({"message": {"role": "assistant", "content": "lo",
                                    "tool_calls": [{"function": {"name": "mouse_click", "arguments": {"x": 1}}}]},
                        "done": True, "prompt_eval_count": 100, "eval_count": 2}),
        ]
        sent = {}

        class Resp:
            status_code = 200

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def iter_lines(self):
                return iter(lines)

            def read(self):
                return b""

        def stream(method, url, json=None, **kw):
            sent["url"], sent["body"] = url, json
            return Resp()
        prov.client.stream = stream
        msgs = [{"role": "user", "content": [{"type": "image_url",
                                              "image_url": {"url": "data:image/png;base64,QUJD"}}]}]
        chunks = list(prov.chat("m", msgs, tools=[{"type": "function", "function": {"name": "mouse_click"}}],
                                stream=True, extra={"num_ctx": 65536}))
        self.assertTrue(sent["url"].endswith("/api/chat"))
        self.assertTrue(sent["body"]["stream"])
        self.assertEqual(sent["body"]["options"]["num_ctx"], 65536)
        self.assertEqual(sent["body"]["messages"][0]["images"], ["QUJD"])
        self.assertEqual("".join(c["choices"][0]["delta"].get("content") or "" for c in chunks), "hello")
        calls = [c["choices"][0]["delta"]["tool_calls"] for c in chunks
                 if c["choices"][0]["delta"].get("tool_calls")]
        self.assertEqual(calls[0][0]["function"]["name"], "mouse_click")
        self.assertEqual(json.loads(calls[0][0]["function"]["arguments"]), {"x": 1})
        self.assertEqual(chunks[-1]["choices"][0]["finish_reason"], "tool_calls")
        self.assertEqual(chunks[-1]["usage"]["prompt_tokens"], 100)


class ContextBudgetTest(unittest.TestCase):
    def test_fit_accounts_for_tools_and_reserve(self):
        msgs = [{"role": "system", "content": "S" * 100}, {"role": "user", "content": "objective"}]
        for _ in range(40):
            msgs.append({"role": "assistant", "content": "x" * 2000})
            msgs.append({"role": "user", "content": "y" * 2000})
        tools = [{"type": "function", "function": {"name": "t", "description": "d" * 7000, "parameters": {}}}]
        out = context.fit(msgs, 16000, tools=tools, reserve=512)
        self.assertLess(len(out), len(msgs))
        self.assertLessEqual(context.estimate_tokens(out, tools) + 512, 16000)

    def test_fit_still_trims_without_tools(self):
        msgs = [{"role": "system", "content": "S"}, {"role": "user", "content": "objective"}]
        for _ in range(40):
            msgs.append({"role": "user", "content": "y" * 2000})
        self.assertLessEqual(context.estimate_tokens(context.fit(msgs, 8000)), 8000)


if __name__ == "__main__":
    unittest.main()
