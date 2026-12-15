"""账号、会话，以及每个账号自己的自选、通知和模拟盘。行情样本不进库。"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def db_path() -> Path:
    raw = os.environ.get("ANALYST_DB", "").strip()
    if raw:
        return Path(raw)
    return ROOT / "data" / "analyst.db"


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS state (
            id INTEGER PRIMARY KEY,
            body TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY,
            username TEXT NOT NULL,
            username_key TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            salt TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            expires_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS user_state (
            user_id INTEGER PRIMARY KEY,
            body TEXT NOT NULL
        );
        """
    )
    return conn


def load_state() -> dict | None:
    """升级前的整库账本。只有还没有任何账号账本时，交给第一个注册的人。"""
    if not db_path().exists():
        return None
    try:
        with connect() as conn:
            row = conn.execute("SELECT body FROM state WHERE id = 1").fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    return json.loads(row["body"])


def save_state(state: dict) -> None:
    body = json.dumps(state, ensure_ascii=False)
    with connect() as conn:
        conn.execute(
            "INSERT INTO state (id, body) VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET body = excluded.body",
            (body,),
        )


def has_user_state() -> bool:
    with connect() as conn:
        row = conn.execute("SELECT 1 FROM user_state LIMIT 1").fetchone()
    return row is not None


def load_user_state(user_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT body FROM user_state WHERE user_id = ?", (user_id,)).fetchone()
    if row is None:
        return None
    return json.loads(row["body"])


def save_user_state(user_id: int, state: dict) -> None:
    body = json.dumps(state, ensure_ascii=False)
    with connect() as conn:
        conn.execute(
            "INSERT INTO user_state (user_id, body) VALUES (?, ?) ON CONFLICT(user_id) DO UPDATE SET body = excluded.body",
            (user_id, body),
        )


def list_user_ids() -> list[int]:
    with connect() as conn:
        rows = conn.execute("SELECT user_id FROM user_state ORDER BY user_id").fetchall()
    return [int(row["user_id"]) for row in rows]
