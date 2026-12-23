"""Offline regression tests for strict voice turn gating, echo handling, stop-listening and
spoken cancellation distinction. No microphone, desktop or Google account."""
import asyncio
import json
import unittest
from unittest.mock import patch
import websockets
import gemini_live as live


class FakeTasks:
    def __init__(self, taking=False):
        self.taking = taking
        self.submits = []
        self.cancelled = []
        self.cancel_owner_calls = []
        self.paused = []

    def subscribe(self, fn):
        return lambda: None
    def taking_control(self):
        return self.taking
    def busy(self):
        return self.taking
    def wait_idle(self, timeout):
        return True
    def recent_summary(self):
        return ""
    def submit(self, title, steps, source="voice", owner=None):
        self.submits.append((title, steps))
        return {"id": "t1", "title": title, "status": "queued", "step": 0, "total": len(steps)}
    def cancel(self, ref="all", reason="cancelled"):
        self.cancelled.append((ref, reason))
        return [{"id": "t1", "status": "cancelled"}]
    def cancel_owner(self, owner, reason="session ended"):
        self.cancel_owner_calls.append((owner, reason))
        return []
    def pause_owner(self, owner, reason="paused"):
        self.paused.append((owner, reason))
        return []
    def resume_owner(self, owner):
        return []
    def status(self, ref=None):
        return []


class FakeSafety:
    def __init__(self):
        self.stops = []
    def subscribe(self, fn):
        return lambda: None
    def stopped(self):
        return False
    def blocked_error(self):
        return "Max is stopped."
    def stop(self, **kw):
        self.stops.append(kw)
        return {"stopped": True}


class GateLogicTest(unittest.TestCase):
    def test_exact_unrelated_phrase_is_skipped_even_when_active(self):
        accept, reason = live.classify_addressed("Mami, baba kayo", active=True)
        self.assertFalse(accept, reason)
        self.assertEqual(reason, "other_addressee")
        self.assertFalse(live.classify_addressed("baba kayo", active=True)[0])
        self.assertFalse(live.classify_addressed("Mami, baba kayo!", active=True)[0])

    def test_direct_max_and_active_followup(self):
        self.assertTrue(live.classify_addressed("Max, anong oras na?")[0])
        self.assertTrue(live.classify_addressed("Hey Max, open Notes")[0])
        self.assertFalse(live.classify_addressed("Max is busy", active=True)[0])
        self.assertTrue(live.classify_addressed("also open Notes after that", active=True)[0])
        self.assertFalse(live.classify_addressed("anong oras na?", active=True)[0])
        self.assertTrue(live.classify_addressed("yes", active=True,
                                                last_assistant="Should I continue?")[0])
        self.assertFalse(live.classify_addressed("yes", active=True, last_assistant="Done.")[0])

    def test_other_assistant_skipped(self):
        accept, reason = live.classify_addressed("Ambo, anong oras na?", active=True)
        self.assertFalse(accept)
        self.assertEqual(reason, "other_addressee")

    def test_tagalog_quiet_commands(self):
        for phrase in ("Max, huwag ka munang sumagot", "Max, wag ka munang sumagot",
                       "Max, tahimik ka muna", "Max, manahimik ka", "Max, huwag kang magsalita",
                       "Max, patayin mo ang mic"):
            self.assertTrue(live.voice_stop_listening_requested(phrase), phrase)
        self.assertFalse(live.voice_stop_listening_requested("Max, anong oras na?"))

    def test_echo_detection(self):
        recent = "Also open Notes now."
        self.assertTrue(live.looks_like_echo("Also open Notes now", recent, playing=True))
        self.assertTrue(live.looks_like_echo("also open notes", recent, playing=False))
        self.assertFalse(live.looks_like_echo("Max, open Notes", recent, playing=True))
        self.assertFalse(live.looks_like_echo("ano yun", "Ito ay 3 PM.", playing=False))


