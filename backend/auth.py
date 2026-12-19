"""用户名密码。密码只以 PBKDF2 摘要入库，会话令牌只以 SHA-256 入库。"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time

from backend.store import connect, is_unique_violation

COOKIE = "analyst_session"
SESSION_SECONDS = 14 * 24 * 3600
ITERATIONS = 120_000
USERNAME = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fff]{2,32}$")


def validate_username(username: str) -> str:
    name = username.strip()
    if not USERNAME.match(name):
        raise ValueError("用户名用 2 到 32 位字母、数字、下划线或汉字")
    return name


def validate_password(password: str) -> str:
    if not isinstance(password, str) or not 8 <= len(password) <= 128:
        raise ValueError("密码需要 8 到 128 位")
    return password


def _digest(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS)


def _password_ok(password: str, salt_hex: str | None, hash_hex: str | None) -> bool:
    salt = bytes.fromhex(salt_hex) if salt_hex else b"0123456789abcdef"
    digest = _digest(password, salt)
    expected = bytes.fromhex(hash_hex) if hash_hex else b"\x00" * len(digest)
    return hmac.compare_digest(digest, expected) and hash_hex is not None


def _row_get(row, key: str):
    if row is None:
        return None
    if isinstance(row, dict):
        return row[key]
    try:
        return row[key]
    except (TypeError, KeyError):
        return row[0]


def register_user(username: str, password: str) -> dict:
    name = validate_username(username)
    secret = validate_password(password)
    salt = secrets.token_bytes(16)
    digest = _digest(secret, salt).hex()
    created = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    try:
        with connect() as conn:
            row = conn.execute(
                """
                INSERT INTO users (username, username_key, password_hash, salt, created_at)
                VALUES (?, ?, ?, ?, ?)
                RETURNING id
                """,
                (name, name.casefold(), digest, salt.hex(), created),
            ).fetchone()
            user_id = int(_row_get(row, "id"))
    except Exception as exc:
        if is_unique_violation(exc):
            raise ValueError("这个用户名已经注册") from exc
        raise
    return {"id": user_id, "username": name}


def authenticate(username: str, password: str) -> dict | None:
    name = username.strip()
    secret = password if isinstance(password, str) else ""
    with connect() as conn:
        row = conn.execute(
            "SELECT id, username, password_hash, salt FROM users WHERE username_key = ?",
            (name.casefold(),),
        ).fetchone()
    if row is None or not _password_ok(secret, _row_get(row, "salt"), _row_get(row, "password_hash")):
        return None
    return {"id": int(_row_get(row, "id")), "username": _row_get(row, "username")}


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def open_session(user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    expires = int(time.time()) + SESSION_SECONDS
    with connect() as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (int(time.time()),))
        conn.execute(
            "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (_token_hash(token), user_id, expires),
        )
    return token


def close_session(token: str | None) -> None:
    if not token:
        return
    with connect() as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))


def user_from_token(token: str | None) -> dict | None:
    if not token:
        return None
    now = int(time.time())
    with connect() as conn:
        row = conn.execute(
            """
            SELECT users.id, users.username, sessions.expires_at
            FROM sessions JOIN users ON users.id = sessions.user_id
            WHERE sessions.token_hash = ?
            """,
            (_token_hash(token),),
        ).fetchone()
        if row is None:
            return None
        if int(_row_get(row, "expires_at")) <= now:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))
            return None
    return {"id": int(_row_get(row, "id")), "username": _row_get(row, "username")}
