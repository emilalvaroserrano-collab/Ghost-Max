#!/usr/bin/env python3
"""Benchmark MAX candidate models and pick the fastest one that meets the thresholds.

  ~/.maxos/venv/bin/python benchmark.py                       # installed Ollama candidates
  ~/.maxos/venv/bin/python benchmark.py --models ollama:qwen3-vl:8b-instruct mlx:qwen3-vl-30b-a3b
  ~/.maxos/venv/bin/python benchmark.py --quick                # skip the 64K context run

Talks to the gateway (127.0.0.1:8080), so every model is measured through the same API OpenCode uses.
Writes ~/.maxos/reports/benchmark-<time>.md and .json.
"""

import argparse
import base64
import io
import json
import random
import re
import sys
import threading
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from maxos import config, system  # noqa: E402

GW = "http://127.0.0.1:%d/v1" % config.PORT
CANDIDATES = ["ollama:qwen3-vl:30b-a3b-instruct", "ollama:qwen3-vl:8b-instruct", "ollama:qwen3-vl:32b-instruct"]
THRESHOLDS = {"function_call": 0.80, "grounding": 0.70, "ctx32k": True, "max_swap_growth_mb": 1024}
client = httpx.Client(timeout=900)

TOOLS = [
    {"type": "function", "function": {"name": n, "description": d, "parameters": p}} for n, d, p in [
        ("open_application", "Open an app", {"type": "object", "properties": {"app": {"type": "string"}}, "required": ["app"]}),
        ("browser_navigate", "Go to a URL", {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}),
        ("keyboard_shortcut", "Press a shortcut like cmd+t", {"type": "object", "properties": {"keys": {"type": "string"}}, "required": ["keys"]}),
        ("keyboard_type", "Type text", {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}),
        ("mouse_scroll", "Scroll; dy>0 down", {"type": "object", "properties": {"dy": {"type": "number"}}, "required": ["dy"]}),
        ("execute_terminal_command", "Run a shell command", {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}),
        ("browser_click", "Click a web element by role and name", {"type": "object", "properties": {"role": {"type": "string"}, "name": {"type": "string"}}}),
        ("write_clipboard", "Copy text", {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}),
        ("close_application", "Quit an app", {"type": "object", "properties": {"app": {"type": "string"}}, "required": ["app"]}),
        ("capture_screen", "Take a screenshot", {"type": "object", "properties": {}}),
    ]]
CALL_CASES = [
    ("Open Safari.", "open_application", lambda a: "safari" in a.get("app", "").lower()),
    ("Go to https://example.com in the browser.", "browser_navigate", lambda a: "example.com" in a.get("url", "")),
    ("Open a new browser tab with the keyboard.", "keyboard_shortcut", lambda a: "t" in a.get("keys", "").lower() and "cmd" in a.get("keys", "").lower()),
    ("Type the words: quarterly report", "keyboard_type", lambda a: "quarterly report" in a.get("text", "").lower()),
    ("Scroll down the page a bit.", "mouse_scroll", lambda a: float(a.get("dy", 0)) > 0),
    ("List the files in my home folder using the terminal.", "execute_terminal_command", lambda a: "ls" in a.get("command", "")),
    ("On the web page, click the Sign in button.", "browser_click", lambda a: "sign in" in (a.get("name", "") + a.get("text", "")).lower()),
    ("Copy the text 'MAX-42' to the clipboard.", "write_clipboard", lambda a: "MAX-42" in a.get("text", "")),
    ("Quit the Music app.", "close_application", lambda a: "music" in a.get("app", "").lower()),
    ("Take a screenshot so you can see the screen.", "capture_screen", lambda a: True),
    ("Launch Visual Studio Code.", "open_application", lambda a: "code" in a.get("app", "").lower()),
    ("Search the web: open https://duckduckgo.com", "browser_navigate", lambda a: "duckduckgo.com" in a.get("url", "")),
]
LABELS = ["Save", "Cancel", "Export", "Settings", "Delete", "Share", "Help", "Print"]


