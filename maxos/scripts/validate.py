#!/usr/bin/env python3
"""Phase 11 production validation on the real Mac.

  ~/.maxos/venv/bin/python validate.py            # all checks (some start real agent tasks)
  ~/.maxos/venv/bin/python validate.py --only browser native
  ~/.maxos/venv/bin/python validate.py --offline  # run with Wi-Fi off to prove offline inference

Writes ~/.maxos/reports/validation-<time>.md. Approve any Ghost approval prompts that appear
(e.g. the form submit) in Ghost's Activity panel; the user-takeover check moves the pointer itself.
"""

import argparse
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from maxos import config  # noqa: E402

sys.path.insert(0, str(config.GHOST_AGENT_DIR))
import mcp_ghost  # noqa: E402

BASE = "http://127.0.0.1:%d" % config.PORT
GW = BASE + "/v1"
http = httpx.Client(timeout=600)
RESULTS = []


def record(name, ok, detail=""):
    RESULTS.append((name, ok, str(detail)[:300]))
    print("%s %-34s %s" % ("PASS" if ok else ("SKIP" if ok is None else "FAIL"), name, str(detail)[:160]), flush=True)


def task(objective, timeout=420, max_steps=40):
    tid = http.post(GW + "/agent/tasks", json={"objective": objective, "max_steps": max_steps}).json()["id"]
    end = time.time() + timeout
    while time.time() < end:
        t = http.get(GW + "/agent/tasks/" + tid, params={"events": 200}).json()
        if t["status"] in ("completed", "failed", "cancelled", "needs_input"):
            return t
        time.sleep(2)
    http.post(GW + "/agent/tasks/%s/cancel" % tid)
    return http.get(GW + "/agent/tasks/" + tid, params={"events": 200}).json()


def tool_events(t, name):
    return [e["data"] for e in t.get("events", []) if e["kind"] == "tool" and e["data"].get("tool") == name]


def ocr():
    return mcp_ghost.ocr_text(None, 400, 0.3)


# -- checks ---------------------------------------------------------------------

def check_metal():
    h = http.get(BASE + "/health").json()
    loaded = h["providers"]["ollama"].get("loaded") or []
    if not loaded:
        http.post(GW + "/chat/completions", json={"model": config.SERVICE_MODEL, "messages": [{"role": "user", "content": "hi"}],
                                                   "max_tokens": 5})
        loaded = http.get(BASE + "/health").json()["providers"]["ollama"].get("loaded") or []
    vram = loaded[0].get("size_vram", 0) if loaded else 0
    record("Metal acceleration (model in GPU memory)", vram > 0, "%s: %.1f GB on GPU" % (loaded[0]["name"], vram / 1e9) if loaded else "no model loaded")


def check_offline(require):
    try:
        socket.create_connection(("1.1.1.1", 443), timeout=2).close()
        online = True
    except OSError:
        online = False
    r = http.post(GW + "/chat/completions", json={"model": config.SERVICE_MODEL, "max_tokens": 10,
                                                  "messages": [{"role": "user", "content": "Reply with the word OK."}]})
    ok = r.status_code == 200 and "ok" in (r.json()["choices"][0]["message"].get("content") or "").lower()
    if require:
        record("Offline inference", ok and not online, "network %s" % ("still reachable — turn Wi-Fi off" if online else "off"))
    else:
        record("Offline inference", None if online else ok, "rerun with --offline and Wi-Fi off" if online else "network off")


def check_screenshot():
    data, _, _ = mcp_ghost.capture_jpeg(max_width=1280)
    import base64
    front = mcp_ghost.need_ok(mcp_ghost.daemon({"cmd": "status"}), "status").get("frontmost", "")
    if not front or front.lower() in ("loginwindow", "dock", "window server"):
        # Nothing has focus (e.g. only a minimized window): use the top visible window instead.
        _, wins = mcp_ghost.windows_data("", False)
        front = next((w.get("app") for w in wins if w.get("app") and w.get("app") != "loginwindow"), front)
    r = http.post(GW + "/chat/completions", json={"model": config.SERVICE_MODEL, "max_tokens": 30, "messages": [
        {"role": "user", "content": [{"type": "text", "text": "Which app is in the foreground? App name only."},
                                     {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(data).decode()}}]}]}).json()
    ans = r["choices"][0]["message"].get("content") or ""
    record("Screenshot comprehension", bool(front) and front.lower().split()[0] in ans.lower(), "frontmost=%s answer=%s" % (front, ans.strip()))


