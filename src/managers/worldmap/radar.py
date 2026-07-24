"""RainViewer precipitation-radar tiles.

RainViewer publishes a catalog of recent radar frames; each frame is a set of
raster tiles. We resolve the newest frame into a {z}/{x}/{y} tile-URL template
the frontend feeds straight into a MapLibre raster source. Keyless.

Tile URL shape: {host}{path}/{size}/{z}/{x}/{y}/{color}/{options}.png
  size=256, color=2 (universal blue→green→yellow→red), options=1_1 (smooth+snow)
"""
from __future__ import annotations

from typing import Optional

CATALOG = "https://api.rainviewer.com/public/weather-maps.json"


def _tile_url(host: str, path: str) -> str:
    return f"{host}{path}/256/{{z}}/{{x}}/{{y}}/2/1_1.png"


def build_radar(catalog: dict) -> Optional[dict]:
    """Turn a RainViewer catalog dict into {tile_url, frames, updated_at}."""
    host = catalog.get("host")
    radar = catalog.get("radar") or {}
    past = radar.get("past") or []
    nowcast = radar.get("nowcast") or []
    if not host or not past:
        return None
    latest = past[-1]
    return {
        "tile_url": _tile_url(host, latest["path"]),
        "frames": [_tile_url(host, f["path"]) for f in (past + nowcast)],
        "updated_at": latest.get("time"),
    }


async def fetch_radar(timeout: float = 12.0) -> Optional[dict]:
    import httpx

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        resp = await client.get(CATALOG)
        resp.raise_for_status()
        return build_radar(resp.json())
