"""SQLite persistence: conversations, tasks, events, checkpoints and retrievable knowledge."""

import json
import re
import sqlite3
import threading
import time
import uuid

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS conversations (id TEXT PRIMARY KEY, created REAL, updated REAL, title TEXT);
CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT, ts REAL,
    role TEXT, content TEXT);
CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, objective TEXT, status TEXT, model TEXT, created REAL,
    updated REAL, steps TEXT, result TEXT, error TEXT, messages TEXT, step_count INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS task_events (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, ts REAL, kind TEXT,
    data TEXT);
CREATE TABLE IF NOT EXISTS checkpoints (task_id TEXT, name TEXT, ts REAL, messages TEXT, steps TEXT,
    PRIMARY KEY (task_id, name));
CREATE TABLE IF NOT EXISTS knowledge (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, key TEXT, text TEXT,
    ts REAL, uses INTEGER DEFAULT 0);
CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(text, key, kind, content='knowledge',
    content_rowid='id');
CREATE TRIGGER IF NOT EXISTS knowledge_ai AFTER INSERT ON knowledge BEGIN
    INSERT INTO knowledge_fts(rowid, text, key, kind) VALUES (new.id, new.text, new.key, new.kind);
END;
CREATE TRIGGER IF NOT EXISTS knowledge_ad AFTER DELETE ON knowledge BEGIN
    INSERT INTO knowledge_fts(knowledge_fts, rowid, text, key, kind) VALUES ('delete', old.id, old.text, old.key, old.kind);
END;
CREATE VIRTUAL TABLE IF NOT EXISTS tasks_fts USING fts5(objective, result, content='tasks', content_rowid='rowid');
CREATE TRIGGER IF NOT EXISTS tasks_ai AFTER INSERT ON tasks BEGIN
    INSERT INTO tasks_fts(rowid, objective, result) VALUES (new.rowid, new.objective, coalesce(new.result, ''));
END;
CREATE TRIGGER IF NOT EXISTS tasks_au AFTER UPDATE OF result ON tasks BEGIN
    INSERT INTO tasks_fts(tasks_fts, rowid, objective, result) VALUES ('delete', old.rowid, old.objective, coalesce(old.result, ''));
    INSERT INTO tasks_fts(rowid, objective, result) VALUES (new.rowid, new.objective, coalesce(new.result, ''));
