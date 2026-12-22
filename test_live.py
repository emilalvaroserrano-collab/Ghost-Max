"""Offline SDK protocol smoke test. No microphone, desktop, or Google account."""
import asyncio
import json
import unittest
from unittest.mock import patch
import websockets
import gemini_live as live


class LiveTest(unittest.IsolatedAsyncioTestCase):
    def test_voice_stop_requested(self):
        self.assertTrue(live.voice_stop_requested("wait lang, wait lang"))
        self.assertTrue(live.voice_stop_requested("Max, wait lang"))
        self.assertFalse(live.voice_stop_requested("type wait lang"))
        self.assertFalse(live.voice_stop_requested("waiting language"))
    async def test_round_trip(self):
        seen = []

        async def provider(ws):
            setup = json.loads(await ws.recv())["setup"]
            seen.append(setup)
            await ws.send('{"setupComplete":{}}')
            seen.append(json.loads(await ws.recv()))
            seen.append(json.loads(await ws.recv()))
            await ws.send('{"toolCall":{"functionCalls":[{"name":"computer_status","id":"t","args":{}}]}}')
            seen.append(json.loads(await ws.recv()))
            await ws.send('{"serverContent":{"modelTurn":{"parts":[{"inlineData":{"mimeType":"audio/pcm;rate=24000","data":"AQI="}}]},"outputTranscription":{"text":"Done."},"turnComplete":true}}')
            await ws.wait_closed()

        async with websockets.serve(provider, "127.0.0.1", 0) as srv:
            url = "ws://127.0.0.1:" + str(srv.sockets[0].getsockname()[1])
            with patch("google.genai.live.ws_connect", lambda *a, **kw: websockets.connect(url)), \
                 patch.object(live, "api_key", return_value="test"), \
                patch.object(live, "selected_model", return_value=live.MODEL), \
                 patch.object(live, "invoke", return_value=[{"type":"text","text":"fixture"}]):
                async with websockets.serve(live.handle, "127.0.0.1", 0) as bridge:
                    async with asyncio.timeout(10), websockets.connect(
                            "ws://127.0.0.1:" + str(bridge.sockets[0].getsockname()[1])) as ws:
                        await ws.send("{}")
                        self.assertEqual(json.loads(await ws.recv())["kind"], "ready")
                        await ws.send('{"text":"status"}')
                        await ws.send(b"\x00\x00")
                        for expected in ("tool", "tool", "assistant"):
                            self.assertEqual(json.loads(await ws.recv())["kind"], expected)
                        self.assertEqual(await ws.recv(), b"\x01\x02")
                        self.assertEqual(json.loads(await ws.recv())["kind"], "done")
        self.assertEqual(seen[0]["model"], live.MODEL)
        self.assertIn(live.VOICE, str(seen[0]))
        self.assertEqual(len(seen[0]["tools"][1]["functionDeclarations"]), len(live.mcp_ghost.TOOLS) + len(live.LIVE_TOOLS))
        self.assertIn("status", str(seen[1]))
        self.assertIn("16000", str(seen[2]))
        self.assertIn("fixture", str(seen[3]))

    async def test_busy_response(self):
        patcher = patch.object(live, "TASKS")
        self.addCleanup(patcher.stop)
        busy = patcher.start()
        busy.taking_control.return_value = True
        busy.recent_summary.return_value = ""
        busy.cancel_owner.return_value = []
        seen = []

        async def provider(ws):
            setup = json.loads(await ws.recv())["setup"]
            seen.append(setup)
            await ws.send('{"setupComplete":{}}')
            seen.append(json.loads(await ws.recv()))
            seen.append(json.loads(await ws.recv()))
            await ws.send('{"toolCall":{"functionCalls":[{"name":"computer_status","id":"t","args":{}}]}}')
            seen.append(json.loads(await ws.recv()))
            await ws.send('{"serverContent":{"modelTurn":{"parts":[{"inlineData":{"mimeType":"audio/pcm;rate=24000","data":"AQI="}}]},"outputTranscription":{"text":"Done."},"turnComplete":true}}')
            await ws.wait_closed()

        async with websockets.serve(provider, "127.0.0.1", 0) as srv:
            url = "ws://127.0.0.1:" + str(srv.sockets[0].getsockname()[1])
            with patch("google.genai.live.ws_connect", lambda *a, **kw: websockets.connect(url)), \
                 patch.object(live, "api_key", return_value="test"), \
                patch.object(live, "selected_model", return_value=live.MODEL), \
                 patch.object(live, "invoke", return_value=[{"type":"text","text":"fixture"}]):
                async with websockets.serve(live.handle, "127.0.0.1", 0) as bridge:
                    async with asyncio.timeout(10), websockets.connect(
                            "ws://127.0.0.1:" + str(bridge.sockets[0].getsockname()[1])) as ws:
                        await ws.send("{}")
                        ready = json.loads(await ws.recv())
                        self.assertEqual(ready["kind"], "ready", ready)
                        await ws.send('{"text":"status"}')
                        await ws.send(b"\x00\x00")
                        for expected in ("tool", "tool", "assistant", "quiet"):
                            self.assertEqual(json.loads(await ws.recv())["kind"], expected)
                        self.assertEqual(json.loads(await ws.recv())["kind"], "done")