class MemSampler:
    def __init__(self):
        self.min_avail, self.max_swap, self.stop = 1e9, 0.0, False
        self.base_swap = system.memory().get("swap_used_mb") or 0

    def run(self):
        while not self.stop:
            m = system.memory()
            self.min_avail = min(self.min_avail, m.get("available_gb") or 1e9)
            self.max_swap = max(self.max_swap, m.get("swap_used_mb") or 0)
            time.sleep(0.5)


def chat(model, messages, tools=None, stream=False, max_tokens=512, temperature=0.1, max_context=None):
    body = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
    if tools:
        body["tools"] = tools
    if max_context:
        body["max_context"] = max_context
    if not stream:
        t0 = time.time()
        r = client.post(GW + "/chat/completions", json=body)
        r.raise_for_status()
        return r.json(), time.time() - t0
    body["stream"] = True
    t0, first, text, usage = time.time(), None, "", {}
    with client.stream("POST", GW + "/chat/completions", json=body) as r:
        for line in r.iter_lines():
            if not line.startswith("data:") or line.strip() == "data: [DONE]":
                continue
            ch = json.loads(line[5:])
            usage = ch.get("usage") or usage
            for c in ch.get("choices") or []:
                piece = (c.get("delta") or {}).get("content") or ""
                if piece and first is None:
                    first = time.time()
                text += piece
    return {"text": text, "usage": usage, "ttft": (first or time.time()) - t0, "total": time.time() - t0}, None


def bench_speed(model):
    out, _ = chat(model, [{"role": "user", "content": "Write about 250 words on how desktop automation agents verify their actions."}],
                  stream=True, max_tokens=400)
    tokens = out["usage"].get("completion_tokens") or max(1, len(out["text"]) / 4)
    gen_time = max(out["total"] - out["ttft"], 1e-3)
    return {"ttft_s": round(out["ttft"], 2), "tokens_per_s": round(tokens / gen_time, 1), "completion_tokens": int(tokens)}


def screenshot_b64():
    sys.path.insert(0, str(config.GHOST_AGENT_DIR))
    import mcp_ghost
    data, _, _ = mcp_ghost.capture_jpeg(max_width=1280, quality=60)
    front = mcp_ghost.need_ok(mcp_ghost.daemon({"cmd": "status"}), "status").get("frontmost", "")
    if not front or front.lower() in ("loginwindow", "dock", "window server"):
        _, wins = mcp_ghost.windows_data("", False)
        front = next((w.get("app") for w in wins if w.get("app") and w.get("app") != "loginwindow"), front)
    return base64.b64encode(data).decode(), front


def bench_screenshot(model):
    try:
        img, front = screenshot_b64()
    except Exception as e:
        return {"error": "ghostd screenshot failed: %s" % e}
    msgs = [{"role": "user", "content": [
        {"type": "text", "text": "Which application is in the foreground on this Mac screen? Answer with just the app name."},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + img}}]}]
    resp, latency = chat(model, msgs, max_tokens=30)
    answer = (resp["choices"][0]["message"].get("content") or "").strip()
    return {"latency_s": round(latency, 2), "answer": answer[:80], "frontmost": front,
            "correct": bool(front) and front.lower().split()[0] in answer.lower()}


def bench_function_calls(model):
    hits, rows = 0, []
    for prompt, want, check in CALL_CASES:
        resp, latency = chat(model, [{"role": "system", "content": "You control a Mac. Use exactly one tool call."},
                                     {"role": "user", "content": prompt}], tools=TOOLS, max_tokens=200)
        calls = resp["choices"][0]["message"].get("tool_calls") or []
        name = calls[0]["function"]["name"] if calls else None
        try:
            args = json.loads(calls[0]["function"]["arguments"]) if calls else {}
        except ValueError:
            args = {}
        ok = name == want and check(args)
        hits += ok
        rows.append({"prompt": prompt, "want": want, "got": name, "args": args, "ok": ok, "latency_s": round(latency, 2)})
    return {"accuracy": round(hits / len(CALL_CASES), 3), "cases": rows}


