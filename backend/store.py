"""自选、通知和模拟盘的本地账本。行情样本每次按种子重算，不写进库。"""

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


def load_state() -> dict | None:
    path = db_path()
    if not path.exists():
        return None
    try:
        with sqlite3.connect(path) as conn:
            row = conn.execute("SELECT body FROM state WHERE id = 1").fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    return json.loads(row[0])


def save_state(state: dict) -> None:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(state, ensure_ascii=False)
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY, body TEXT NOT NULL)")
        conn.execute("INSERT INTO state (id, body) VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET body = excluded.body", (body,))
