"""Access log for the dashboard APIs, used to spot break-in attempts.

Both API processes (the Atlas web API on :8016 and the order explorer on
:8015) record every request here: who (client IP), what (method + path, with
secrets redacted), the outcome (status) and how the API key check went. The
Security page reads it back.

The useful signals:
  * failed key checks ("bad_key") and lockouts = someone guessing the key;
  * a *successful* key check from an address the owner hasn't marked as theirs
    = the key may be in someone else's hands.

Storage is one SQLite file (WAL, safe to share between the two processes).
Writes go through a background thread so logging never blocks a request.
Rows older than RETENTION_DAYS are pruned.

Deliberately dependency-free (stdlib only) so the order explorer backend can
import it without pulling in the rest of the Atlas web package.
"""

from __future__ import annotations

import ipaddress
import os
import queue
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qsl, urlencode

_REPO_ROOT = Path(__file__).resolve().parents[2]
DB_PATH = Path(os.getenv("ATLAS_ACCESS_LOG_DB") or _REPO_ROOT / "data" / "security" / "access_log.db")
RETENTION_DAYS = 90

# Key-check outcomes stored in requests.auth (NULL = endpoint needs no key).
AUTH_OK, AUTH_BAD, AUTH_MISSING, AUTH_LOCKED = "ok", "bad_key", "no_key", "locked"

