"""Home network watch: who's on the LAN, and is anything talking to bad domains.

- Device discovery is a rootless ARP sweep from this server: an empty UDP
  datagram to every address on the subnet makes the kernel resolve each MAC,
  then the neighbour table lists every device that answered. That sees wired
  and Wi-Fi devices alike, behind any access point, with no router login.
- The first LEARNING_SECONDS (a day) are a quiet baseline: phones and other
  devices that sleep through one sweep still get learned without an alert.
  After that, a MAC never seen before triggers a Telegram alert.
- AdGuard Home (DNS for the house) blocks known malware/phishing domains via
  a threat-intelligence list; each new block from that list is a Telegram
  alert naming the device. See src/web/adguard.py.

State: data/network/network.db (SQLite).
"""
import asyncio
import ipaddress
import logging
import os
import re
import socket
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import httpx

from src.core import config as core_config

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.getenv("ATLAS_NETWORK_DIR") or _REPO_ROOT / "data" / "network")
INTERFACE = os.getenv("NETWORK_MONITOR_IFACE", "enp4s0")
SWEEP_EVERY = int(os.getenv("NETWORK_SWEEP_SECONDS", "300"))
ONLINE_WINDOW = 15 * 60        # seen within this many seconds = online
LEARNING_SECONDS = 24 * 3600   # quiet baseline after the first sweep
THREAT_FILTER_NAME = "HaGeZi Threat Intelligence Feeds"
THREAT_REALERT_AFTER = 24 * 3600  # same device+domain alerts at most daily
# Wireshark republishes the IEEE registry (IEEE itself refuses automated downloads).
OUI_URL = "https://www.wireshark.org/download/automated/data/manuf"
OUI_MAX_AGE = 30 * 86400
_SYSTEM_OUI = Path("/usr/share/ieee-data/oui.txt")


# ── storage ──────────────────────────────────────────────────────────────────

