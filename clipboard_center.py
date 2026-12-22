"""Clipboard center: the Mac's text clipboard, a short in-memory history, and push/pull from other devices.

History is kept in memory only (never written to disk) because clipboards often hold secrets;
entries that look like passwords or keys are flagged so the UI can hide them until revealed.
"""

import hashlib
import subprocess
import threading
import time
import uuid

import memory

MAX_TEXT = 20000
MAX_HISTORY = 30


def _run(cmd, data=None):
    return subprocess.run(cmd, input=data, capture_output=True, timeout=10)


def read_mac():
    p = _run(["/usr/bin/pbpaste"])
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode("utf-8", "replace")[:200] or "pbpaste failed")
    return p.stdout.decode("utf-8", "replace")


def write_mac(text):
    p = _run(["/usr/bin/pbcopy"], data=text.encode("utf-8"))
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode("utf-8", "replace")[:200] or "pbcopy failed")


class ClipboardCenter:
    def __init__(self, reader=read_mac, writer=write_mac, poll=2.0):
        self.reader, self.writer, self.poll = reader, writer, poll
        self.lock = threading.Lock()
        self.history = []  # newest first
        self.last_digest = None
        self.paused = False

    @staticmethod
    def _digest(text):
        return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()

    def _record(self, text, source):
        text = text[:MAX_TEXT]
        if not text.strip():
            return None
        digest = self._digest(text)
        with self.lock:
            self.last_digest = digest
            self.history = [h for h in self.history if h["digest"] != digest]
            entry = {"id": uuid.uuid4().hex[:10], "digest": digest, "text": text, "ts": time.time(),
                     "source": source, "chars": len(text), "sensitive": bool(memory.SECRET_RE.search(text))}
            self.history.insert(0, entry)
            del self.history[MAX_HISTORY:]
            return entry

    def current(self):
        text = self.reader()
        if text.strip() and self._digest(text[:MAX_TEXT]) != self.last_digest:
            self._record(text, "mac")
        return {"text": text[:MAX_TEXT], "chars": len(text), "truncated": len(text) > MAX_TEXT,
                "sensitive": bool(memory.SECRET_RE.search(text))}

    def set(self, text, source="device"):
        if not isinstance(text, str) or not text:
            raise ValueError("text is required")
        if len(text) > MAX_TEXT:
            raise ValueError("clipboard text is limited to %d characters" % MAX_TEXT)
        self.writer(text)
        return self._record(text, source)

    def restore(self, entry_id):
        with self.lock:
            entry = next((h for h in self.history if h["id"] == entry_id), None)
        if not entry:
            raise KeyError(entry_id)
        self.writer(entry["text"])
        with self.lock:
            self.last_digest = entry["digest"]
        return entry

    def delete(self, entry_id):
        with self.lock:
            before = len(self.history)
            self.history = [h for h in self.history if h["id"] != entry_id]
            return len(self.history) < before

    def clear(self):
        with self.lock:
            self.history = []

    def list(self):
        with self.lock:
            return [{k: v for k, v in h.items() if k != "digest"} for h in self.history]

    def watch(self):
        """Record Mac clipboard changes (copies made on the Mac itself) into the history."""
        def loop():
            while True:
                if not self.paused:
                    try:
                        self.current()
                    except Exception:
                        pass
                time.sleep(self.poll)
        threading.Thread(target=loop, name="clipboard-watch", daemon=True).start()
