"""问询会话的本地持久化（Past_data/inquiry.sqlite3）。

会话、消息、报告引用分表存：
- refs 按报告键（run:<id> / lib:<来源>:<报告>）建索引，任何一份相关报告都能找回会话；
  从会话里移除的材料只标记 active=0，历史回看和「相关会话」查询仍然认得它。
- 消息的 payload 保存当时实际用到的材料（含文件版本哈希）、引用、未知项和实验草稿，
  之后材料更新也不会改写旧回答的依据。
"""

import json
from pathlib import Path
import sqlite3
import threading
import time
import uuid

SCOPES = ("attached", "versions", "library")

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS sessions (
        id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', scope TEXT NOT NULL DEFAULT 'attached',
        created REAL NOT NULL, updated REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS refs (
        session_id TEXT NOT NULL, key TEXT NOT NULL, ref TEXT NOT NULL, position INTEGER NOT NULL,
        active INTEGER NOT NULL DEFAULT 1, added REAL NOT NULL, PRIMARY KEY (session_id, key))""",
    "CREATE INDEX IF NOT EXISTS refs_by_key ON refs(key)",
    """CREATE TABLE IF NOT EXISTS messages (
        id TEXT PRIMARY KEY, session_id TEXT NOT NULL, seq INTEGER NOT NULL, role TEXT NOT NULL,
        text TEXT NOT NULL, payload TEXT NOT NULL, created REAL NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS messages_by_session ON messages(session_id, seq)",
)


def _new_id(prefix):
    return prefix + uuid.uuid4().hex[:16]


class InquiryStore:
    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._ready = False

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        if not self._ready:
            for statement in _SCHEMA:
                db.execute(statement)
            db.commit()
            self._ready = True
        return db

    def _run(self, fn):
        with self._lock:
            db = self._connect()
            try:
                result = fn(db)
                db.commit()
                return result
            finally:
                db.close()

    # ---------------------------------------------------------------- 会话
    def create(self, *, title="", scope="attached", refs=()):
        now = time.time()
        session_id = _new_id("q")

        def op(db):
            db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?)",
                       (session_id, str(title or "")[:120], scope if scope in SCOPES else "attached", now, now))
            for i, ref in enumerate(refs):
                db.execute("INSERT OR REPLACE INTO refs VALUES (?, ?, ?, ?, 1, ?)",
                           (session_id, ref["key"], json.dumps(ref, ensure_ascii=False), i, now))
        self._run(op)
        return session_id

    def exists(self, session_id):
        return bool(self._run(lambda db: db.execute("SELECT 1 FROM sessions WHERE id=?", (session_id,)).fetchone()))

    def get(self, session_id):
        def op(db):
            row = db.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
            if not row:
                raise KeyError(session_id)
            refs = [{**json.loads(r["ref"]), "active": bool(r["active"])}
                    for r in db.execute("SELECT * FROM refs WHERE session_id=? ORDER BY position", (session_id,))]
            messages = [{"id": m["id"], "role": m["role"], "text": m["text"], "created": m["created"],
                         **json.loads(m["payload"])}
                        for m in db.execute("SELECT * FROM messages WHERE session_id=? ORDER BY seq", (session_id,))]
            return {"id": row["id"], "title": row["title"], "scope": row["scope"],
                    "created": row["created"], "updated": row["updated"], "refs": refs, "messages": messages}
        return self._run(op)

    def list(self, *, ref_key=None, limit=200):
        def op(db):
            if ref_key:
                rows = db.execute("""SELECT s.* FROM sessions s WHERE s.id IN (SELECT session_id FROM refs WHERE key=?)
                                     ORDER BY s.updated DESC LIMIT ?""", (ref_key, limit)).fetchall()
            else:
                rows = db.execute("SELECT * FROM sessions ORDER BY updated DESC LIMIT ?", (limit,)).fetchall()
            out = []
            for row in rows:
                refs = [json.loads(r["ref"]) for r in db.execute(
                    "SELECT ref FROM refs WHERE session_id=? AND active=1 ORDER BY position", (row["id"],))]
                count, = db.execute("SELECT COUNT(*) FROM messages WHERE session_id=? AND role!='event'",
                                    (row["id"],)).fetchone()
                last = db.execute("SELECT text FROM messages WHERE session_id=? AND role='user' ORDER BY seq DESC LIMIT 1",
                                  (row["id"],)).fetchone()
                out.append({"id": row["id"], "title": row["title"], "scope": row["scope"], "updated": row["updated"],
                            "created": row["created"], "messages": count, "last_question": last["text"][:160] if last else "",
                            "refs": [{"key": r["key"], "title": r.get("title", ""), "label": r.get("label", "")} for r in refs]})
            return out
        return self._run(op)

    def update(self, session_id, *, title=None, scope=None):
        def op(db):
            if not db.execute("SELECT 1 FROM sessions WHERE id=?", (session_id,)).fetchone():
                raise KeyError(session_id)
            if title is not None:
                db.execute("UPDATE sessions SET title=? WHERE id=?", (str(title)[:120], session_id))
            if scope is not None and scope in SCOPES:
                db.execute("UPDATE sessions SET scope=? WHERE id=?", (scope, session_id))
        self._run(op)

    def delete(self, session_id):
        def op(db):
            db.execute("DELETE FROM refs WHERE session_id=?", (session_id,))
            db.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
            return db.execute("DELETE FROM sessions WHERE id=?", (session_id,)).rowcount
        if not self._run(op):
            raise KeyError(session_id)

    # ---------------------------------------------------------------- 材料
    def add_ref(self, session_id, ref):
        now = time.time()

        def op(db):
            if not db.execute("SELECT 1 FROM sessions WHERE id=?", (session_id,)).fetchone():
                raise KeyError(session_id)
            row = db.execute("SELECT position FROM refs WHERE session_id=? AND key=?", (session_id, ref["key"])).fetchone()
            if row:
                db.execute("UPDATE refs SET ref=?, active=1 WHERE session_id=? AND key=?",
                           (json.dumps(ref, ensure_ascii=False), session_id, ref["key"]))
            else:
                position, = db.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM refs WHERE session_id=?",
                                       (session_id,)).fetchone()
                db.execute("INSERT INTO refs VALUES (?, ?, ?, ?, 1, ?)",
                           (session_id, ref["key"], json.dumps(ref, ensure_ascii=False), position, now))
            db.execute("UPDATE sessions SET updated=? WHERE id=?", (now, session_id))
        self._run(op)

    def remove_ref(self, session_id, key):
        def op(db):
            if not db.execute("UPDATE refs SET active=0 WHERE session_id=? AND key=?", (session_id, key)).rowcount:
                raise KeyError(key)
        self._run(op)

    # ---------------------------------------------------------------- 消息
    def add_messages(self, session_id, messages, *, title=None):
        now = time.time()
        ids = []

        def op(db):
            if not db.execute("SELECT 1 FROM sessions WHERE id=?", (session_id,)).fetchone():
                raise KeyError(session_id)
            seq, = db.execute("SELECT COALESCE(MAX(seq), -1) + 1 FROM messages WHERE session_id=?", (session_id,)).fetchone()
            for i, message in enumerate(messages):
                message_id = _new_id("m")
                payload = {k: v for k, v in message.items() if k not in ("role", "text")}
                db.execute("INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (message_id, session_id, seq + i, message["role"], message.get("text") or "",
                            json.dumps(payload, ensure_ascii=False), now))
                ids.append(message_id)
            if title:
                db.execute("UPDATE sessions SET title=? WHERE id=? AND title=''", (str(title)[:120], session_id))
            db.execute("UPDATE sessions SET updated=? WHERE id=?", (now, session_id))
        self._run(op)
        return ids

    def message(self, session_id, message_id):
        def op(db):
            row = db.execute("SELECT * FROM messages WHERE id=? AND session_id=?", (message_id, session_id)).fetchone()
            if not row:
                raise KeyError(message_id)
            return {"id": row["id"], "role": row["role"], "text": row["text"], **json.loads(row["payload"])}
        return self._run(op)

    def update_payload(self, message_id, payload):
        self._run(lambda db: db.execute("UPDATE messages SET payload=? WHERE id=?",
                                        (json.dumps(payload, ensure_ascii=False), message_id)))
