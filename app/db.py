import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = os.getenv("DB_PATH", "ndr_agent.db")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_connection(db_path: str | None = None) -> sqlite3.Connection:
    path = db_path or DEFAULT_DB_PATH
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl};")


def init_db(db_path: str | None = None) -> None:
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS shipments (
                awb TEXT PRIMARY KEY,
                ndr_id TEXT,
                brand TEXT,
                reason_code TEXT,
                status TEXT DEFAULT 'open',
                customer_lang TEXT,
                opted_out INTEGER DEFAULT 0,
                human_takeover INTEGER DEFAULT 0,
                raw_json TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                awb TEXT NOT NULL,
                tms_api_key TEXT NOT NULL,
                state TEXT DEFAULT 'active',
                detected_lang TEXT,
                pending_action_json TEXT,
                reminder_sent INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL,
                sender TEXT NOT NULL,
                text_redacted TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tms_write_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                awb TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                idempotency_key TEXT NOT NULL UNIQUE,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL,
                response_json TEXT,
                attempt_count INTEGER DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS timeline_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                awb TEXT NOT NULL,
                conversation_id TEXT,
                event_type TEXT NOT NULL,
                detail_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_timeline_awb ON timeline_events(awb, id);
            CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id, id);
            CREATE INDEX IF NOT EXISTS idx_attempts_awb ON tms_write_attempts(awb, id);
            """
        )
        _ensure_column(conn, "conversations", "reminder_sent", "INTEGER DEFAULT 0")
        _ensure_column(conn, "tms_write_attempts", "attempt_count", "INTEGER DEFAULT 1")


def log_timeline_event(
    awb: str,
    event_type: str,
    detail: dict[str, Any],
    conversation_id: str | None = None,
    db_path: str | None = None,
) -> None:
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO timeline_events (awb, conversation_id, event_type, detail_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (awb, conversation_id, event_type, json.dumps(detail, ensure_ascii=False), _now_iso()),
        )


def fetch_timeline_events(awb: str, db_path: str | None = None) -> list[dict[str, Any]]:
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, awb, conversation_id, event_type, detail_json, created_at
            FROM timeline_events
            WHERE awb = ?
            ORDER BY id ASC
            """,
            (awb,),
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        try:
            item["detail"] = json.loads(item["detail_json"])
        except ValueError:
            item["detail"] = {"raw": item["detail_json"]}
        out.append(item)
    return out