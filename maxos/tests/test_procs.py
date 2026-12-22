"""Emergency stop reaches MAX's terminal commands: the whole process tree dies quickly."""

import os
import threading
import time

from maxos import procs

def _dead(pid, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_should_stop_kills_command_and_children(tmp_path):
    pidfile = tmp_path / "child.pid"

    def should_stop():  # the stop arrives once the command has started a background child
        return "emergency stop (ui)" if pidfile.exists() and pidfile.read_text().strip() else None

    t0 = time.time()
    res = procs.run_shell("sleep 30 & echo $! > %s; sleep 30; wait" % pidfile, timeout=60,
                          should_stop=should_stop, poll_s=0.05)
    assert time.time() - t0 < 6
    assert res["stopped"] and res["stop_reason"] == "emergency stop (ui)"
    assert _dead(int(pidfile.read_text())), "background child survived the stop"
    assert procs.running() == []


def test_kill_all_from_another_thread(tmp_path):
    pidfile = tmp_path / "child.pid"
    cmd = "sleep 30 & echo $! > %s; sleep 30; wait" % pidfile
    out = {}
    th = threading.Thread(target=lambda: out.update(procs.run_shell(cmd, timeout=60, owner="t1")))
    th.start()
    end = time.time() + 5
    while not (pidfile.exists() and pidfile.read_text().strip()) and time.time() < end:
        time.sleep(0.02)
    child = int(pidfile.read_text())
    assert procs.running()[0]["owner"] == "t1"
    assert procs.kill(owner="other") == []
    killed = procs.kill(reason="emergency stop")
    th.join(5)
    assert killed == [cmd]
    assert out["stopped"] and _dead(child), "background child survived the stop"


def test_timeout_kills():
    res = procs.run_shell("sleep 30", timeout=0.3, poll_s=0.05)
    assert res.get("timed_out") and res["exit_code"] != 0