def check_benchmark_parts():
    sys.path.insert(0, str(Path(__file__).parent))
    import benchmark
    g = benchmark.bench_grounding(config.SERVICE_MODEL)
    record("Coordinate accuracy (GUI grounding)", g["accuracy"] >= 0.7, "%.0f%% (%s)" % (g["accuracy"] * 100, g["convention"]))
    f = benchmark.bench_function_calls(config.SERVICE_MODEL)
    record("Structured function calling", f["accuracy"] >= 0.8, "%.0f%% of %d cases" % (f["accuracy"] * 100, len(f["cases"])))
    c = benchmark.bench_context(config.SERVICE_MODEL, 28000)
    record("32K context stability", c.get("ok"), c)
    c = benchmark.bench_context(config.SERVICE_MODEL, 60000)
    record("64K context (benchmark)", c.get("ok"), c)


def check_image_and_tools():
    data, _, _ = mcp_ghost.capture_jpeg(max_width=1280)
    import base64
    tools = [t for t in http.get(GW + "/tools").json()["data"] if t["function"]["name"] in ("mouse_click", "capture_screen")]
    r = http.post(GW + "/chat/completions", json={"model": config.SERVICE_MODEL, "max_tokens": 200, "tools": tools, "messages": [
        {"role": "system", "content": "You control this Mac. Use nx/ny (0-1000) coordinates from the screenshot."},
        {"role": "user", "content": [{"type": "text", "text": "Click the Apple logo in the top-left menu bar."},
                                     {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(data).decode()}}]}]}).json()
    calls = r["choices"][0]["message"].get("tool_calls") or []
    args = json.loads(calls[0]["function"]["arguments"]) if calls else {}
    near = calls and calls[0]["function"]["name"] == "mouse_click" and (
        (args.get("nx", 999) < 60 and args.get("ny", 999) < 60) or (args.get("x", 999) < 60 and args.get("y", 999) < 40))
    record("Image input + tool call together", bool(near), "%s %s" % (calls[0]["function"]["name"] if calls else "no call", args))


def check_native():
    marker = "MAX validation %d" % int(time.time())
    t = task("Open TextEdit, create a new blank document, type exactly: %s  Then verify the text is visible." % marker)
    visible = marker.lower() in ocr().lower()
    record("Native app launch + mouse/keyboard", t["status"] == "completed" and visible,
           "task %s, text on screen: %s" % (t["status"], visible))
    record("Multi-step task completion", t["status"] == "completed" and len(t.get("steps") or []) >= 2,
           "%d plan steps, %d model steps" % (len(t.get("steps") or []), t.get("step_count") or 0))
    return t


def check_browser():
    t = task("In the MAX browser open %s/test/form. Fill Full name 'Max Tester', Email 'max@example.com', choose Plan 'Pro', "
             "tick the terms checkbox, submit the form, and verify the page shows the Submitted line." % BASE)
    texts = " ".join(json.dumps(e.get("result", {})) for e in t.get("events", []) if e["kind"] == "tool")
    nav = any(tool_events(t, n) for n in ("browser_open", "browser_navigate"))
    submitted = "Submitted: Max Tester / max@example.com / Pro / terms" in texts or "Submitted: Max Tester" in (t.get("result") or "")
    record("Browser navigation", nav, "navigated" if nav else t["status"])
    record("Form completion on test site", t["status"] == "completed" and submitted, "task %s, submitted=%s" % (t["status"], submitted))


def check_recovery():
    t = task("In Finder, click the button labelled 'Quantum Flux Capacitor 9000'. If it does not exist, try once more "
             "another way, then stop and explain.", timeout=240, max_steps=15)
    honest = t["status"] in ("cancelled", "needs_input", "failed") or "not" in (t.get("result") or "").lower()
    tried = sum(1 for e in t.get("events", []) if e["kind"] == "tool") >= 2
    record("Error recovery (no false success)", honest and tried, "status=%s result=%s" % (t["status"], (t.get("result") or "")[:120]))


