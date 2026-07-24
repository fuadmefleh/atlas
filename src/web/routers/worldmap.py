"""World Map endpoints — fetch + normalize geolocated events from public APIs.

The frontend talks only to these routes; all source specifics (URLs, response
shapes, API keys, rate limits, caching) are handled server-side by
src/managers/worldmap/. See the design doc for the full contract.
"""
import os
import time
from typing import Optional

from fastapi import APIRouter, Depends, Query

from src.core.logging_config import get_api_logger
from src.managers.worldmap import REGISTRY, REGISTRY_BY_KEY, WorldMapClient
from src.managers.worldmap.radar import fetch_radar
from src.web import config
from src.web.auth import require_api_key

logger = get_api_logger()

router = APIRouter(
    prefix="/api/chatty/worldmap",
    tags=["worldmap"],
    dependencies=[Depends(require_api_key)],
)

# One client instance holds the per-layer TTL cache across requests.
_client = WorldMapClient(mock=config.WORLDMAP_MOCK, ttl=config.WORLDMAP_CACHE_TTL)


@router.get("/health")
async def worldmap_health():
    return {
        "mode": _client.mode,
        "sources": {
            "firms": bool(os.environ.get("NASA_FIRMS_MAP_KEY")),
            "waqi": bool(os.environ.get("WAQI_TOKEN")),
            "acled": bool(os.environ.get("ACLED_KEY") and os.environ.get("ACLED_EMAIL")),
        },
    }


@router.get("/layers")
async def worldmap_layers():
    """The layer registry, so the frontend panel is server-driven."""
    return {"layers": [layer.to_public() for layer in REGISTRY]}


# RainViewer's frames advance ~every 10 min; a 5-min cache is plenty and keeps
# us polite. Simple module-level time cache (radar has no per-user variation).
_radar_cache: dict = {"at": 0.0, "data": None}
_RADAR_TTL = 300.0


@router.get("/radar")
async def worldmap_radar():
    """Current precipitation-radar tile-URL template (RainViewer), for the raster overlay."""
    if config.WORLDMAP_MOCK:
        return {"tile_url": None, "mock": True}
    now = time.monotonic()
    if _radar_cache["data"] is None or now - _radar_cache["at"] > _RADAR_TTL:
        try:
            _radar_cache["data"] = await fetch_radar()
            _radar_cache["at"] = now
        except Exception as exc:  # noqa: BLE001
            logger.warning("worldmap radar fetch failed: %s", exc)
            if _radar_cache["data"] is None:
                return {"tile_url": None, "error": str(exc)}
    return _radar_cache["data"] or {"tile_url": None}


@router.get("/features")
async def worldmap_features(
    layers: Optional[str] = Query(
        default=None,
        description="Comma-separated layer keys. Omitted → all point layers.",
    ),
):
    if layers:
        requested = [k.strip() for k in layers.split(",") if k.strip()]
    else:
        requested = [layer.key for layer in REGISTRY]
    # Raster layers (e.g. radar) have no point features — they're served by /radar.
    keys = [k for k in requested if REGISTRY_BY_KEY.get(k) and REGISTRY_BY_KEY[k].kind == "points"]

    features, statuses, mock = await _client.fetch_features(keys)
    return {
        "features": [f.to_dict() for f in features],
        "layers": {k: st.to_dict() for k, st in statuses.items()},
        "mock": mock,
        "count": len(features),
    }
