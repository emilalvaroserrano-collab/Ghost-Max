"""Long- and short-term memory shared by every Ghost conversation.

Long-term: durable facts/preferences the user wants kept (memory/long.json).
Short-term: the recent turns of all conversations, chat (OpenCode) and voice
(Gemini Live), kept for a limited window (memory/short.jsonl). Listeners are
told about new turns so a live session can follow the other conversations.
"""

import json
import os
import re
import threading
import time
import uuid
from collections import deque

SECRET_RE = re.compile(
    r"(AIza[\w-]{20,}|AQ\.[\w-]{20,}|sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|xox[abp]-[\w-]{10,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(pass(word|code)?|pin|otp|2fa code)\s*(is|[:=])\s*\S+)",
    re.IGNORECASE)
WORD_RE = re.compile(r"[a-z0-9]+")
CHANNEL_LABEL = {"chat": "chat", "gemini-live": "voice"}
CONTEXT_OPEN, CONTEXT_CLOSE = "<ghost-context>", "</ghost-context>"
CONTEXT_BLOCK_RE = re.compile(r"<ghost-context>.*?</ghost-context>\s*", re.DOTALL)


class MemoryStoreError(ValueError):
    pass


def strip_context(text):
    """Remove injected context blocks so users see only what they typed."""
    return CONTEXT_BLOCK_RE.sub("", text or "")


def _words(text):
    return set(WORD_RE.findall((text or "").lower()))