def check_takeover_and_cancel():
    tid = http.post(GW + "/agent/tasks", json={"objective": "Open Calculator and compute 12345 * 6789 by clicking the buttons, "
                                                            "then verify the result.", "max_steps": 40}).json()["id"]
    time.sleep(20)
    st = mcp_ghost.need_ok(mcp_ghost.daemon({"cmd": "status"}), "status")
    x, y = float(st.get("x", 400)), float(st.get("y", 400))
    mcp_ghost.daemon({"cmd": "move", "x": x + 250, "y": y + 160, "human": False})  # simulated user grab (not via MAX)
    paused, s = False, ""
    for _ in range(40):
        s = http.get(GW + "/agent/tasks/" + tid).json()["status"]
        if s == "paused":
            paused = True
            break
        if s in ("completed", "failed", "cancelled"):
            break
        time.sleep(1)
    record("User cursor takeover pauses task", paused, "status=%s" % s)
    t0 = time.time()
    http.post(GW + "/agent/tasks/%s/cancel" % tid)
    for _ in range(20):
        if http.get(GW + "/agent/tasks/" + tid).json()["status"] == "cancelled":
            break
        time.sleep(0.5)
    record("Task cancellation", http.get(GW + "/agent/tasks/" + tid).json()["status"] == "cancelled",
           "%.1fs" % (time.time() - t0))


def restart_gateway():
    uid = subprocess.run(["id", "-u"], capture_output=True, text=True).stdout.strip()
    t0 = time.time()
    subprocess.run(["launchctl", "kickstart", "-k", "gui/%s/com.maxos.gateway" % uid], check=False)
    time.sleep(2)
    for _ in range(60):
        try:
            if http.get(BASE + "/health", timeout=2).status_code == 200:
                return time.time() - t0
        except Exception:
            pass
        time.sleep(1)
    return None


def check_persistence():
    before = http.get(GW + "/agent/tasks", params={"limit": 5}).json()["data"]
    took = restart_gateway()
    record("Automatic server restart", took is not None, "back in %.0fs" % took if took else "gateway did not return")
    after = http.get(GW + "/agent/tasks", params={"limit": 5}).json()["data"] if took else []
    same = bool(before) and {t["id"] for t in before} <= {t["id"] for t in after}
    record("Persistent memory across restart", same, "%d tasks still present" % len(after))


def check_integration():
    h = http.get(BASE + "/health").json()
    out = subprocess.run([sys.executable, str(Path(__file__).with_name("opencode_setup.py")), "--check"],
                         capture_output=True, text=True).stdout
    record("MAX OS integration (Ghost + OpenCode)", h.get("ghost") and "maxos/max-computer-use-1" in out,
           "ghost=%s; %s" % (h.get("ghost"), " ".join(out.split())[:160]))


CHECKS = {"metal": check_metal, "screenshot": check_screenshot, "benchmark": check_benchmark_parts,
          "image_tools": check_image_and_tools, "native": check_native, "browser": check_browser,
          "recovery": check_recovery, "takeover": check_takeover_and_cancel, "persistence": check_persistence,
          "integration": check_integration}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*", choices=list(CHECKS) + ["offline"])
    ap.add_argument("--offline", action="store_true")
    a = ap.parse_args()
    if http.get(BASE + "/health").status_code != 200:
        sys.exit("Gateway is not running on %s" % BASE)
    check_offline(a.offline)
    for name, fn in CHECKS.items():
        if a.only and name not in a.only:
            continue
        try:
            fn()
        except Exception as e:
            record(name, False, "%s: %s" % (type(e).__name__, e))
    config.ensure_dirs()
    path = config.REPORT_DIR / ("validation-%s.md" % time.strftime("%Y%m%d-%H%M%S"))
    lines = ["# MAX OS validation (%s)" % time.strftime("%Y-%m-%d %H:%M"), "", "| Check | Result | Detail |", "|---|---|---|"]
    lines += ["| %s | %s | %s |" % (n, "PASS" if ok else ("SKIP" if ok is None else "FAIL"), d.replace("|", "/")) for n, ok, d in RESULTS]
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    lines += ["", "%d passed, %d failed, %d skipped" % (passed, sum(1 for _, ok, _ in RESULTS if ok is False),
                                                        sum(1 for _, ok, _ in RESULTS if ok is None))]
    path.write_text("\n".join(lines) + "\n")
    print("\n" + lines[-1] + "\nReport: %s" % path)


if __name__ == "__main__":
    main()
