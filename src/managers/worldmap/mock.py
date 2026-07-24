"""Deterministic mock features per layer.

Served only when the client is explicitly put in mock mode (WORLDMAP_MOCK / a
test constructing WorldMapClient(mock=True)). The live path needs no mock — the
public sources are keyless — but this keeps offline dev and tests stable.
Coordinates are real places; values are fixed (no randomness) so tests are
deterministic.
"""
from __future__ import annotations

from .model import MapFeature

_FIXED_TS = "2026-07-24T12:00:00Z"


def _f(layer, id_, lat, lon, title, severity=None, summary=None, meta=None):
    return MapFeature(
        id=f"mock:{layer}:{id_}", layer=layer, lat=lat, lon=lon, title=title,
        severity=severity, ts=_FIXED_TS, summary=summary, meta=meta or {},
        sources=[{"title": "sample", "url": "https://example.org"}],
    )


_MOCK: dict[str, list[MapFeature]] = {
    "news": [
        _f("news", "1", 50.45, 30.5, "Diplomatic talks resume in Kyiv", meta={"source": "Sample", "category": "world", "place": "kyiv"}),
        _f("news", "2", 39.9, 116.4, "China outlines new trade policy", meta={"source": "Sample", "category": "world", "place": "china"}),
        _f("news", "3", 38.9, -77.0, "US Senate debates budget bill", meta={"source": "Sample", "category": "world", "place": "united states"}),
    ],
    "earthquakes": [
        _f("earthquakes", "1", 38.322, 142.369, "M6.4 — off the coast of Japan", 0.64, meta={"magnitude": 6.4}),
        _f("earthquakes", "2", -33.447, -70.673, "M5.1 — central Chile", 0.51, meta={"magnitude": 5.1}),
        _f("earthquakes", "3", 28.230, 84.731, "M5.8 — Nepal", 0.58, meta={"magnitude": 5.8}),
    ],
    "wildfires": [
        _f("wildfires", "1", 44.796, -121.014, "Wildfire — Jefferson, Oregon", meta={"magnitudeValue": 800, "magnitudeUnit": "acres"}),
        _f("wildfires", "2", -35.280, 149.130, "Bushfire — near Canberra"),
    ],
    "wildfire_hotspots": [
        _f("wildfire_hotspots", "1", 38.576, -121.478, "Fire hotspot (FRP 84)", 0.84, meta={"frp": 84}),
        _f("wildfire_hotspots", "2", 37.983, 23.727, "Fire hotspot (FRP 55)", 0.55, meta={"frp": 55}),
    ],
    "severe_storms": [
        _f("severe_storms", "1", 14.599, 120.984, "Tropical storm — Philippines"),
        _f("severe_storms", "2", 25.762, -80.191, "Hurricane — off Florida"),
    ],
    "volcanoes": [
        _f("volcanoes", "1", -8.242, 118.001, "Volcanic activity — Indonesia"),
    ],
    "disaster_alerts": [
        _f("disaster_alerts", "1", -17.0, 168.0, "Earthquake — Vanuatu", 0.6, "Magnitude 6M, Depth 44km", meta={"eventType": "Earthquake", "alertLevel": "Orange"}),
        _f("disaster_alerts", "2", 15.2, -75.0, "Cyclone — Caribbean", 1.0, meta={"eventType": "Cyclone", "alertLevel": "Red"}),
        _f("disaster_alerts", "3", 26.8, 88.4, "Flood — South Asia", 0.25, meta={"eventType": "Flood", "alertLevel": "Green"}),
    ],
    "floods": [
        _f("floods", "1", 23.685, 90.356, "Flooding — Bangladesh"),
        _f("floods", "2", -19.016, 29.155, "Flooding — Zimbabwe"),
    ],
    "drought": [
        _f("drought", "1", -8.784, 34.509, "Drought conditions — East Africa"),
    ],
    "sea_lake_ice": [
        _f("sea_lake_ice", "1", 78.923, 11.928, "Sea-ice anomaly — Svalbard"),
    ],
    "air_quality": [
        _f("air_quality", "1", 28.614, 77.209, "Delhi — AQI 210", 0.70, meta={"aqi": 210}),
        _f("air_quality", "2", 39.904, 116.407, "Beijing — AQI 168", 0.56, meta={"aqi": 168}),
    ],
    "conflict": [
        _f("conflict", "1", 48.379, 31.166, "Battle", 0.6, "Sample conflict event.", meta={"fatalities": 30}),
        _f("conflict", "2", 31.046, 34.851, "Explosions/Remote violence", 0.4, meta={"fatalities": 20}),
    ],
    "gdelt_conflict": [
        _f("gdelt_conflict", "1", 50.45, 30.5, "Forces clash near contested area", 0.7, "Kyiv, Ukraine · 18 mentions", meta={"quadClass": 4, "mentions": 18}),
        _f("gdelt_conflict", "2", 31.5, 34.45, "Cross-border strikes reported", 0.5, meta={"quadClass": 4, "mentions": 9}),
    ],
    "aircraft": [
        _f("aircraft", "1", 46.143, 7.917, "TVF38EU", meta={"callsign": "TVF38EU"}),
        _f("aircraft", "2", 40.641, -73.778, "UAL42", meta={"callsign": "UAL42"}),
    ],
    "iss": [
        _f("iss", "1", -29.1, 173.4, "ISS — International Space Station", meta={"altitudeKm": 423, "velocityKmh": 27575}),
    ],
    "launches": [
        _f("launches", "1", 25.997, -97.158, "Starship | Flight 13", summary="SpaceX · Go", meta={"provider": "SpaceX", "status": "Go"}),
        _f("launches", "2", 34.632, -120.611, "Falcon 9 | Starlink", summary="SpaceX · Go", meta={"provider": "SpaceX", "status": "Go"}),
    ],
    "uv_index": [
        _f("uv_index", "1", -33.87, 151.21, "Sydney — UV 9.2", 0.77, "Peak today 11.0", meta={"uv": 9.2}),
        _f("uv_index", "2", 25.20, 55.27, "Dubai — UV 7.1", 0.59, meta={"uv": 7.1}),
        _f("uv_index", "3", 51.51, -0.13, "London — UV 2.3", 0.19, meta={"uv": 2.3}),
    ],
}


def mock_features(layer_key: str) -> list[MapFeature]:
    return list(_MOCK.get(layer_key, []))
