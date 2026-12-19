"""账号、会话，以及每个账号自己的自选、通知和模拟盘。行情样本不进库。

本地开发默认 SQLite（ANALYST_DB 或 data/analyst.db）。
发布环境读 DATABASE_URL 走 Postgres（cursor-app.json 声明），磁盘不可写。
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parent.parent

_SCHEMA_SQLITE = """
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
CREATE TABLE IF NOT EXISTS market_cache (
    id INTEGER PRIMARY KEY,
    body TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

_SCHEMA_PG = """
CREATE TABLE IF NOT EXISTS state (
    id INTEGER PRIMARY KEY,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    username TEXT NOT NULL,
    username_key TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    expires_at BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS user_state (
    user_id INTEGER PRIMARY KEY,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS market_cache (
    id INTEGER PRIMARY KEY,
    body TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def database_url() -> str:
    return os.environ.get("DATABASE_URL", "").strip()


def using_postgres() -> bool:
    return bool(database_url())


def is_unique_violation(exc: BaseException) -> bool:
    if isinstance(exc, sqlite3.IntegrityError):
        return True
    try:
        from psycopg import errors as pg_errors

        return isinstance(exc, pg_errors.UniqueViolation)
    except Exception:
        return "unique" in str(exc).lower() or "duplicate" in str(exc).lower()


def db_path() -> Path:
    raw = os.environ.get("ANALYST_DB", "").strip()
    if raw:
        return Path(raw)
    preferred = ROOT / "data" / "analyst.db"
    published = bool(os.environ.get("CURSOR_APP_ID", "").strip())
    if published and not using_postgres():
        raise RuntimeError(
            "DATABASE_URL is not set: declare the database in cursor-app.json and publish again"
        )
    try:
        preferred.parent.mkdir(parents=True, exist_ok=True)
        probe = preferred.parent / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return preferred
    except OSError:
        fallback = Path(os.environ.get("TMPDIR") or "/tmp") / "stock-analyst" / "analyst.db"
        fallback.parent.mkdir(parents=True, exist_ok=True)
        return fallback


class _Db:
    """统一 ? 占位符；Postgres 用 %s。行用下标或列名取。"""

    def __init__(self, conn: Any, kind: str):
        self._conn = conn
        self.kind = kind

    def execute(self, sql: str, params: tuple | list = ()):
        if self.kind == "pg":
            sql = sql.replace("?", "%s")
        cur = self._conn.execute(sql, params)
        return cur

    def commit(self) -> None:
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()


@contextmanager
def connect() -> Iterator[_Db]:
    if using_postgres():
        import psycopg
        from psycopg.rows import dict_row

        conn = psycopg.connect(database_url(), row_factory=dict_row)
        try:
            for stmt in (part.strip() for part in _SCHEMA_PG.split(";")):
                if stmt:
                    conn.execute(stmt)
            conn.commit()
            db = _Db(conn, "pg")
            yield db
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return

    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(_SCHEMA_SQLITE)
        db = _Db(conn, "sqlite")
        yield db
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def load_state() -> dict | None:
    """升级前的整库账本。只有还没有任何账号账本时，交给第一个注册的人。"""
    if not using_postgres() and not db_path().exists():
        return None
    try:
        with connect() as conn:
            row = conn.execute("SELECT body FROM state WHERE id = 1").fetchone()
    except (sqlite3.OperationalError, OSError, RuntimeError):
        return None
    if row is None:
        return None
    body = row["body"] if not isinstance(row, tuple) else row[0]
    return json.loads(body)


def save_state(state: dict) -> None:
    body = json.dumps(state, ensure_ascii=False)
    with connect() as conn:
        conn.execute(
            "INSERT INTO state (id, body) VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET body = excluded.body",
            (body,),
        )


def has_user_state() -> bool:
    with connect() as conn:
        row = conn.execute("SELECT 1 AS ok FROM user_state LIMIT 1").fetchone()
    return row is not None


def load_user_state(user_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT body FROM user_state WHERE user_id = ?", (user_id,)).fetchone()
    if row is None:
        return None
    body = row["body"] if not isinstance(row, tuple) else row[0]
    return json.loads(body)


def save_user_state(user_id: int, state: dict) -> None:
    body = json.dumps(state, ensure_ascii=False)
    with connect() as conn:
        conn.execute(
            "INSERT INTO user_state (user_id, body) VALUES (?, ?) ON CONFLICT(user_id) DO UPDATE SET body = excluded.body",
            (user_id, body),
        )


def load_market_cache() -> dict | None:
    try:
        with connect() as conn:
            row = conn.execute("SELECT body FROM market_cache WHERE id = 1").fetchone()
    except Exception:
        return None
    if row is None:
        return None
    body = row["body"] if not isinstance(row, tuple) else row[0]
    try:
        payload = json.loads(body)
    except (TypeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def save_market_cache(payload: dict) -> None:
    body = json.dumps(payload, ensure_ascii=False)
    stamp = __import__("time").strftime("%Y-%m-%dT%H:%M:%SZ", __import__("time").gmtime())
    with connect() as conn:
        conn.execute(
            "INSERT INTO market_cache (id, body, updated_at) VALUES (1, ?, ?) ON CONFLICT(id) DO UPDATE SET body = excluded.body, updated_at = excluded.updated_at",
            (body, stamp),
        )


def list_user_ids() -> list[int]:
    with connect() as conn:
        rows = conn.execute("SELECT user_id FROM user_state ORDER BY user_id").fetchall()
    out: list[int] = []
    for row in rows:
        out.append(int(row["user_id"] if not isinstance(row, tuple) else row[0]))
    return out
