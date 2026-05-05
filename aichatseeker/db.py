import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    id INTEGER PRIMARY KEY,
    kind TEXT,
    title TEXT,
    username TEXT,
    last_msg_id INTEGER DEFAULT 0,
    last_fetched_at TEXT,
    active INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS messages (
    chat_id INTEGER NOT NULL,
    msg_id INTEGER NOT NULL,
    date TEXT NOT NULL,
    sender_id INTEGER,
    sender_name TEXT,
    sender_username TEXT,
    text TEXT,
    has_media INTEGER DEFAULT 0,
    media_type TEXT,
    views INTEGER,
    forwards INTEGER,
    reply_to INTEGER,
    link TEXT,
    PRIMARY KEY (chat_id, msg_id)
);
CREATE INDEX IF NOT EXISTS idx_messages_date ON messages(date);
CREATE INDEX IF NOT EXISTS idx_messages_chat_date ON messages(chat_id, date);

CREATE TABLE IF NOT EXISTS state (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS summaries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    for_date TEXT NOT NULL,
    created_at TEXT NOT NULL,
    chat_count INTEGER,
    message_count INTEGER,
    summary_text TEXT,
    model TEXT
);
CREATE INDEX IF NOT EXISTS idx_summaries_date ON summaries(for_date);
"""


def _connect():
    conn = sqlite3.connect(str(config.DB_PATH), isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.row_factory = sqlite3.Row
    return conn


def init():
    with _connect() as c:
        c.executescript(SCHEMA)


@contextmanager
def conn():
    c = _connect()
    try:
        yield c
    finally:
        c.close()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def upsert_chat(chat_id: int, kind: str, title: str, username: str | None):
    with conn() as c:
        c.execute(
            """INSERT INTO chats(id, kind, title, username, active)
               VALUES(?, ?, ?, ?, 1)
               ON CONFLICT(id) DO UPDATE SET
                 kind=excluded.kind, title=excluded.title,
                 username=excluded.username, active=1""",
            (chat_id, kind, title, username),
        )


def deactivate_chats_except(active_ids: list[int]):
    with conn() as c:
        placeholders = ",".join("?" * len(active_ids)) if active_ids else "NULL"
        c.execute(f"UPDATE chats SET active=0 WHERE id NOT IN ({placeholders})", active_ids)


def get_last_msg_id(chat_id: int) -> int:
    with conn() as c:
        r = c.execute("SELECT last_msg_id FROM chats WHERE id=?", (chat_id,)).fetchone()
        return r["last_msg_id"] if r else 0


def set_last_msg_id(chat_id: int, msg_id: int):
    with conn() as c:
        c.execute(
            "UPDATE chats SET last_msg_id=?, last_fetched_at=? WHERE id=?",
            (msg_id, now_iso(), chat_id),
        )


def insert_messages(rows: list[dict]):
    if not rows:
        return
    with conn() as c:
        c.executemany(
            """INSERT OR IGNORE INTO messages
               (chat_id, msg_id, date, sender_id, sender_name, sender_username,
                text, has_media, media_type, views, forwards, reply_to, link)
               VALUES (:chat_id, :msg_id, :date, :sender_id, :sender_name, :sender_username,
                       :text, :has_media, :media_type, :views, :forwards, :reply_to, :link)""",
            rows,
        )


def get_active_chats() -> list[sqlite3.Row]:
    with conn() as c:
        return c.execute("SELECT * FROM chats WHERE active=1 ORDER BY title").fetchall()


def messages_in_range(since_utc_iso: str, until_utc_iso: str) -> list[sqlite3.Row]:
    with conn() as c:
        return c.execute(
            """SELECT m.*, ch.title AS chat_title, ch.username AS chat_username, ch.kind AS chat_kind
               FROM messages m JOIN chats ch ON ch.id = m.chat_id
               WHERE m.date >= ? AND m.date < ?
                 AND ch.kind != 'bot'
               ORDER BY m.chat_id, m.date""",
            (since_utc_iso, until_utc_iso),
        ).fetchall()


def get_state(key: str, default: str | None = None) -> str | None:
    with conn() as c:
        r = c.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default


def set_state(key: str, value: str):
    with conn() as c:
        c.execute(
            "INSERT INTO state(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


def save_summary(for_date: str, chat_count: int, message_count: int, summary_text: str, model: str):
    with conn() as c:
        c.execute(
            """INSERT INTO summaries(for_date, created_at, chat_count, message_count, summary_text, model)
               VALUES(?, ?, ?, ?, ?, ?)""",
            (for_date, now_iso(), chat_count, message_count, summary_text, model),
        )
