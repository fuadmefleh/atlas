"""Two-factor login for Atlas (both the Atlas API and the Ledger API).

Policy:
- Until 2FA is enabled, the bare API key works from anywhere (as before).
- Once enabled, the bare key only works from this server itself (loopback).
  Everyone else signs in with key + authenticator code (TOTP, RFC 6238) or a
  one-time recovery code, and gets a session token valid for SESSION_DAYS.
- Session tokens are sent exactly where the key used to go (X-API-Key header,
  `api_key` query, chat websocket), so existing clients need no other change.
- Sessions are bound to the API key they were issued under: rotating
  CHATTY_WEB_API_KEY signs every device out.

State lives in a small SQLite file shared by both server processes. Only
hashes of tokens and recovery codes are stored.
"""
import base64
import enum
import hashlib
import hmac
import ipaddress
import os
import secrets
import sqlite3
import struct
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

_REPO_ROOT = Path(__file__).resolve().parents[2]
DB_PATH = Path(os.getenv("ATLAS_AUTH_DB") or _REPO_ROOT / "data" / "security" / "auth.db")

SESSION_DAYS = 30
TOKEN_PREFIX = "atls_"
ISSUER = "Atlas"
STEP = 30
DIGITS = 6
RECOVERY_CODES = 8
_TOUCH_EVERY = 300  # seconds between last_used updates for a session


class Auth(enum.Enum):
    OK = "ok"
    BAD = "bad"
    NEEDS_2FA = "needs_2fa"  # right key, but from outside and 2FA is on


# ── storage ──────────────────────────────────────────────────────────────────

