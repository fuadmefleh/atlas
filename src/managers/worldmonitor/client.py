"""Orchestrates fetching + normalizing worldmonitor layers.

Runs in one of two modes:
  • live  — `WORLDMONITOR_BASE_URL` set: fans out to worldmonitor's endpoints
  • mock  — base URL unset: serves bundled fixtures

Per-layer isolation: layers are fetched concurrently and each catches its own
errors, so one failing/slow/rate-limited domain never takes down the map. A
short TTL cache keeps us under worldmonitor's rate limits and serves last-good
data on upstream error.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

from .mock import mock_features
from .model import MapFeature
from .registry import REGISTRY_BY_KEY, LayerDef, extract_rows

FetchJson = Callable[[str, dict], Awaitable]


@dataclass
class LayerStatus:
    status: str  # "ok" | "error"
    count: int
    error: Optional[str] = None

    def to_dict(self) -> dict:
        d = {"status": self.status, "count": self.count}
        if self.error:
            d["error"] = self.error
        return d


class WorldMonitorClient:
    def __init__(
        self,
        base_url: str = "",
        api_key: str = "",
        ttl: int = 60,
        *,
        fetch_json: Optional[FetchJson] = None,
        clock: Callable[[], float] = time.monotonic,
        timeout: float = 12.0,
    ):
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = api_key or ""
        self.ttl = ttl
        self._clock = clock
        self._timeout = timeout
        self._fetch_json = fetch_json  # test/DI seam; None → real httpx
        self._cache: dict[str, tuple[float, list[MapFeature]]] = {}

    @property
    def mode(self) -> str:
        return "live" if self.base_url else "mock"

    async def _get_json(self, path: str, params: dict):
        if self._fetch_json is not None:
            return await self._fetch_json(path, params)
        import httpx  # local import keeps the module importable without the dep at collection time

        headers = {"X-WorldMonitor-Key": self.api_key} if self.api_key else {}
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.get(f"{self.base_url}{path}", params=params, headers=headers)
            resp.raise_for_status()
            return resp.json()

    async def _fetch_layer(self, layer: LayerDef) -> tuple[list[MapFeature], LayerStatus]:
        now = self._clock()
        cached = self._cache.get(layer.key)
        if cached and cached[0] > now:
            return cached[1], LayerStatus("ok", len(cached[1]))

        if self.mode == "mock":
            feats = mock_features(layer.key)
            self._cache[layer.key] = (now + self.ttl, feats)
            return feats, LayerStatus("ok", len(feats))

        try:
            feats: list[MapFeature] = []
            for adapter in layer.adapters:
                raw = await self._get_json(adapter.path, adapter.params)
                for row in extract_rows(raw, adapter.rows_keys):
                    feature = adapter.map_fn(row, layer.key)
                    if feature is not None:
                        feats.append(feature)
            self._cache[layer.key] = (now + self.ttl, feats)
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
        return features, statuses, self.mode == "mock"