def grounding_image(seed=7):
    from PIL import Image, ImageDraw, ImageFont
    rnd = random.Random(seed)
    W, H = 1440, 900
    img = Image.new("RGB", (W, H), (236, 238, 242))
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial.ttf", 22)
    except Exception:
        font = ImageFont.load_default()
    d.rectangle([0, 0, W, 38], fill=(250, 250, 250))
    boxes = {}
    for i, label in enumerate(LABELS):
        while True:
            x, y = rnd.randint(40, W - 220), rnd.randint(80, H - 90)
            box = (x, y, x + 170, y + 56)
            if all(box[2] < b[0] - 20 or box[0] > b[2] + 20 or box[3] < b[1] - 20 or box[1] > b[3] + 20 for b in boxes.values()):
                break
        boxes[label] = box
        d.rounded_rectangle(box, 10, fill=(255, 255, 255), outline=(120, 120, 140), width=2)
        d.text((box[0] + 30, box[1] + 15), label, fill=(20, 20, 30), font=font)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode(), boxes, (W, H)


def bench_grounding(model):
    img, boxes, (W, H) = grounding_image()
    hits_norm = hits_px = 0
    rows = []
    for label, b in boxes.items():
        msgs = [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + img}},
            {"type": "text", "text": 'Where is the centre of the button labelled "%s"? Reply only JSON {"nx": <0-1000>, "ny": <0-1000>} '
                                     'with coordinates normalised to 0-1000 across the image width and height.' % label}]}]
        resp, _ = chat(model, msgs, max_tokens=60)
        text = resp["choices"][0]["message"].get("content") or ""
        nums = [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", text)[:2]]
        ok_norm = ok_px = False
        if len(nums) == 2:
            nx, ny = nums
            px, py = nx / 1000 * W, ny / 1000 * H
            ok_norm = b[0] <= px <= b[2] and b[1] <= py <= b[3]
            ok_px = b[0] <= nx <= b[2] and b[1] <= ny <= b[3]
        hits_norm += ok_norm
        hits_px += ok_px
        rows.append({"label": label, "answer": text[:60], "hit_normalised": ok_norm, "hit_as_pixels": ok_px})
    n = len(boxes)
    return {"accuracy": round(max(hits_norm, hits_px) / n, 3), "normalised_0_1000": round(hits_norm / n, 3),
            "absolute_pixels": round(hits_px / n, 3),
            "convention": "normalised" if hits_norm >= hits_px else "pixels", "cases": rows}


def bench_context(model, target_tokens):
    needle = "The vault code word is %s." % random.choice(["AMBERFALCON", "COPPERTIDE", "SILVERMOSS"])
    filler = "Status log: all systems nominal; nothing to report in this interval. " * int(target_tokens / 14)
    cut = len(filler) // 3
    text = filler[:cut] + needle + " " + filler[cut:]
    t0 = time.time()
    try:
        resp, _ = chat(model, [{"role": "user", "content": text + "\n\nWhat is the vault code word? Answer with the word only."}],
                       max_tokens=20, max_context=target_tokens + 2048)
        answer = resp["choices"][0]["message"].get("content") or ""
        usage = resp.get("usage") or {}
        return {"ok": needle.split()[-1].rstrip(".") in answer.upper(), "answer": answer.strip()[:40],
                "prompt_tokens": usage.get("prompt_tokens"), "latency_s": round(time.time() - t0, 1)}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}


