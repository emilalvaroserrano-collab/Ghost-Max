"""Shell commands MAX runs, tracked so an emergency stop can kill them.

Each command runs in its own session / process group, so stopping it also stops
everything it started (pipelines, servers, `npm run dev`, child shells). Stop =
SIGTERM to the group, then SIGKILL after a grace period.
"""

import os
import signal
import subprocess
import threading
import time

GRACE_S = 1.5

_lock = threading.Lock()
_running = {}   # pid -> {"proc", "owner", "command", "started", "stop_reason"}


def _kill_group(proc, reason):
    try:
        pgid = os.getpgid(proc.pid)
    except ProcessLookupError:
        return False
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return False
    deadline = time.time() + GRACE_S
    while time.time() < deadline and proc.poll() is None:
        time.sleep(0.05)
    try:
        os.killpg(pgid, signal.SIGKILL)  # whatever ignored SIGTERM, children included
    except ProcessLookupError:
        pass
    return True


def kill(owner=None, reason="stopped"):
    """Kill every tracked command (or only `owner`'s). Returns the commands stopped."""
    with _lock:
        victims = [r for r in _running.values() if owner is None or r["owner"] == owner]
        for r in victims:
            r["stop_reason"] = reason
    stopped = []
    threads = [threading.Thread(target=lambda r=r: _kill_group(r["proc"], reason) and stopped.append(r["command"]))
               for r in victims]
    for t in threads:
        t.start()
    for t in threads:
        t.join(GRACE_S + 1)
    return stopped


def running():
    with _lock:
        return [{"pid": pid, "owner": r["owner"], "command": r["command"][:200],
                 "seconds": round(time.time() - r["started"], 1)} for pid, r in _running.items()]


def run_shell(cmd, cwd=None, timeout=120, owner=None, should_stop=None, poll_s=0.25):
    """Run `cmd` with zsh -lc. Stops early when should_stop() returns a reason, on timeout,
    or when kill() is called. Returns {"exit_code", "stdout", "stderr", ...}."""
    proc = subprocess.Popen(["/bin/zsh", "-lc", cmd], cwd=cwd or None, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            start_new_session=True)
    rec = {"proc": proc, "owner": owner, "command": cmd, "started": time.time(), "stop_reason": None}
    with _lock:
        _running[proc.pid] = rec
    out, err = [], []
    readers = [threading.Thread(target=lambda s=s, buf=b: buf.append(s.read()), daemon=True)
               for s, b in ((proc.stdout, out), (proc.stderr, err))]
    for t in readers:
        t.start()
    deadline = time.time() + timeout
    timed_out = False
    try:
        while proc.poll() is None:
            reason = should_stop() if should_stop else None
            if reason:
                rec["stop_reason"] = reason
                _kill_group(proc, reason)
                break
            if time.time() >= deadline:
                timed_out = True
                _kill_group(proc, "timeout")
                break
            time.sleep(poll_s)
        proc.wait(5)
    finally:
        with _lock:
            _running.pop(proc.pid, None)
    for t in readers:
        t.join(2)
    res = {"exit_code": proc.returncode, "stdout": "".join(out)[-12000:], "stderr": "".join(err)[-6000:]}
    if timed_out:
        res["timed_out"] = True
    if rec["stop_reason"]:
        res["stopped"] = True
        res["stop_reason"] = rec["stop_reason"]
    return res