class RelayGateTest(unittest.IsolatedAsyncioTestCase):
    async def run_bridge(self, script, browser_steps, tasks=None, safety=None):
        seen = []
        tasks = tasks or FakeTasks()
        safety = safety if safety is not None else FakeSafety()

        async def provider(ws):
            json.loads(await ws.recv())  # setup
            await ws.send('{"setupComplete":{}}')
            for batch in script:
                await ws.recv()          # a browser input or realtime message
                for item in batch:
                    await ws.send(json.dumps(item))
            await ws.wait_closed()

        browser_msgs = []

        async with websockets.serve(provider, "127.0.0.1", 0) as srv:
            url = "ws://127.0.0.1:" + str(srv.sockets[0].getsockname()[1])
            async def noop(*a, **kw):
                return None
            with patch("google.genai.live.ws_connect", lambda *a, **kw: websockets.connect(url)), \
                 patch.object(live, "api_key", return_value="test"), \
                 patch.object(live, "selected_model", return_value=live.MODEL), \
                 patch.object(live, "TASKS", tasks), \
                 patch.object(live, "SAFETY", safety), \
                 patch.object(live, "MEMORY", None), \
                 patch.object(live, "invoke", return_value=[{"type": "text", "text": "fixture"}]):
                async with websockets.serve(live.handle, "127.0.0.1", 0) as bridge:
                    async with asyncio.timeout(10), websockets.connect(
                            "ws://127.0.0.1:" + str(bridge.sockets[0].getsockname()[1])) as ws:
                        await ws.send("{}")
                        self.assertEqual(json.loads(await ws.recv())["kind"], "ready")
                        for step in browser_steps:
                            if step == "audio":
                                await ws.send(b"\x00\x00")
                            elif isinstance(step, tuple):
                                kind, wait_s = step
                                end = asyncio.get_running_loop().time() + wait_s
                                while asyncio.get_running_loop().time() < end:
                                    try:
                                        m = await asyncio.wait_for(ws.recv(), end - asyncio.get_running_loop().time())
                                    except asyncio.TimeoutError:
                                        break
                                    except websockets.ConnectionClosed:
                                        break
                                    browser_msgs.append(m)
                            elif isinstance(step, dict):
                                await ws.send(json.dumps(step))
                        try:
                            await ws.close()
                        except Exception:
                            pass
        return browser_msgs, tasks, safety

    async def test_unrelated_phrase_produces_no_speech_tool_or_task(self):
        script = [[
            {"serverContent": {"inputTranscription": {"text": "Mami, "}}},
            {"serverContent": {"inputTranscription": {"text": "baba kayo"}}},
            {"toolCall": {"functionCalls": [{"name": "click", "id": "c1", "args": {"x": 1, "y": 1}}]}},
            {"serverContent": {"modelTurn": {"parts": [{"inlineData": {
                "mimeType": "audio/pcm;rate=24000", "data": "AQI="}}]},
                "outputTranscription": {"text": "Sige po."}, "turnComplete": True}},
        ]]
        msgs, tasks, _ = await self.run_bridge(script, ["audio", ("wait", 0.6)])
        self.assertEqual(msgs, [], msgs)
        self.assertEqual(tasks.submits, [])
        self.assertEqual(tasks.cancelled, [])

    async def test_direct_max_answer_passes_and_echo_reply_is_dropped(self):
        script = [
            [
                {"serverContent": {"inputTranscription": {"text": "Max, "}}},
                {"serverContent": {"inputTranscription": {"text": "anong oras na?"}}},
                {"serverContent": {"modelTurn": {"parts": [{"inlineData": {
                    "mimeType": "audio/pcm;rate=24000", "data": "AQI="}}]},
                    "outputTranscription": {"text": "Also open Notes now."}, "turnComplete": True}},
            ],
            [
                {"serverContent": {"inputTranscription": {"text": "Also open Notes now"}}},
                {"toolCall": {"functionCalls": [{"name": "click", "id": "c2", "args": {"x": 2, "y": 2}}]}},
                {"serverContent": {"modelTurn": {"parts": [{"inlineData": {
                    "mimeType": "audio/pcm;rate=24000", "data": "AQI="}}]},
                    "outputTranscription": {"text": "Okay."}, "turnComplete": True}},
            ],
        ]
        msgs, tasks, _ = await self.run_bridge(script, ["audio", ("wait", 0.7), "audio", ("wait", 0.6)])
        kinds = [json.loads(m)["kind"] for m in msgs if isinstance(m, str)]
        self.assertIn("user", kinds)
        self.assertIn("assistant", kinds)
        self.assertIn("done", kinds)
        self.assertIn(b"\x01\x02", [m for m in msgs if isinstance(m, bytes)])
        assistants = [json.loads(m)["text"] for m in msgs if isinstance(m, str)
                      and json.loads(m)["kind"] == "assistant"]
        self.assertEqual(assistants, ["Also open Notes now."], assistants)
        self.assertEqual(tasks.submits, [])  # echo turn's click was gated off

    async def test_tagalog_quiet_command_ends_session(self):
        script = [[
            {"serverContent": {"inputTranscription": {"text": "Max, huwag ka munang sumagot"}}},
            {"serverContent": {"modelTurn": {"parts": [{"inlineData": {
                "mimeType": "audio/pcm;rate=24000", "data": "AQI="}}]},
                "outputTranscription": {"text": "Sige."}, "turnComplete": True}},
        ]]
        msgs, tasks, _ = await self.run_bridge(script, ["audio", ("wait", 0.8)])
        parsed = [json.loads(m) for m in msgs if isinstance(m, str)]
        self.assertTrue(any(m.get("kind") == "ended" for m in parsed), parsed)
        self.assertFalse(any(m.get("kind") in ("assistant", "audio") for m in parsed), parsed)
        self.assertTrue(tasks.cancel_owner_calls)

    async def test_spoken_stop_cancels_tasks_without_global_latch(self):
        tasks = FakeTasks(taking=True)
        script = [[{"serverContent": {"inputTranscription": {"text": "Max, wait lang"}}}]]
        msgs, tasks, safety = await self.run_bridge(script, ["audio", ("wait", 0.4)], tasks=tasks)
        self.assertEqual(tasks.cancelled, [("all", "cancelled by voice")])
        self.assertEqual(safety.stops, [])
        kinds = [json.loads(m)["kind"] for m in msgs if isinstance(m, str)]
        self.assertIn("user", kinds)

    async def test_emergency_stop_uses_global_latch(self):
        tasks = FakeTasks(taking=True)
        script = [[{"serverContent": {"inputTranscription": {"text": "Max, emergency stop"}}}]]
        msgs, tasks, safety = await self.run_bridge(script, ["audio", ("wait", 0.4)], tasks=tasks)
        self.assertTrue(safety.stops)
        self.assertEqual(safety.stops[0]["reason"], "voice")
