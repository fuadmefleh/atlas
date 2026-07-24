"""Layer registry — the single source of truth for what the map can show.

Each `LayerDef` declares how to fetch (adapters: path + which array key holds
the rows) and how to normalize each row into a `MapFeature` (map_fn). Adding a
new worldmonitor domain later is a matter of appending a `LayerDef` here — no
new routes, no new frontend components.

Only the climate + aviation shapes are confirmed from worldmonitor's OpenAPI
today, so map_fns extract fields tolerantly (multiple candidate key names).
Paths for the unconfirmed domains are validated in Phase 0; because extraction
is tolerant, correcting a path is the only likely change.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .iata import resolve_iata
from .model import (
    MapFeature,
    _first,
    _num,
    _SUMMARY_KEYS,
    _TS_KEYS,
    clamp01,
    extract_lat,
    extract_lon,
    extract_sources,
)

MapFn = Callable[[Any, str], Optional[MapFeature]]


@dataclass
class EndpointAdapter:
    path: str
    rows_keys: tuple  # candidate keys under which the row array may live
    map_fn: MapFn
    params: dict = field(default_factory=dict)


@dataclass
class LayerDef:
    key: str
    label: str
    group: str  # conflict | natural | climate | transport
    color: str
    default_on: bool
    adapters: list

    def to_public(self) -> dict:
        """Frontend-facing shape (no adapters/callables)."""
        return {
            "key": self.key,
            "label": self.label,
            "group": self.group,
            "color": self.color,
            "default_on": self.default_on,
        }


def extract_rows(raw: Any, rows_keys: tuple) -> list:
    """Pull the row array out of an upstream response, tolerating nesting."""
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for k in rows_keys:
            v = raw.get(k)
            if isinstance(v, list):
                return v
        data = raw.get("data")
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for k in rows_keys:
                v = data.get(k)
                if isinstance(v, list):
                    return v
    return []


def make_map_fn(
    *,
    title_keys: tuple,
    id_keys: tuple = ("id", "eventId", "uid"),
    severity_fn: Optional[Callable[[dict], Optional[float]]] = None,
    meta_keys: tuple = (),
) -> MapFn:
    """Build a standard row→MapFeature function for lat/lon-bearing rows."""

    def _fn(row: Any, layer: str) -> Optional[MapFeature]:
        if not isinstance(row, dict):
            return None
        lat = extract_lat(row)
        lon = extract_lon(row)
        if lat is None or lon is None:
            return None
        title = _first(row, *title_keys) or layer.replace("_", " ").title()
        sev = clamp01(severity_fn(row)) if severity_fn else None
        return MapFeature(
            id=str(_first(row, *id_keys) or f"{layer}:{lat:.4f},{lon:.4f}"),
            layer=layer,
            lat=lat,
            lon=lon,
            title=str(title),
            severity=sev,
            ts=_first(row, *_TS_KEYS),
            summary=_first(row, *_SUMMARY_KEYS),
            meta={k: row.get(k) for k in meta_keys if row.get(k) is not None},
            sources=extract_sources(row),
        )

    return _fn


# ── severity normalizers (each domain's native metric → 0..1) ────────────────

def _sev_magnitude(row: dict) -> Optional[float]:
    m = _num(_first(row, "magnitude", "mag"))
    return None if m is None else m / 10.0  # Richter tops out ~10


def _sev_aqi(row: dict) -> Optional[float]:
    a = _num(_first(row, "aqi", "aqiUs", "value"))
    return None if a is None else a / 500.0  # US AQI scale maxes at 500


def _sev_fire(row: dict) -> Optional[float]:
    f = _num(_first(row, "frp", "brightness", "confidence"))
    return None if f is None else f / 1000.0


def _sev_delay(row: dict) -> Optional[float]:
    d = _num(_first(row, "avgDelayMinutes", "avgDelay", "delayMinutes"))
    return None if d is None else d / 180.0  # 3h+ delay reads as maximal


def _sev_population(row: dict) -> Optional[float]:
    p = _num(_first(row, "affectedPopulation", "affected", "population"))
    return None if p is None else p / 1_000_000.0


def _sev_generic(row: dict) -> Optional[float]:
    """For rows that already carry a severity-ish field."""
    s = _first(row, "severity", "severityScore", "intensity")
    n = _num(s)
    if n is not None:
        return n / 5.0 if n > 1 else n  # accept 0..1 or 0..5
    f = _num(_first(row, "fatalities", "casualties"))
    return None if f is None else f / 50.0


# ── special-case map_fns ─────────────────────────────────────────────────────

def _aircraft_map_fn(row: Any, layer: str) -> Optional[MapFeature]:
    """Handles both OpenSky state-vector arrays and dict rows."""
    if isinstance(row, (list, tuple)):
        # OpenSky state vector: [icao24, callsign, origin_country, ...,
        #                        longitude(5), latitude(6), baro_altitude(7), ...]
        try:
            lon = _num(row[5])
            lat = _num(row[6])
            callsign = (str(row[1]).strip() if len(row) > 1 and row[1] else "")
            country = str(row[2]) if len(row) > 2 and row[2] else ""
        except (IndexError, TypeError):
            return None
    elif isinstance(row, dict):
        lat = extract_lat(row)
        lon = extract_lon(row)
        callsign = str(_first(row, "callsign", "flight", "icao24") or "").strip()
        country = str(_first(row, "origin_country", "country") or "")
    else:
        return None
    if lat is None or lon is None:
        return None
    return MapFeature(
        id=f"ac:{callsign or f'{lat:.3f},{lon:.3f}'}",
        layer=layer,
        lat=lat,
        lon=lon,
        title=callsign or "Aircraft",
        meta={"callsign": callsign, "country": country},
    )


def _airport_delays_map_fn(row: Any, layer: str) -> Optional[MapFeature]:
    if not isinstance(row, dict):
        return None
    coords = resolve_iata(_first(row, "iata", "airport", "code"))
    if not coords:
        return None
    lat, lon = coords
    delay = _num(_first(row, "avgDelayMinutes", "avgDelay", "delayMinutes")) or 0
    city = _first(row, "city", "airportName", "name") or _first(row, "iata")
    return MapFeature(
        id=f"delay:{_first(row, 'iata', 'code')}",
        layer=layer,
        lat=lat,
        lon=lon,
        title=f"{city} — {int(delay)} min avg delay" if delay else str(city),
        severity=clamp01(delay / 180.0),
        ts=_first(row, *_TS_KEYS),
        meta={
            "iata": _first(row, "iata", "code"),
            "avgDelayMinutes": delay,
            "cancellationRate": _first(row, "cancellationRate"),
            "delayType": _first(row, "delayType"),
        },
    )


# ── the registry ─────────────────────────────────────────────────────────────

REGISTRY: list[LayerDef] = [
    LayerDef(
        key="conflict", label="Conflict events", group="conflict",
        color="#e2705a", default_on=True,
        adapters=[EndpointAdapter(
            "/api/conflict/v1/list-events", ("events", "items", "results"),
            make_map_fn(title_keys=("headline", "title", "name", "event"),
                        severity_fn=_sev_generic,
                        meta_keys=("country", "fatalities", "eventType")),
        )],
    ),
    LayerDef(
        key="military", label="Military activity", group="conflict",
        color="#c85a48", default_on=True,
        adapters=[EndpointAdapter(
            "/api/military/v1/list-events", ("events", "items", "results"),
            make_map_fn(title_keys=("headline", "title", "name", "event"),
                        severity_fn=_sev_generic,
                        meta_keys=("country", "assetType", "branch")),
        )],
    ),
    LayerDef(
        key="seismic", label="Earthquakes", group="natural",
        color="#e2a455", default_on=True,
        adapters=[EndpointAdapter(
            "/api/seismology/v1/list-earthquakes", ("earthquakes", "events", "items", "quakes"),
            make_map_fn(title_keys=("place", "title", "region"),
                        severity_fn=_sev_magnitude,
                        meta_keys=("magnitude", "mag", "depthKm", "depth")),
        )],
    ),
    LayerDef(
        key="wildfire", label="Wildfires", group="natural",
        color="#d9773a", default_on=True,
        adapters=[EndpointAdapter(
            "/api/thermal/v1/list-fires", ("fires", "hotspots", "items", "results"),
            make_map_fn(title_keys=("name", "title", "region"),
                        severity_fn=_sev_fire,
                        meta_keys=("frp", "brightness", "confidence")),
        )],
    ),
    LayerDef(
        key="climate_anomaly", label="Climate anomalies", group="climate",
        color="#6fb7cb", default_on=False,
        adapters=[EndpointAdapter(
            "/api/climate/v1/list-climate-anomalies", ("anomalies", "items", "results"),
            make_map_fn(title_keys=("type", "title", "region"),
                        severity_fn=_sev_generic,
                        meta_keys=("tempDelta", "precipDelta", "type")),
        )],
    ),
    LayerDef(
        key="climate_disaster", label="Climate disasters", group="climate",
        color="#5a9bc8", default_on=True,
        adapters=[EndpointAdapter(
            "/api/climate/v1/list-climate-disasters", ("disasters", "items", "results"),
            make_map_fn(title_keys=("title", "name", "type", "country"),
                        severity_fn=_sev_population,
                        meta_keys=("affectedPopulation", "country", "countryCode")),
        )],
    ),
    LayerDef(
        key="air_quality", label="Air quality", group="climate",
        color="#8bbf6f", default_on=False,
        adapters=[EndpointAdapter(
            "/api/climate/v1/list-air-quality-data", ("stations", "items", "results"),
            make_map_fn(title_keys=("city", "station", "name"),
                        severity_fn=_sev_aqi,
                        meta_keys=("aqi", "city", "countryCode")),
        )],
    ),
    LayerDef(
        key="aircraft", label="Aircraft (live)", group="transport",
        color="#b7c0c4", default_on=False,
        adapters=[EndpointAdapter(
            "/api/opensky", ("states", "positions", "aircraft", "items"),
            _aircraft_map_fn,
        )],
    ),
    LayerDef(
        key="airport_delays", label="Airport delays", group="transport",
        color="#e2a455", default_on=True,
        adapters=[EndpointAdapter(
            "/api/aviation/v1/list-airport-delays", ("alerts", "airports", "items", "results"),
            _airport_delays_map_fn,
        )],
    ),
    LayerDef(
        key="maritime", label="Maritime", group="transport",
        color="#7fa8d0", default_on=False,
        adapters=[EndpointAdapter(
            "/api/maritime/v1/list-vessels", ("vessels", "ships", "items", "results"),
            make_map_fn(title_keys=("name", "vesselName", "title", "mmsi"),
                        severity_fn=None,
                        meta_keys=("mmsi", "vesselType", "flag")),
        )],
    ),
]

REGISTRY_BY_KEY: dict[str, LayerDef] = {layer.key: layer for layer in REGISTRY}

GROUPS = ("conflict", "natural", "climate", "transport")