END;
"""

KNOWLEDGE_KINDS = ("preference", "workflow", "failure", "recovery", "app", "browser_session", "app_state")

# Never persist credentials into memory the model reads back.
SECRET_RE = re.compile(
    r"(AIza[\w-]{20,}|AQ\.[\w-]{20,}|sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|xox[abp]-[\w-]{10,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|Bearer\s+[\w.\-]{20,}"
    r"|\b(pass(word|code)?|pin|otp|token|secret)\s*(is|[:=])\s*\S+)", re.IGNORECASE)


def scrub(value):
    if isinstance(value, str):
        return SECRET_RE.sub("[redacted]", value)
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items()}
    return value


def _fts_query(text):
    words = [w for w in re.findall(r"[A-Za-z0-9]{3,}", text or "")][:12]
    return " OR ".join('"%s"' % w for w in words)


class DB:
    def __init__(self, path):
        self.path = str(path)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self.lock:
            self.conn.executescript(SCHEMA)

    def _exec(self, sql, args=()):
        with self.lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur

    def _all(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    # -- conversations (OpenAI API persistence) -------------------------------

    def save_message(self, conversation_id, role, content):
        now = time.time()
        self._exec("INSERT OR IGNORE INTO conversations (id, created, updated, title) VALUES (?, ?, ?, ?)",
                   (conversation_id, now, now, ""))
        self._exec("UPDATE conversations SET updated=? WHERE id=?", (now, conversation_id))
        self._exec("INSERT INTO messages (conversation_id, ts, role, content) VALUES (?, ?, ?, ?)",
                   (conversation_id, now, role, json.dumps(scrub(content), ensure_ascii=False)[:20000]))

    def conversation(self, conversation_id, limit=50):
        rows = self._all("SELECT role, content, ts FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT ?",
                         (conversation_id, limit))
        return [dict(r, content=json.loads(r["content"])) for r in reversed(rows)]

    # -- tasks ----------------------------------------------------------------

    def create_task(self, objective, model):
        tid = "task_" + uuid.uuid4().hex[:12]
        now = time.time()
        self._exec("INSERT INTO tasks (id, objective, status, model, created, updated, steps, messages) "
                   "VALUES (?, ?, 'queued', ?, ?, ?, '[]', '[]')", (tid, objective, model, now, now))
        return tid

    def update_task(self, tid, **fields):
        if not fields:
            return
        for k in ("steps", "messages"):
            if k in fields and not isinstance(fields[k], str):
                fields[k] = json.dumps(scrub(fields[k]), ensure_ascii=False)
        fields["updated"] = time.time()
        cols = ", ".join("%s=?" % k for k in fields)
        self._exec("UPDATE tasks SET %s WHERE id=?" % cols, list(fields.values()) + [tid])

    def task(self, tid, with_messages=False):
        rows = self._all("SELECT * FROM tasks WHERE id=?", (tid,))
        if not rows:
            return None
        t = rows[0]
        t["steps"] = json.loads(t["steps"] or "[]")
        msgs = json.loads(t.pop("messages") or "[]")
        if with_messages:
            t["messages"] = msgs
        return t

    def tasks(self, status=None, limit=50):
        if status:
            rows = self._all("SELECT id FROM tasks WHERE status=? ORDER BY created DESC LIMIT ?", (status, limit))
        else:
            rows = self._all("SELECT id FROM tasks ORDER BY created DESC LIMIT ?", (limit,))
        return [self.task(r["id"]) for r in rows]

    def add_event(self, tid, kind, data):
        self._exec("INSERT INTO task_events (task_id, ts, kind, data) VALUES (?, ?, ?, ?)",
                   (tid, time.time(), kind, json.dumps(scrub(data), ensure_ascii=False)[:20000]))

    def events(self, tid, limit=200):
        rows = self._all("SELECT ts, kind, data FROM task_events WHERE task_id=? ORDER BY id DESC LIMIT ?",
                         (tid, limit))
        return [dict(r, data=json.loads(r["data"])) for r in reversed(rows)]

    def save_checkpoint(self, tid, name, messages, steps):
        self._exec("INSERT OR REPLACE INTO checkpoints (task_id, name, ts, messages, steps) VALUES (?, ?, ?, ?, ?)",
                   (tid, name, time.time(), json.dumps(scrub(messages)), json.dumps(steps)))

    def checkpoint(self, tid, name):
        rows = self._all("SELECT * FROM checkpoints WHERE task_id=? AND name=?", (tid, name))
        if not rows:
            return None
        return {"messages": json.loads(rows[0]["messages"]), "steps": json.loads(rows[0]["steps"]),
                "ts": rows[0]["ts"]}

    # -- knowledge ------------------------------------------------------------

    def add_knowledge(self, kind, key, text):
        if kind not in KNOWLEDGE_KINDS:
            raise ValueError("kind must be one of " + ", ".join(KNOWLEDGE_KINDS))
        text = scrub(" ".join(str(text).split()))[:1500]
        key = scrub(str(key))[:200]
        existing = self._all("SELECT id FROM knowledge WHERE kind=? AND key=? AND text=?", (kind, key, text))
        if existing:
            self._exec("UPDATE knowledge SET ts=?, uses=uses+1 WHERE id=?", (time.time(), existing[0]["id"]))
            return existing[0]["id"]
        return self._exec("INSERT INTO knowledge (kind, key, text, ts) VALUES (?, ?, ?, ?)",
                          (kind, key, text, time.time())).lastrowid

    def search_knowledge(self, query, limit=6, kinds=None):
        q = _fts_query(query)
        if not q:
            return []
        rows = self._all("SELECT k.id, k.kind, k.key, k.text, k.ts FROM knowledge_fts f JOIN knowledge k "
                         "ON k.id=f.rowid WHERE knowledge_fts MATCH ? ORDER BY rank LIMIT ?", (q, limit * 3))
        if kinds:
            rows = [r for r in rows if r["kind"] in kinds]
        return rows[:limit]

    def similar_tasks(self, objective, limit=3):
        q = _fts_query(objective)
        if not q:
            return []
        return self._all("SELECT t.id, t.objective, t.status, t.result FROM tasks_fts f JOIN tasks t "
                         "ON t.rowid=f.rowid WHERE tasks_fts MATCH ? AND t.status IN ('completed','failed') "
                         "ORDER BY rank LIMIT ?", (q, limit))
