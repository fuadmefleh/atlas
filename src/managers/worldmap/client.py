"""Orchestrates fetching + normalizing map layers from public data APIs.

Live by default — each adapter fetches its own absolute URL directly. A layer
whose sources all need an unset API key reports `disabled` (not error), so the
map degrades gracefully: keyless layers light up immediately, key-gated ones
sit dormant until their env var is set.

Per-layer isolation: layers are fetched concurrently and each catches its own
errors, so one failing/slow/rate-limited source never takes down the map. A
short TTL cache keeps us polite to the upstreams and serves last-good data on
error.
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

from .mock import mock_features
from .model import MapFeature
from .registry import REGISTRY_BY_KEY, LayerDef, SourceAdapter

FetchFn = Callable[[SourceAdapter], Awaitable]

_PLACEHOLDER = re.compile(r"\{([A-Z0-9_]+)\}")


def _subst(value):
    """Fill {ENV_VAR} placeholders from the environment (used in URLs + params)."""
    if isinstance(value, str):
        return _PLACEHOLDER.sub(lambda m: os.environ.get(m.group(1), ""), value)
    return value


@dataclass
class LayerStatus:
    status: str  # "ok" | "error" | "disabled"
    count: int
    error: Optional[str] = None
    note: Optional[str] = None

    def to_dict(self) -> dict:
        d = {"status": self.status, "count": self.count}
        if self.error:
            d["error"] = self.error
        if self.note:
            d["note"] = self.note
        return d


class WorldMapClient:
    def __init__(
        self,
        *,
        mock: bool = False,
        ttl: int = 60,
        fetch: Optional[FetchFn] = None,
        clock: Callable[[], float] = time.monotonic,
        timeout: float = 15.0,
    ):
        self._mock = mock
        self.ttl = ttl
        self._clock = clock
        self._timeout = timeout
        self._fetch = fetch  # test/DI seam; None → real httpx
        self._cache: dict[str, tuple[float, list[MapFeature]]] = {}

    @property
    def mode(self) -> str:
        return "mock" if self._mock else "live"

    async def _get(self, adapter: SourceAdapter):
        if self._fetch is not None:
            return await self._fetch(adapter)
        if adapter.fetch is not None:  # custom multi-step / binary fetch (e.g. GDELT)
            return await adapter.fetch(self._timeout)
        import httpx

        url = _subst(adapter.url)
        params = {k: _subst(v) for k, v in adapter.params.items()}
        headers = {k: _subst(v) for k, v in (adapter.headers or {}).items()}
        async with httpx.AsyncClient(timeout=self._timeout, headers=headers,
                                     follow_redirects=True) as client:
            resp = await client.get(url, params=params)
            resp.raise_for_status()
            return resp.text if adapter.response_type == "text" else resp.json()

    async def _fetch_layer(self, layer: LayerDef) -> tuple[list[MapFeature], LayerStatus]:
        now = self._clock()
        ttl = layer.cache_ttl or self.ttl  # per-layer override for rate-limited sources
        cached = self._cache.get(layer.key)
        if cached and cached[0] > now:
            return cached[1], LayerStatus("ok", len(cached[1]))

        if self._mock:
            feats = mock_features(layer.key)
            self._cache[layer.key] = (now + ttl, feats)
            return feats, LayerStatus("ok", len(feats))

        # Key-gating: a layer with no usable adapter (all need an unset env var)
        # is disabled, not errored.
        usable = [a for a in layer.adapters if all(os.environ.get(v) for v in a.requires_env)]
        if not usable:
            missing = sorted({v for a in layer.adapters for v in a.requires_env if not os.environ.get(v)})
            return [], LayerStatus("disabled", 0, note="Set " + ", ".join(missing))

        try:
            feats: list[MapFeature] = []
            for adapter in usable:
                raw = await self._get(adapter)
                feats.extend(adapter.parse(raw, layer.key))
            self._cache[layer.key] = (now + ttl, feats)
            return feats, LayerStatus("ok", len(feats))
        except Exception as exc:  # noqa: BLE001 — per-layer isolation is the point
            if cached:  # serve last-good on error
                return cached[1], LayerStatus("ok", len(cached[1]))
            return [], LayerStatus("error", 0, f"{type(exc).__name__}: {exc}")

    async def fetch_features(
        self, layer_keys: list[str]
    ) -> tuple[list[MapFeature], dict[str, LayerStatus], bool]:
        layers = [REGISTRY_BY_KEY[k] for k in layer_keys if k in REGISTRY_BY_KEY]
        results = await asyncio.gather(*(self._fetch_layer(layer) for layer in layers))
        features: list[MapFeature] = []
        statuses: dict[str, LayerStatus] = {}
        for layer, (feats, status) in zip(layers, results):
            features.extend(feats)
            statuses[layer.key] = status
        return features, statuses, self._mock
