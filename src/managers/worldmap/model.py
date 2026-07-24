"""The one feature type the World Map understands.

worldmonitor exposes ~40 domain endpoints with ~40 different JSON shapes. The
whole point of this package is to collapse all of them into `MapFeature` so the
frontend only ever deals with one thing. The tolerant `_first` / `extract_*`
helpers exist because only a few upstream shapes are confirmed from
worldmonitor's OpenAPI today (climate + aviation); the rest are best-effort
until Phase 0 stands the service up.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional


@dataclass
class MapFeature:
    id: str
    layer: str
    lat: float
    lon: float
    title: str
    severity: Optional[float] = None  # normalized 0..1 across all layers
    ts: Optional[str] = None
    summary: Optional[str] = None
    meta: dict = field(default_factory=dict)
    sources: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _num(v: Any) -> Optional[float]:
    """Coerce to float, tolerating strings and rejecting NaN/None."""
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f:  # NaN
        return None
    return f


def _first(row: dict, *keys: str) -> Any:
    """Return the first present, non-None value among `keys`."""
    for k in keys:
        if isinstance(row, dict) and row.get(k) is not None:
            return row[k]
    return None


def extract_lat(row: dict) -> Optional[float]:
    return _num(_first(row, "lat", "latitude", "y"))


def extract_lon(row: dict) -> Optional[float]:
    return _num(_first(row, "lon", "lng", "long", "longitude", "x"))


def clamp01(v: Optional[float]) -> Optional[float]:
    f = _num(v)
    if f is None:
        return None
    return max(0.0, min(1.0, f))


def ms_to_iso(ms: Any) -> Optional[str]:
    """Epoch-milliseconds → ISO-8601 UTC (USGS uses ms timestamps)."""
    n = _num(ms)
    if n is None:
        return None
    from datetime import datetime, timezone
    return datetime.fromtimestamp(n / 1000.0, tz=timezone.utc).isoformat()


def polygon_centroid(coords: Any) -> Optional[tuple]:
    """Reduce a GeoJSON Point/Polygon coordinate blob to a single (lon, lat).

    EONET geometries are either Point ([lon, lat]) or Polygon
    ([[[lon, lat], ...]]); we plot one marker per event, so a polygon collapses
    to the mean of its outer ring.
    """
    if not isinstance(coords, (list, tuple)) or not coords:
        return None
    # Point: [lon, lat]
    if _num(coords[0]) is not None and _num(coords[1] if len(coords) > 1 else None) is not None:
        return (_num(coords[0]), _num(coords[1]))
    # Polygon: [[[lon, lat], ...]] → average the first ring
    try:
        ring = coords[0]
        pts = [(float(p[0]), float(p[1])) for p in ring if len(p) >= 2]
        if not pts:
            return None
        return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
    except (TypeError, ValueError, IndexError):
        return None


_TS_KEYS = (
    "ts", "time", "timestamp", "date", "eventDate", "publishedAt",
    "createdAt", "created_at", "measuredAt", "updatedAt", "fetchedAt",
)
_SUMMARY_KEYS = ("summary", "snippet", "description", "what_happened", "body", "text")


def extract_sources(row: dict) -> list:
    """Best-effort source-link extraction across the shapes we've seen."""
    out = []
    srcs = _first(row, "sources", "links")
    if isinstance(srcs, list):
        for s in srcs:
            if isinstance(s, dict) and s.get("url"):
                out.append({"title": s.get("title") or s["url"], "url": s["url"]})
            elif isinstance(s, str):
                out.append({"title": s, "url": s})
    url = _first(row, "url", "link", "sourceUrl")
    if url and not out:
        out.append({"title": _first(row, "sourceTitle", "source") or str(url), "url": str(url)})
    return out