def _connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATA_DIR / "network.db", timeout=10)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS devices (
            mac TEXT PRIMARY KEY,
            ip TEXT NOT NULL,
            vendor TEXT NOT NULL DEFAULT '',
            label TEXT NOT NULL DEFAULT '',
            first_seen REAL NOT NULL,
            last_seen REAL NOT NULL,
            known INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            kind TEXT NOT NULL,          -- new_device | threat
            mac TEXT NOT NULL DEFAULT '',
            ip TEXT NOT NULL DEFAULT '',
            detail TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """
    )
    return conn


def _meta_get(conn, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def _meta_set(conn, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))


# ── discovery ────────────────────────────────────────────────────────────────

def is_private_mac(mac: str) -> bool:
    """Locally administered (randomized) MACs: phones/laptops with privacy on."""
    return bool(int(mac.split(":")[0], 16) & 0x02)


def parse_neighbours(text: str) -> List[Tuple[str, str]]:
    """`ip -4 neigh show dev X` -> [(ip, mac)] for entries that resolved."""
    out = []
    for line in text.splitlines():
        parts = line.split()
        if "lladdr" in parts and parts[-1] not in ("FAILED", "INCOMPLETE"):
            mac = parts[parts.index("lladdr") + 1].lower()
            if mac != "00:00:00:00:00:00":
                out.append((parts[0], mac))
    return out


def _local_network() -> Tuple[ipaddress.IPv4Network, Optional[Tuple[str, str]]]:
    """This interface's subnet, plus (ip, mac) of this server itself."""
    out = subprocess.run(["ip", "-4", "-o", "addr", "show", "dev", INTERFACE],
                         capture_output=True, text=True).stdout
    m = re.search(r"inet (\d+\.\d+\.\d+\.\d+/\d+)", out)
    if not m:
        raise RuntimeError(f"no IPv4 address on {INTERFACE}")
    iface = ipaddress.ip_interface(m.group(1))
    try:
        mac = Path(f"/sys/class/net/{INTERFACE}/address").read_text().strip().lower()
        me = (str(iface.ip), mac)
    except OSError:
        me = None
    return iface.network, me


def sweep_once() -> List[Tuple[str, str]]:
    """Blocking: poke every address on the subnet, then read the neighbour table."""
    network, me = _local_network()
    if network.num_addresses > 1024:
        raise RuntimeError(f"{network} is too large to sweep")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for host in network.hosts():
            try:
                s.sendto(b"", (str(host), 9))  # discard port; the ARP lookup is the point
            except OSError:
                pass
    time.sleep(3)
    text = subprocess.run(["ip", "-4", "neigh", "show", "dev", INTERFACE],
                          capture_output=True, text=True).stdout
    found = [(ip, mac) for ip, mac in parse_neighbours(text) if ipaddress.ip_address(ip) in network]
    if me:
        found.append(me)
    return found


# ── vendors ──────────────────────────────────────────────────────────────────

_oui: Optional[Dict[str, str]] = None


def _load_oui() -> Dict[str, str]:
    table: Dict[str, str] = {}
    if _SYSTEM_OUI.exists():
        for line in _SYSTEM_OUI.open(errors="replace"):
            m = re.match(r"^([0-9A-F]{2})-([0-9A-F]{2})-([0-9A-F]{2})\s+\(hex\)\s+(.*)", line)
            if m:
                table["".join(m.groups()[:3]).lower()] = m.group(4).strip()
    fresh = DATA_DIR / "manuf"
    if fresh.exists():
        # "14:55:B9<TAB>NokiaSolutio<TAB>Nokia Solutions and Networks ..." (24-bit prefixes only)
        for line in fresh.open(errors="replace"):
            parts = line.rstrip("\n").split("\t")
            prefix = parts[0].strip()
            if len(parts) >= 2 and re.fullmatch(r"[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){2}", prefix):
                table[prefix.replace(":", "").lower()] = (parts[2] if len(parts) > 2 else parts[1]).strip()
    return table


async def refresh_oui() -> None:
    """Keep IEEE's current vendor list (the system one lags years behind)."""
    global _oui
    path = DATA_DIR / "manuf"
    if path.exists() and time.time() - path.stat().st_mtime < OUI_MAX_AGE:
        return
    try:
        async with httpx.AsyncClient(timeout=60, follow_redirects=True,
                                     headers={"User-Agent": "Mozilla/5.0"}) as c:
            r = await c.get(OUI_URL)
            r.raise_for_status()
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        path.write_bytes(r.content)
        _oui = None
    except Exception as e:  # keep using the old/system list
        logger.warning("OUI refresh failed: %s", e)


def vendor_for(mac: str) -> str:
    global _oui
    if is_private_mac(mac):
        return "Private address (phone/laptop privacy MAC)"
    if _oui is None:
        _oui = _load_oui()
    return _oui.get(mac.replace(":", "")[:6], "")


# ── alerts ───────────────────────────────────────────────────────────────────

Notifier = Callable[[str], Any]


async def telegram_notify(text: str) -> None:
    token = core_config.TELEGRAM_BOT_TOKEN
    chat = os.getenv("WEB_USER_ID", "")
    if not token or not chat:
        logger.info("network alert (no Telegram configured): %s", text)
        return
    async with httpx.AsyncClient(timeout=20) as c:
        await c.post(f"https://api.telegram.org/bot{token}/sendMessage",
                     data={"chat_id": chat, "text": text[:4000]})


def _display(row: Optional[sqlite3.Row], ip: str, mac: str = "") -> str:
    if row is not None and row["label"]:
        return f"{row['label']} ({ip})"
    vendor = (row["vendor"] if row is not None else "") or (vendor_for(mac) if mac else "")
    return f"{vendor or 'Unknown device'} ({ip})"


def record_sweep(found: Iterable[Tuple[str, str]], now: Optional[float] = None) -> List[Dict[str, str]]:
    """Store a sweep; returns devices that are new (none during the learning window)."""
    now = time.time() if now is None else now
    conn = _connect()
    try:
        learning_until = float(_meta_get(conn, "learning_until", "0") or 0)
        if not learning_until:
            learning_until = now + LEARNING_SECONDS
            _meta_set(conn, "learning_until", str(learning_until))
        baseline = now < learning_until
        new = []
        for ip, mac in found:
            row = conn.execute("SELECT mac, vendor FROM devices WHERE mac = ?", (mac,)).fetchone()
            if row:
                conn.execute("UPDATE devices SET ip = ?, last_seen = ? WHERE mac = ?", (ip, now, mac))
                if not row["vendor"]:  # vendor list may have been refreshed since
                    conn.execute("UPDATE devices SET vendor = ? WHERE mac = ?", (vendor_for(mac), mac))
                continue
            vendor = vendor_for(mac)
            conn.execute("INSERT INTO devices (mac, ip, vendor, first_seen, last_seen, known) "
                         "VALUES (?, ?, ?, ?, ?, ?)", (mac, ip, vendor, now, now, 1 if baseline else 0))
            if not baseline:
                new.append({"mac": mac, "ip": ip, "vendor": vendor})
                conn.execute("INSERT INTO alerts (ts, kind, mac, ip, detail) VALUES (?, 'new_device', ?, ?, ?)",
                             (now, mac, ip, vendor))
        _meta_set(conn, "last_sweep", str(now))
        conn.commit()
        return new
    finally:
        conn.close()


def new_device_message(d: Dict[str, str]) -> str:
    return (f"🆕 New device on your network\n{d['vendor'] or 'Unknown maker'}\n"
            f"IP {d['ip']} · MAC {d['mac']}\n\n"
            f"If it's yours, name it on Atlas's Network page. If not, check who's on your Wi-Fi.")


def record_threats(entries: Iterable[Dict[str, Any]], now: Optional[float] = None) -> List[Dict[str, str]]:
    """Threat blocks from AdGuard's query log -> new alerts (deduped per device+domain/day)."""
    now = time.time() if now is None else now
    conn = _connect()
    try:
        out = []
        for e in entries:
            ip, domain = e["client"], e["domain"]
            recent = conn.execute(
                "SELECT 1 FROM alerts WHERE kind = 'threat' AND ip = ? AND detail = ? AND ts > ?",
                (ip, domain, now - THREAT_REALERT_AFTER)).fetchone()
            if recent:
                continue
            row = conn.execute("SELECT * FROM devices WHERE ip = ? ORDER BY last_seen DESC LIMIT 1", (ip,)).fetchone()
            conn.execute("INSERT INTO alerts (ts, kind, mac, ip, detail) VALUES (?, 'threat', ?, ?, ?)",
                         (now, row["mac"] if row else "", ip, domain))
            out.append({"device": _display(row, ip), "domain": domain})
        conn.commit()
        return out
    finally:
        conn.close()


def threat_message(t: Dict[str, str]) -> str:
    return (f"⚠️ {t['device']} tried to reach {t['domain']}, which is on a malware/phishing "
            f"blocklist. AdGuard blocked it.\n\nWorth checking that device; see Atlas's Network page.")


# ── read side (API) ──────────────────────────────────────────────────────────

def list_devices(now: Optional[float] = None) -> List[Dict[str, Any]]:
    now = time.time() if now is None else now
    conn = _connect()
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM devices ORDER BY known ASC, last_seen DESC")]
    finally:
        conn.close()
    for r in rows:
        r["online"] = now - r["last_seen"] < ONLINE_WINDOW
        r["private_mac"] = is_private_mac(r["mac"])
        r["known"] = bool(r["known"])
    return rows


def update_device(mac: str, label: Optional[str] = None, known: Optional[bool] = None) -> bool:
    conn = _connect()
    try:
        sets, args = [], []
        if label is not None:
            sets.append("label = ?")
            args.append(label.strip()[:80])
        if known is not None:
            sets.append("known = ?")
            args.append(1 if known else 0)
        if not sets:
            return True
        cur = conn.execute(f"UPDATE devices SET {', '.join(sets)} WHERE mac = ?", (*args, mac.lower()))
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def forget_device(mac: str) -> bool:
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM devices WHERE mac = ?", (mac.lower(),))
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def recent_alerts(limit: int = 50) -> List[Dict[str, Any]]:
    conn = _connect()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM alerts ORDER BY ts DESC LIMIT ?", (limit,))]
    finally:
        conn.close()


def last_sweep() -> Optional[float]:
    conn = _connect()
    try:
        v = _meta_get(conn, "last_sweep")
        return float(v) if v else None
    finally:
        conn.close()


def learning_until() -> Optional[float]:
    conn = _connect()
    try:
        v = _meta_get(conn, "learning_until")
        return float(v) if v else None
    finally:
        conn.close()


# ── loop ─────────────────────────────────────────────────────────────────────

async def run_cycle(notify: Notifier = telegram_notify) -> Dict[str, int]:
    """One sweep + one threat check. Safe to call on demand."""
    from src.web import adguard  # lazy: keeps this module importable without web deps

    await refresh_oui()
    found = await asyncio.to_thread(sweep_once)
    new = await asyncio.to_thread(record_sweep, found)
    for d in new:
        await notify(new_device_message(d))

    threats: List[Dict[str, str]] = []
    try:
        conn = _connect()
        try:
            since = float(_meta_get(conn, "threat_checked_until", "0") or 0)
        finally:
            conn.close()
        entries, until = await adguard.threat_blocks(THREAT_FILTER_NAME, since)
        threats = await asyncio.to_thread(record_threats, entries)
        conn = _connect()
        try:
            _meta_set(conn, "threat_checked_until", str(until))
            conn.commit()
        finally:
            conn.close()
        for t in threats:
            await notify(threat_message(t))
    except adguard.AdGuardError as e:
        logger.warning("threat check skipped: %s", e)
    return {"devices": len(found), "new": len(new), "threats": len(threats)}


async def scheduler_loop() -> None:
    if os.getenv("ATLAS_NETWORK_MONITOR", "on") == "off":
        return
    await asyncio.sleep(20)  # let the server finish starting
    while True:
        try:
            result = await run_cycle()
            logger.info("network sweep: %s", result)
        except Exception:
            logger.exception("network sweep failed")
        await asyncio.sleep(SWEEP_EVERY)
