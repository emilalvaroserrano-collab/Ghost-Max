"""Controlled acceptance test of the emergency stop on the real Mac (P0 release gate).

Run it yourself, in Terminal, with the new ghostd (1.4.0+) running:

    python3 e2e_safety.py            # all scenarios (some ask you to press Escape / move the mouse)
    python3 e2e_safety.py --auto     # only the scenarios that need no hands

It types harmless test text into a NEW scratch TextEdit document and nowhere else: every
typing request is bound to TextEdit (expect_app), so if anything else is in front ghostd
refuses to type. Close the scratch document without saving afterwards.
Exit code 0 = every scenario passed.
"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time

SOCK = os.path.join(os.path.expanduser("~"), ".ghostpointer", "ghost.sock")
TEXT = "Ghost safety test, nothing to see here. " * 25
MAX_LATENCY = 0.35   # seconds from trigger to the typing command having stopped
RESULTS = []


def call(req, timeout=120):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(SOCK)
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


def check(name, ok, detail=""):
    RESULTS.append(bool(ok))
    print("%s  %-52s %s" % ("PASS" if ok else "FAIL", name, detail), flush=True)


def focus_scratch(path):
    subprocess.run(["/usr/bin/open", "-a", "TextEdit", path], check=True)
    for _ in range(40):
        if call({"cmd": "status"}).get("frontmost") == "TextEdit":
            time.sleep(0.4)
            return True
        time.sleep(0.15)
    return False


def start_typing():
    out = {}

    def run():
        out["reply"] = call({"cmd": "type", "text": TEXT, "human": True, "wpm": 70, "expect_app": "TextEdit"})
        out["at"] = time.time()
    th = threading.Thread(target=run, daemon=True)
    th.start()
    for _ in range(100):
        if call({"cmd": "safety"})["safety"].get("running") == "type":
            break
        time.sleep(0.02)
    return th, out


def scenario(name, path, trigger, expect_reasons, prompt=None):
    call({"cmd": "arm"})
    if prompt:
        print("\n>>> %s" % prompt, flush=True)
        input("    Press Enter here to start typing, then do it (you have about a minute)… ")
    if not focus_scratch(path):
        return check(name, False, "TextEdit did not come to the front")
    th, out = start_typing()
    time.sleep(1.2)
    t_trigger = time.time()
    trigger()
    th.join(90)
    reply = out.get("reply") or {}
    latency = out.get("at", 1e12) - t_trigger
    ok = (not reply.get("ok") and reply.get("aborted") and reply.get("reason") in expect_reasons
          and 0 <= (reply.get("typed") or 0) < len(TEXT))
    if not prompt:  # automatic trigger: we know exactly when it happened
        ok = ok and latency <= MAX_LATENCY
    check(name, ok, "reason=%s typed=%s/%d%s" % (reply.get("reason"), reply.get("typed"), len(TEXT),
                                                  "" if prompt else " latency=%.0f ms" % (latency * 1000)))
    if ok and reply.get("stopped"):
        r = call({"cmd": "type", "text": "x", "expect_app": "TextEdit"})
        check("  …then input is blocked until resumed", not r.get("ok") and r.get("stopped"), r.get("error", "")[:60])


def wait_user():
    pass  # the user acts on their own; the typing reply says what stopped it


def main():
    auto = "--auto" in sys.argv
    try:
        st = call({"cmd": "status"}, timeout=5)
    except OSError as e:
        sys.exit("ghostd is not running (%s). Start it with ~/.ghostpointer/launch.command." % e)
    if "safety" not in st:
        sys.exit("This ghostd (%s) has no safety controller. Install the new one: ghostd/install.sh" % st.get("version"))
    s = st["safety"]
    print("ghostd %s · event tap: %s · sees keys: %s · Input Monitoring: %s"
          % (st.get("version"), s.get("tap"), s.get("tap_sees_keys"), s.get("listen_access")))
    if s.get("tap") == "none":
        print("WARNING: no event tap. Escape still works through the watchdog, but mouse takeover relies on "
              "pointer-drift detection. Grant Terminal Input Monitoring for full coverage.")
    input("This types test text into a new scratch TextEdit document. Enter to start, Ctrl-C to cancel. ")
    path = os.path.join(tempfile.mkdtemp(prefix="ghost-safety-"), "scratch.txt")
    open(path, "w").close()

    # -- automatic scenarios -------------------------------------------------------------
    scenario("Stop button / estop stops typing", path,
             lambda: call({"cmd": "estop", "reason": "ui"}, timeout=2), {"ui"})
    scenario("Cancelled task (abort) stops typing", path,
             lambda: call({"cmd": "abort", "reason": "cancelled"}, timeout=2), {"cancelled"})
    scenario("App switch without user input stops typing", path,
             lambda: subprocess.Popen(["/usr/bin/open", "-a", "Finder"]), {"focus_lost"})

    # controller disconnects mid-typing
    call({"cmd": "arm"})
    if focus_scratch(path):
        c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        c.connect(SOCK)
        c.sendall((json.dumps({"cmd": "type", "text": TEXT, "human": True, "expect_app": "TextEdit"}) + "\n").encode())
        time.sleep(1.2)
        t0 = time.time()
        c.close()
        stopped = False
        while time.time() - t0 < 2:
            if call({"cmd": "safety"})["safety"].get("running") is None:
                stopped = True
                break
            time.sleep(0.02)
        check("Controller disconnect stops typing", stopped and time.time() - t0 <= MAX_LATENCY,
              "%.0f ms" % ((time.time() - t0) * 1000))

    r = call({"cmd": "type", "text": "x", "expect_app": "Some Other App"})
    check("Typing refused when the target app is not in front", not r.get("ok") and r.get("focus_mismatch"),
          r.get("error", "")[:60])

    # -- hands-on scenarios ----------------------------------------------------------------
    if not auto:
        scenario("User presses Escape", path, wait_user, {"escape"},
                 prompt="Press Escape (once) while text is being typed.")
        scenario("User moves the mouse", path, wait_user, {"user_mouse"},
                 prompt="Move the mouse a little while text is being typed.")
        scenario("User switches apps", path, wait_user, {"user_mouse", "user_keyboard", "focus_lost", "escape"},
                 prompt="Switch to another app (click another window or press Cmd+Tab) while text is being typed.")

    call({"cmd": "arm"})
    print("\n%d/%d passed. Close the scratch TextEdit document without saving (%s)." % (sum(RESULTS), len(RESULTS), path))
    sys.exit(0 if all(RESULTS) else 1)


if __name__ == "__main__":
    main()
