"""One mouse/keyboard at a time, across every Ghost process.

Voice tasks, OpenCode's MCP server, routines and MAX all drive the same real
cursor. Each desktop-changing action holds this lock for its whole duration:
a thread lock inside the process plus an flock on ~/.ghostpointer/desktop.lock
between processes. Waiting is FIFO-ish (OS scheduling), never an error,
unless the timeout passes.
"""

import contextlib
import fcntl
import os
import threading
import time

LOCK_PATH = os.environ.get("GHOST_DESKTOP_LOCK", os.path.join(os.path.expanduser("~"), ".ghostpointer", "desktop.lock"))
DEFAULT_TIMEOUT = 300.0


class DesktopBusy(TimeoutError):
    pass


class DesktopLock:
    def __init__(self, path=LOCK_PATH):
        self.path = path
        self.thread_lock = threading.RLock()
        self.depth = 0
        self.fd = None
        self.holder = None  # {"owner", "since"} for status displays

    def _flock(self, deadline):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    raise DesktopBusy("another Ghost process kept the mouse/keyboard busy")
                time.sleep(0.02)

    @contextlib.contextmanager
    def hold(self, owner="ghost", timeout=DEFAULT_TIMEOUT):
        deadline = time.monotonic() + timeout
        if not self.thread_lock.acquire(timeout=max(0.0, timeout)):
            raise DesktopBusy("mouse/keyboard busy for %.0fs (held by %s)" % (
                timeout, (self.holder or {}).get("owner", "?")))
        try:
            if self.depth == 0:
                self.fd = self._flock(deadline)
                self.holder = {"owner": owner, "since": time.time()}
            self.depth += 1
            try:
                yield
            finally:
                self.depth -= 1
                if self.depth == 0:
                    fcntl.flock(self.fd, fcntl.LOCK_UN)
                    os.close(self.fd)
                    self.fd = None
                    self.holder = None
        finally:
            self.thread_lock.release()

    def busy(self):
        return self.holder is not None


LOCK = DesktopLock()
