"""Thin async client for the local AdGuard Home API (DNS for the house).

AdGuard runs in Docker (container `adguardhome`, host network), answering DNS
on the LAN address and serving its API/UI on ADGUARD_URL (localhost only).
"""
import os
import re
from collections import Counter
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import httpx

from src.core import config as _core_config  # noqa: F401  (loads .env)


class AdGuardError(RuntimeError):
    pass


def _client() -> httpx.AsyncClient:
    url, user, pw = os.getenv("ADGUARD_URL"), os.getenv("ADGUARD_USER"), os.getenv("ADGUARD_PASSWORD")
    if not url or not user or not pw:
        raise AdGuardError("AdGuard Home isn't configured (ADGUARD_URL/USER/PASSWORD)")
    return httpx.AsyncClient(base_url=url, auth=(user, pw), timeout=15)


async def _get(path: str, params: Optional[Dict[str, Any]] = None) -> Any:
    try:
        async with _client() as c:
            r = await c.get(path, params=params)
    except httpx.HTTPError as e:
        raise AdGuardError(f"AdGuard Home unreachable: {e}") from e
    if r.status_code != 200:
        raise AdGuardError(f"AdGuard Home {path}: HTTP {r.status_code}")
    return r.json()


def parse_time(ts: str) -> float:
    """AdGuard times carry nanoseconds; Python's parser takes at most micro."""
    ts = re.sub(r"(\.\d{6})\d+", r"\1", ts).replace("Z", "+00:00")
    return datetime.fromisoformat(ts).timestamp()


async def overview() -> Dict[str, Any]:
    status = await _get("/control/status")
    stats = await _get("/control/stats")
    clients = {}
    for item in stats.get("top_clients", []):
        clients.update(item)
    return {
        "running": bool(status.get("running")),
        "protection_enabled": bool(status.get("protection_enabled")),
        "dns_addresses": status.get("dns_addresses", []),
        "queries": stats.get("num_dns_queries", 0),
        "blocked": stats.get("num_blocked_filtering", 0),
        "client_queries": clients,  # ip -> queries over the stats period (top clients only)
    }


async def _filter_id(name: str) -> Optional[int]:
    status = await _get("/control/filtering/status")
    for f in status.get("filters") or []:
        if f.get("name") == name and f.get("enabled"):
            return f["id"]
    return None


def select_threats(entries: List[Dict[str, Any]], filter_id: int, since: float) -> Tuple[List[Dict[str, str]], float]:
    """Pure: query-log entries -> threat blocks newer than `since`, plus the newest time seen."""
    out, newest = [], since
    for e in entries:
        t = parse_time(e["time"])
        newest = max(newest, t)
        if t <= since:
            continue
        if any(r.get("filter_list_id") == filter_id for r in e.get("rules") or []):
            out.append({"client": e.get("client", ""), "domain": (e.get("question") or {}).get("name", "")})
    return out, newest


async def threat_blocks(filter_name: str, since: float, pages: int = 5) -> Tuple[List[Dict[str, str]], float]:
    fid = await _filter_id(filter_name)
    if fid is None:
        raise AdGuardError(f"threat list '{filter_name}' isn't enabled in AdGuard")
    entries: List[Dict[str, Any]] = []
    older_than = ""
    for _ in range(pages):
        params = {"response_status": "blocked", "limit": 500}
        if older_than:
            params["older_than"] = older_than
        page = await _get("/control/querylog", params)
        data = page.get("data") or []
        entries.extend(data)
        older_than = page.get("oldest", "")
        if not data or not older_than or parse_time(older_than) <= since:
            break
    return select_threats(entries, fid, since)


async def client_dns(ip: str, limit: int = 1000) -> Dict[str, Any]:
    """Recent lookups by one device: top domains and what got blocked."""
    page = await _get("/control/querylog", {"search": ip, "limit": limit})
    rows = [e for e in page.get("data") or [] if e.get("client") == ip]
    domains = Counter((e.get("question") or {}).get("name", "") for e in rows)
    blocked = Counter((e.get("question") or {}).get("name", "") for e in rows
                      if str(e.get("reason", "")).startswith("Filtered"))
    return {
        "lookups": len(rows),
        "since": parse_time(rows[-1]["time"]) if rows else None,
        "top_domains": domains.most_common(25),
        "blocked_domains": blocked.most_common(15),
    }