_SECRET_PARAMS = {"api_key", "apikey", "key", "token", "access_token", "password", "secret"}
_LOOPBACK = {"127.0.0.1", "::1", "localhost"}
_LOCAL_NETS = [ipaddress.ip_network(n) for n in
               ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7")]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    app TEXT NOT NULL,
    ip TEXT NOT NULL,
    method TEXT,
    path TEXT,
    status INTEGER,
    auth TEXT,
    user_agent TEXT,
    ms INTEGER
);
CREATE INDEX IF NOT EXISTS idx_requests_ts ON requests(ts);
CREATE INDEX IF NOT EXISTS idx_requests_ip ON requests(ip, ts);
CREATE INDEX IF NOT EXISTS idx_requests_auth ON requests(auth, ts);
CREATE TABLE IF NOT EXISTS trusted_ips (
    ip TEXT PRIMARY KEY,
    label TEXT,
    added_at TEXT NOT NULL
);
"""


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(_SCHEMA)
    return conn


# ── Who is calling ─────────────────────────────────────────────────────────


def client_ip(request: Any) -> str:
    """The real client address.

    Forwarding headers are only believed when the direct peer is this machine
    (nginx or `vite preview`'s proxy). Anyone hitting a port directly gets
    their socket address recorded, so they can't hide behind a forged header.
    X-Forwarded-For's *last* entry is the one the local proxy appended, so it
    is preferred over X-Real-IP, which a client could send through vite.
    """
    peer = request.client.host if getattr(request, "client", None) else ""
    if peer in _LOOPBACK:
        fwd = request.headers.get("x-forwarded-for", "")
        last = fwd.split(",")[-1].strip() if fwd else ""
        return last or request.headers.get("x-real-ip", "").strip() or peer
    return peer or "unknown"


def is_local(ip: str) -> bool:
    """Loopback / private-network addresses (this machine or the home LAN)."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if getattr(addr, "ipv4_mapped", None):
        addr = addr.ipv4_mapped
    # Explicit home-network ranges: ipaddress.is_private also covers
    # documentation/reserved blocks, which are outside addresses for our purpose.
    return addr.is_loopback or addr.is_link_local or any(addr in n for n in _LOCAL_NETS)


def redact_path(path: str, query: str = "") -> str:
    """Path plus query string with secret-looking parameter values masked."""
    if not query:
        return path
    pairs = [(k, "***" if k.lower() in _SECRET_PARAMS else v)
             for k, v in parse_qsl(query, keep_blank_values=True)]
    return f"{path}?{urlencode(pairs, safe='*/:,')}"


# ── Writing ────────────────────────────────────────────────────────────────

_queue: "queue.SimpleQueue[tuple]" = queue.SimpleQueue()
_writer_lock = threading.Lock()
_writer: Optional[threading.Thread] = None
_idle = threading.Event()


def _write_loop() -> None:
    last_prune = 0.0
    while True:
        rows = [_queue.get()]
        try:
            while len(rows) < 500:
                rows.append(_queue.get_nowait())
        except queue.Empty:
            pass
        try:
            conn = _connect()  # per batch: cheap, and follows DB_PATH if it changes
            try:
                conn.executemany(
                    "INSERT INTO requests (ts, app, ip, method, path, status, auth, user_agent, ms) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
                if time.monotonic() - last_prune > 3600:
                    cutoff = (datetime.now() - timedelta(days=RETENTION_DAYS)).isoformat(timespec="seconds")
                    conn.execute("DELETE FROM requests WHERE ts < ?", (cutoff,))
                    last_prune = time.monotonic()
                conn.commit()
            finally:
                conn.close()
        except sqlite3.Error:
            pass  # never let logging take the API down; drop this batch
        if _queue.empty():
            _idle.set()
        time.sleep(0.5)  # batch up bursts


def record(app: str, ip: str, method: str, path: str, status: int,
           auth: Optional[str] = None, user_agent: str = "", ms: int = 0) -> None:
    """Queue one request for the log. Cheap; safe to call from async code."""
    global _writer
    if _writer is None:
        with _writer_lock:
            if _writer is None:
                _writer = threading.Thread(target=_write_loop, name="access-log", daemon=True)
                _writer.start()
    _idle.clear()
    _queue.put((datetime.now().isoformat(timespec="seconds"), app, ip, method,
                (path or "")[:500], status, auth, (user_agent or "")[:300], ms))


def record_request(app: str, request: Any, status: int, ms: int = 0) -> None:
    """record() for a Starlette request; reads the key outcome from request.state.auth."""
    state = getattr(request, "state", None)
    record(
        app, client_ip(request), getattr(request, "method", "WS"),
        redact_path(request.url.path, request.url.query), status,
        getattr(state, "auth", None) if state is not None else None,
        request.headers.get("user-agent", ""), ms,
    )


def flush(timeout: float = 5.0) -> None:
    """Wait until queued rows are written (tests, shutdown)."""
    if _writer is not None:
        _idle.wait(timeout)


# ── Reading (Security page) ────────────────────────────────────────────────


def _trusted(conn: sqlite3.Connection) -> Dict[str, str]:
    return {r["ip"]: r["label"] or "" for r in conn.execute("SELECT ip, label FROM trusted_ips")}


def _kind(ip: str, trusted: Dict[str, str]) -> str:
    if ip in trusted:
        return "trusted"
    return "local" if is_local(ip) else "unrecognized"


def overview(days: int = 7, viewer_ip: str = "") -> Dict[str, Any]:
    since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    conn = _connect()
    try:
        trusted = _trusted(conn)
        ips: List[Dict[str, Any]] = []
        for r in conn.execute(
            """
            SELECT ip, MIN(ts) AS first_seen, MAX(ts) AS last_seen, COUNT(*) AS requests,
                   COALESCE(SUM(auth = 'ok'), 0) AS ok, COALESCE(SUM(auth = 'bad_key'), 0) AS bad_key,
                   COALESCE(SUM(auth = 'no_key'), 0) AS no_key, COALESCE(SUM(auth = 'locked'), 0) AS locked,
                   COALESCE(SUM(status = 404), 0) AS not_found,
                   (SELECT user_agent FROM requests r2 WHERE r2.ip = r.ip AND r2.ts >= ?
                    ORDER BY ts DESC LIMIT 1) AS user_agent
            FROM requests r WHERE ts >= ? GROUP BY ip ORDER BY last_seen DESC
            """,
            (since, since),
        ):
            row = dict(r)
            row["kind"] = _kind(row["ip"], trusted)
            row["label"] = trusted.get(row["ip"], "")
            ips.append(row)

        # Day-by-day counts for the chart.
        daily = [dict(r) for r in conn.execute(
            """
            SELECT substr(ts, 1, 10) AS day, COUNT(*) AS requests,
                   COALESCE(SUM(auth = 'ok'), 0) AS ok,
                   COALESCE(SUM(auth IN ('bad_key', 'locked')), 0) AS failed,
                   COALESCE(SUM(auth = 'no_key'), 0) AS no_key
            FROM requests WHERE ts >= ? GROUP BY day ORDER BY day
            """,
            (since,),
        )]

        unrecognized_ok = [i for i in ips if i["kind"] == "unrecognized" and i["ok"]]
        guessing = [i for i in ips if (i["bad_key"] or 0) + (i["locked"] or 0) > 0]
        first = conn.execute("SELECT MIN(ts) FROM requests").fetchone()[0]
        return {
            "days": days,
            "since": since,
            "logging_since": first,
            "viewer_ip": viewer_ip,
            "viewer_kind": _kind(viewer_ip, trusted) if viewer_ip else None,
            "totals": {
                "requests": sum(i["requests"] for i in ips),
                "addresses": len(ips),
                "ok": sum(i["ok"] or 0 for i in ips),
                "bad_key": sum(i["bad_key"] or 0 for i in ips),
                "no_key": sum(i["no_key"] or 0 for i in ips),
                "locked": sum(i["locked"] or 0 for i in ips),
            },
            "alerts": {
                "unrecognized_logins": len(unrecognized_ok),
                "guessing_addresses": len(guessing),
            },
            "ips": ips,
            "daily": daily,
            "trusted": [{"ip": ip, "label": label} for ip, label in sorted(trusted.items())],
        }
    finally:
        conn.close()


def recent(limit: int = 200, ip: Optional[str] = None, only: Optional[str] = None,
           before_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Newest requests first. only: 'failed' | 'ok' | 'unrecognized'."""
    where, args = ["1=1"], []
    if ip:
        where.append("ip = ?")
        args.append(ip)
    if before_id:
        where.append("id < ?")
        args.append(before_id)
    if only == "failed":
        where.append("auth IN ('bad_key', 'locked', 'no_key')")
    elif only == "ok":
        where.append("auth = 'ok'")
    conn = _connect()
    try:
        trusted = _trusted(conn)
        out: List[Dict[str, Any]] = []
        # 'unrecognized' is decided in Python (private ranges), so over-fetch.
        fetch = limit * 5 if only == "unrecognized" else limit
        for r in conn.execute(
            f"SELECT * FROM requests WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ?",
            (*args, fetch),
        ):
            row = dict(r)
            row["kind"] = _kind(row["ip"], trusted)
            if only == "unrecognized" and row["kind"] != "unrecognized":
                continue
            out.append(row)
            if len(out) >= limit:
                break
        return out
    finally:
        conn.close()


def trust(ip: str, label: str = "") -> None:
    ipaddress.ip_address(ip)  # ValueError for junk
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO trusted_ips (ip, label, added_at) VALUES (?, ?, ?) "
            "ON CONFLICT(ip) DO UPDATE SET label = excluded.label",
            (ip, label.strip()[:80], datetime.now().isoformat(timespec="seconds")),
        )
        conn.commit()
    finally:
        conn.close()


def untrust(ip: str) -> None:
    conn = _connect()
    try:
        conn.execute("DELETE FROM trusted_ips WHERE ip = ?", (ip,))
        conn.commit()
    finally:
        conn.close()
