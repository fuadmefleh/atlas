"""World Map endpoints — proxy + normalize a self-hosted worldmonitor.

The frontend talks only to these routes; all worldmonitor specifics (endpoint
shapes, API key, rate limits, mock fallback) are handled server-side by
src/managers/worldmonitor/. See the design doc for the full contract.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Query

from src.core.logging_config import get_api_logger
from src.managers.worldmonitor import REGISTRY, WorldMonitorClient
from src.web import config
from src.web.auth import require_api_key

logger = get_api_logger()

router = APIRouter(
    prefix="/api/chatty/worldmonitor",
    tags=["worldmonitor"],
    dependencies=[Depends(require_api_key)],
)

# One client instance holds the per-layer TTL cache across requests.
_client = WorldMonitorClient(
    base_url=config.WORLDMONITOR_BASE_URL,
    api_key=config.WORLDMONITOR_API_KEY,
    ttl=config.WORLDMONITOR_CACHE_TTL,
)


@router.get("/health")
async def worldmonitor_health():
    return {
        "configured": bool(config.WORLDMONITOR_BASE_URL),
        "mode": _client.mode,
        "base_url_set": bool(config.WORLDMONITOR_BASE_URL),
    }


@router.get("/layers")
async def worldmonitor_layers():
    """The layer registry, so the frontend panel is server-driven."""
    return {"layers": [layer.to_public() for layer in REGISTRY]}


@router.get("/features")
async def worldmonitor_features(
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