class MemoryStore:
    def __init__(self, directory, short_keep=300, short_hours=48.0, max_facts=500):
        self.dir = directory
        self.long_path = os.path.join(directory, "long.json")
        self.short_path = os.path.join(directory, "short.jsonl")
        self.short_hours = short_hours
        self.max_facts = max_facts
        self.lock = threading.Lock()
        self.listeners = []
        os.makedirs(directory, exist_ok=True)
        self.facts = self._load_long()
        self.turns = deque(maxlen=short_keep)
        self._load_short()

    # -- persistence ----------------------------------------------------------

    def _load_long(self):
        try:
            with open(self.long_path) as f:
                data = json.load(f)
            return [x for x in data if isinstance(x, dict) and x.get("id") and x.get("text")]
        except (OSError, ValueError):
            return []

    def _save_long(self):
        tmp = self.long_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.facts, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.long_path)

    def _load_short(self):
        cutoff = time.time() - self.short_hours * 3600
        try:
            with open(self.short_path) as f:
                lines = f.readlines()[-(self.turns.maxlen or 300):]
        except OSError:
            return
        for line in lines:
            try:
                t = json.loads(line)
            except ValueError:
                continue
            if isinstance(t, dict) and t.get("ts", 0) >= cutoff and t.get("text"):
                self.turns.append(t)

    def _rewrite_short(self):
        tmp = self.short_path + ".tmp"
        with open(tmp, "w") as f:
            for t in self.turns:
                f.write(json.dumps(t, ensure_ascii=False) + "\n")
        os.replace(tmp, self.short_path)

    # -- long-term ------------------------------------------------------------

    def remember(self, text, tags=None, source="agent"):
        text = " ".join(str(text or "").split())
        if not text:
            raise MemoryStoreError("nothing to remember")
        if len(text) > 500:
            raise MemoryStoreError("keep each memory under 500 characters")
        if SECRET_RE.search(text):
            raise MemoryStoreError("that looks like a password, key or code; Ghost does not store secrets")
        tags = [str(t).strip().lower()[:30] for t in (tags or []) if str(t).strip()][:8]
        with self.lock:
            for fact in self.facts:
                if fact["text"].lower() == text.lower():
                    fact["updated"] = time.time()
                    fact["tags"] = sorted(set(fact.get("tags", [])) | set(tags))
                    self._save_long()
                    return dict(fact, duplicate=True)
            fact = {"id": uuid.uuid4().hex[:8], "text": text, "tags": tags, "source": str(source)[:40],
                    "created": time.time(), "updated": time.time()}
            self.facts.append(fact)
            if len(self.facts) > self.max_facts:
                self.facts = self.facts[-self.max_facts:]
            self._save_long()
            return dict(fact)

    def edit(self, fact_id, text):
        text=" ".join(str(text or "").split())
        if not text or len(text)>500:raise MemoryStoreError("Enter a memory of 1-500 characters.")
        if SECRET_RE.search(text):raise MemoryStoreError("Max does not store passwords or keys.")
        with self.lock:
            for fact in self.facts:
                if fact["id"]==fact_id:
                    fact["text"]=text;fact["updated"]=time.time();fact["source"]="user"
                    self._save_long();return dict(fact)
        raise MemoryStoreError("Memory not found.")

    def forget(self, fact_id):
        with self.lock:
            kept = [f for f in self.facts if f["id"] != fact_id]
            if len(kept) == len(self.facts):
                return False
            self.facts = kept
            self._save_long()
            return True

    def recall(self, query="", limit=10):
        """Facts ranked by word overlap with query (most recent first when no query)."""
        with self.lock:
            facts = [dict(f) for f in self.facts]
        if not query.strip():
            return sorted(facts, key=lambda f: f.get("updated", 0), reverse=True)[:limit]
        q = _words(query)
        scored = []
        for f in facts:
            words = _words(f["text"]) | set(f.get("tags", []))
            score = len(q & words) + sum(0.5 for w in q if len(w) > 3 and w in f["text"].lower())
            if score:
                scored.append((score, f.get("updated", 0), f))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [f for _, _, f in scored[:limit]]

    def search_turns(self, query, limit=10):
        q = _words(query)
        with self.lock:
            turns = list(self.turns)
        hits = [(len(q & _words(t["text"])), t["ts"], t) for t in turns]
        hits = [h for h in hits if h[0]]
        hits.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [t for _, _, t in hits[:limit]]

    # -- short-term -----------------------------------------------------------

    def add_turn(self, channel, session, role, text):
        text = strip_context(str(text or "")).strip()
        if not text:
            return None
        turn = {"id": uuid.uuid4().hex[:10], "ts": time.time(), "channel": str(channel)[:30],
                "session": str(session or "")[:80], "role": role, "text": text[:2000]}
        with self.lock:
            self.turns.append(turn)
            try:
                with open(self.short_path, "a") as f:
                    f.write(json.dumps(turn, ensure_ascii=False) + "\n")
                if os.path.getsize(self.short_path) > 2 * 1024 * 1024:
                    self._rewrite_short()
            except OSError:
                pass
            listeners = list(self.listeners)
        for fn in listeners:
            try:
                fn(turn)
            except Exception:
                pass
        return turn

    def recent(self, limit=20, channel=None, exclude_session=None, since=0.0):
        cutoff = max(since or 0.0, time.time() - self.short_hours * 3600)
        with self.lock:
            turns = [t for t in self.turns if t["ts"] > cutoff]
        if channel:
            turns = [t for t in turns if t["channel"] == channel]
        if exclude_session:
            turns = [t for t in turns if t["session"] != exclude_session]
        return [dict(t) for t in turns[-limit:]]

    def clear_recent(self):
        with self.lock:
            self.turns.clear()
            self._rewrite_short()

    def subscribe(self, fn):
        with self.lock:
            self.listeners.append(fn)
        return lambda: self.unsubscribe(fn)

    def unsubscribe(self, fn):
        with self.lock:
            if fn in self.listeners:
                self.listeners.remove(fn)

    # -- context for prompts --------------------------------------------------

    @staticmethod
    def format_turn(t):
        when = time.strftime("%H:%M", time.localtime(t["ts"]))
        who = "User" if t["role"] == "user" else "Ghost"
        return "[%s %s] %s: %s" % (when, CHANNEL_LABEL.get(t["channel"], t["channel"]), who,
                                   " ".join(t["text"].split())[:400])

    def context_text(self, exclude_session=None, since=0.0, facts=True, max_facts=40, max_turns=20,
                     max_chars=4000):
        parts = []
        if facts:
            items = self.recall("", max_facts)
            if items:
                parts.append("Long-term memory (facts the user asked Ghost to keep):\n" +
                             "\n".join("- %s" % f["text"] for f in reversed(items)))
        turns = self.recent(max_turns, exclude_session=exclude_session, since=since)
        if turns:
            parts.append("Recent conversation (other Ghost chats and voice sessions, oldest first):\n" +
                         "\n".join(self.format_turn(t) for t in turns))
        text = "\n\n".join(parts)
        if len(text) > max_chars:
            text = text[-max_chars:]
            text = text[text.find("\n") + 1:]
        return text