def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS totp (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            secret TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 0,
            last_counter INTEGER NOT NULL DEFAULT -1,
            created REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token_hash TEXT NOT NULL UNIQUE,
            key_fp TEXT NOT NULL,
            created REAL NOT NULL,
            expires REAL NOT NULL,
            last_used REAL NOT NULL,
            ip TEXT NOT NULL DEFAULT '',
            user_agent TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS recovery (
            code_hash TEXT PRIMARY KEY,
            used_at REAL
        );
        """
    )
    return conn


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _key_fp(api_key: str) -> str:
    return _sha("atlas-session-key:" + api_key)[:32]


# ── TOTP (RFC 6238, SHA1, 30s, 6 digits: what every authenticator app does) ──

def totp(secret: str, at: Optional[float] = None) -> str:
    return _hotp(secret, int((time.time() if at is None else at) // STEP))


def _hotp(secret: str, counter: int) -> str:
    key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    value = struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF
    return str(value % 10 ** DIGITS).zfill(DIGITS)


def _check_totp(conn: sqlite3.Connection, code: str) -> bool:
    """Accept the current step ±1 (clock drift); never the same step twice."""
    row = conn.execute("SELECT secret, last_counter FROM totp WHERE id = 1").fetchone()
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    if not row or len(code) != DIGITS:
        return False
    now = int(time.time() // STEP)
    for counter in (now - 1, now, now + 1):
        if counter > row["last_counter"] and hmac.compare_digest(_hotp(row["secret"], counter), code):
            conn.execute("UPDATE totp SET last_counter = ? WHERE id = 1", (counter,))
            conn.commit()
            return True
    return False


def _check_recovery(conn: sqlite3.Connection, code: str) -> bool:
    norm = "".join(ch for ch in (code or "").lower() if ch.isalnum())
    if len(norm) != 10:
        return False
    cur = conn.execute("UPDATE recovery SET used_at = ? WHERE code_hash = ? AND used_at IS NULL",
                       (time.time(), _sha(norm)))
    conn.commit()
    return cur.rowcount == 1


# ── enrollment ───────────────────────────────────────────────────────────────

def is_enabled() -> bool:
    conn = _connect()
    try:
        row = conn.execute("SELECT enabled FROM totp WHERE id = 1").fetchone()
        return bool(row and row["enabled"])
    finally:
        conn.close()


def begin_setup(account: str = "Atlas") -> Dict[str, str]:
    """New pending secret (replaces any unconfirmed one). Refused while enabled."""
    if is_enabled():
        raise ValueError("Two-factor login is already on. Turn it off first to re-enroll.")
    secret = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
    conn = _connect()
    try:
        conn.execute("INSERT OR REPLACE INTO totp (id, secret, enabled, last_counter, created) "
                     "VALUES (1, ?, 0, -1, ?)", (secret, time.time()))
        conn.commit()
    finally:
        conn.close()
    uri = (f"otpauth://totp/{quote(ISSUER)}:{quote(account)}?secret={secret}"
           f"&issuer={quote(ISSUER)}&algorithm=SHA1&digits={DIGITS}&period={STEP}")
    return {"secret": secret, "otpauth_uri": uri}


def confirm_setup(code: str) -> List[str]:
    """Turn 2FA on once the app produces a valid code; returns fresh recovery codes."""
    conn = _connect()
    try:
        row = conn.execute("SELECT enabled FROM totp WHERE id = 1").fetchone()
        if not row:
            raise ValueError("Start setup first.")
        if row["enabled"]:
            raise ValueError("Two-factor login is already on.")
        if not _check_totp(conn, code):
            raise ValueError("That code didn't match. Check the phone's clock and try the newest code.")
        codes = [secrets.token_hex(5) for _ in range(RECOVERY_CODES)]  # 10 hex chars each
        conn.execute("DELETE FROM recovery")
        conn.executemany("INSERT INTO recovery (code_hash) VALUES (?)", [(_sha(c),) for c in codes])
        conn.execute("UPDATE totp SET enabled = 1 WHERE id = 1")
        conn.commit()
        return [f"{c[:5]}-{c[5:]}" for c in codes]
    finally:
        conn.close()


def disable(code: str) -> None:
    """Turn 2FA off; needs a current authenticator code or a recovery code."""
    conn = _connect()
    try:
        if not is_enabled():
            return
        if not (_check_totp(conn, code) or _check_recovery(conn, code)):
            raise ValueError("That code didn't match.")
        conn.execute("DELETE FROM totp")
        conn.execute("DELETE FROM recovery")
        conn.commit()
    finally:
        conn.close()


def status() -> Dict[str, Any]:
    conn = _connect()
    try:
        row = conn.execute("SELECT enabled, created FROM totp WHERE id = 1").fetchone()
        left = conn.execute("SELECT COUNT(*) FROM recovery WHERE used_at IS NULL").fetchone()[0]
        enabled = bool(row and row["enabled"])
        return {"enabled": enabled, "enabled_since": row["created"] if enabled else None,
                "recovery_codes_left": left if enabled else 0}
    finally:
        conn.close()


# ── sessions ─────────────────────────────────────────────────────────────────

def create_session(ip: str, user_agent: str, api_key: str) -> str:
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    now = time.time()
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO sessions (token_hash, key_fp, created, expires, last_used, ip, user_agent) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_sha(token), _key_fp(api_key), now, now + SESSION_DAYS * 86400, now, ip, (user_agent or "")[:300]),
        )
        conn.execute("DELETE FROM sessions WHERE expires < ?", (now,))
        conn.commit()
    finally:
        conn.close()
    return token


def session_id(token: str) -> Optional[int]:
    if not token.startswith(TOKEN_PREFIX):
        return None
    conn = _connect()
    try:
        row = conn.execute("SELECT id FROM sessions WHERE token_hash = ?", (_sha(token),)).fetchone()
        return row["id"] if row else None
    finally:
        conn.close()


def _check_session(token: str, api_key: str, ip: str) -> bool:
    now = time.time()
    conn = _connect()
    try:
        row = conn.execute("SELECT id, key_fp, expires, last_used FROM sessions WHERE token_hash = ?",
                           (_sha(token),)).fetchone()
        if not row or row["expires"] < now or not hmac.compare_digest(row["key_fp"], _key_fp(api_key)):
            return False
        if now - row["last_used"] > _TOUCH_EVERY:
            conn.execute("UPDATE sessions SET last_used = ?, ip = ? WHERE id = ?", (now, ip, row["id"]))
            conn.commit()
        return True
    finally:
        conn.close()


def list_sessions() -> List[Dict[str, Any]]:
    conn = _connect()
    try:
        return [dict(r) for r in conn.execute(
            "SELECT id, created, expires, last_used, ip, user_agent FROM sessions "
            "WHERE expires >= ? ORDER BY last_used DESC", (time.time(),))]
    finally:
        conn.close()


def revoke_session(sid: int) -> bool:
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM sessions WHERE id = ?", (sid,))
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def revoke_all_sessions(except_id: Optional[int] = None) -> int:
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM sessions WHERE id IS NOT ?", (except_id,))
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


# ── the policy ───────────────────────────────────────────────────────────────

def is_loopback(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_loopback
    except ValueError:
        return False


def authorize(provided: str, api_key: str, ip: str) -> Auth:
    """Decide one request. `api_key` is the configured key (never empty here)."""
    if not provided or not api_key:
        return Auth.BAD
    if provided.startswith(TOKEN_PREFIX):
        return Auth.OK if _check_session(provided, api_key, ip) else Auth.BAD
    if not hmac.compare_digest(provided, api_key):
        return Auth.BAD
    if is_loopback(ip) or not is_enabled():
        return Auth.OK
    return Auth.NEEDS_2FA


def login(provided_key: str, api_key: str, code: str, ip: str, user_agent: str) -> Optional[str]:
    """Key (+ code when 2FA is on) -> new session token, or None."""
    if not api_key or not provided_key or not hmac.compare_digest(provided_key, api_key):
        return None
    if is_enabled():
        conn = _connect()
        try:
            if not (_check_totp(conn, code) or _check_recovery(conn, code)):
                return None
        finally:
            conn.close()
    return create_session(ip, user_agent, api_key)
