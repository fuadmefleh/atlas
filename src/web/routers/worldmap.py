"""World Map endpoints — fetch + normalize geolocated events from public APIs.

The frontend talks only to these routes; all source specifics (URLs, response
shapes, API keys, rate limits, caching) are handled server-side by
src/managers/worldmap/. See the design doc for the full contract.
"""
import os
from typing import Optional

from fastapi import APIRouter, Depends, Query

from src.core.logging_config import get_api_logger
from src.managers.worldmap import REGISTRY, WorldMapClient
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


@router.get("/features")
async def worldmap_features(
    layers: Optional[str] = Query(
        default=None,
        description="Comma-separated layer keys. Omitted → all registered layers.",
    ),
):
    if layers:
        keys = [k.strip() for k in layers.split(",") if k.strip()]
    else:
        keys = [layer.key for layer in REGISTRY]

    features, statuses, mock = await _client.fetch_features(keys)
    return {
        "features": [f.to_dict() for f in features],
        "layers": {k: st.to_dict() for k, st in statuses.items()},
        "mock": mock,
        "count": len(features),
    }