def run(model, quick):
    print("\n### %s" % model, flush=True)
    client.post(GW + "/models/switch", json={"model": model}).raise_for_status()
    sampler = MemSampler()
    th = threading.Thread(target=sampler.run, daemon=True)
    th.start()
    res = {"model": model}
    for key, fn in [("speed", bench_speed), ("screenshot", bench_screenshot), ("function_call", bench_function_calls),
                    ("grounding", bench_grounding)]:
        try:
            res[key] = fn(model)
        except Exception as e:
            res[key] = {"error": str(e)[:300]}
        print("  %-14s %s" % (key, {k: v for k, v in res[key].items() if k != "cases"}), flush=True)
    res["ctx32k"] = bench_context(model, 28000)
    print("  ctx32k         %s" % res["ctx32k"], flush=True)
    if not quick:
        res["ctx64k"] = bench_context(model, 60000)
        print("  ctx64k         %s" % res["ctx64k"], flush=True)
    sampler.stop = True
    th.join(2)
    health = client.get("http://127.0.0.1:%d/health" % config.PORT).json()
    loaded = (health["providers"]["ollama"].get("loaded") or [{}])
    res["memory"] = {"min_available_gb": sampler.min_avail, "swap_growth_mb": round(sampler.max_swap - sampler.base_swap, 1),
                     "model_vram_gb": round((loaded[0].get("size_vram") or 0) / 1e9, 1) if loaded else None}
    res["thermal"] = system.thermal()
    print("  memory         %s  thermal %s" % (res["memory"], res["thermal"]), flush=True)
    res["passes"] = {
        "function_call": res["function_call"].get("accuracy", 0) >= THRESHOLDS["function_call"],
        "grounding": res["grounding"].get("accuracy", 0) >= THRESHOLDS["grounding"],
        "ctx32k": bool(res["ctx32k"].get("ok")),
        "swap": res["memory"]["swap_growth_mb"] <= THRESHOLDS["max_swap_growth_mb"],
    }
    res["qualified"] = all(res["passes"].values())
    return res


def report(results):
    config.ensure_dirs()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    qualified = sorted([r for r in results if r["qualified"]], key=lambda r: -r["speed"].get("tokens_per_s", 0))
    pick = qualified[0]["model"] if qualified else None
    lines = ["# MAX OS model benchmark (%s)" % time.strftime("%Y-%m-%d %H:%M"), "",
             "Thresholds: function-call ≥ %d%%, grounding ≥ %d%%, 32K recall, swap growth ≤ %d MB." % (
                 THRESHOLDS["function_call"] * 100, THRESHOLDS["grounding"] * 100, THRESHOLDS["max_swap_growth_mb"]), "",
             "| Model | tok/s | TTFT s | Screenshot s | Func-call | Grounding (conv.) | 32K | 64K | Min free GB | Swap Δ MB | VRAM GB | Qualified |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        g = r["grounding"]
        lines.append("| %s | %s | %s | %s | %s | %s (%s) | %s | %s | %s | %s | %s | %s |" % (
            r["model"], r["speed"].get("tokens_per_s"), r["speed"].get("ttft_s"), r["screenshot"].get("latency_s"),
            r["function_call"].get("accuracy"), g.get("accuracy"), g.get("convention"), r["ctx32k"].get("ok"),
            r.get("ctx64k", {}).get("ok", "skipped"), r["memory"]["min_available_gb"], r["memory"]["swap_growth_mb"],
            r["memory"]["model_vram_gb"], "yes" if r["qualified"] else "no"))
    lines += ["", "**Selected production model:** %s" % (pick or "none met the thresholds — see failures above")]
    md = config.REPORT_DIR / ("benchmark-%s.md" % stamp)
    md.write_text("\n".join(lines) + "\n")
    (config.REPORT_DIR / ("benchmark-%s.json" % stamp)).write_text(json.dumps(results, indent=2))
    print("\n" + "\n".join(lines))
    print("\nReport: %s" % md)
    return pick


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="*")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--apply", action="store_true", help="switch the gateway to the selected model")
    a = ap.parse_args()
    available = {m["id"] for m in client.get(GW + "/models").json()["data"]}
    models = a.models or [m for m in CANDIDATES if m in available]
    if not models:
        sys.exit("No candidate models installed. Pull one: ollama pull qwen3-vl:30b-a3b-instruct")
    results = [run(m, a.quick) for m in models]
    pick = report(results)
    if pick and a.apply:
        client.post(GW + "/models/switch", json={"model": pick})
        print("Gateway now uses", pick, "(set MAXOS_PRIMARY in ~/.maxos/maxos.env to keep it after restarts)")


if __name__ == "__main__":
    main()
