"""Deterministic mock features per layer.

Served whenever the proxy runs in mock mode (no `WORLDMONITOR_BASE_URL`). This
keeps the whole map buildable/testable before worldmonitor is stood up, and
gives the backend tests a stable target. Coordinates are real places so the map
reads plausibly; values are fixed (no randomness) so tests are stable.
"""
from __future__ import annotations

from .model import MapFeature

_FIXED_TS = "2026-07-24T12:00:00Z"


def _f(layer, id_, lat, lon, title, severity=None, summary=None, meta=None):
    return MapFeature(
        id=f"mock:{layer}:{id_}", layer=layer, lat=lat, lon=lon, title=title,
        severity=severity, ts=_FIXED_TS, summary=summary, meta=meta or {},
        sources=[{"title": "worldmonitor (sample)", "url": "https://worldmonitor.app"}],
    )


_MOCK: dict[str, list[MapFeature]] = {
    "conflict": [
        _f("conflict", "1", 48.379, 31.166, "Shelling reported near frontline", 0.8, "Sample conflict event."),
        _f("conflict", "2", 31.046, 34.851, "Cross-border exchange of fire", 0.6),
        _f("conflict", "3", 15.552, 48.516, "Clashes reported in contested region", 0.5),
    ],
    "military": [
        _f("military", "1", 24.454, 118.079, "Naval exercise underway", 0.5, "Sample military activity."),
        _f("military", "2", 54.687, 25.280, "Air-defense drills announced", 0.4),
        _f("military", "3", 35.907, 127.766, "Joint exercise begins", 0.4),
    ],
    "seismic": [
        _f("seismic", "1", 38.322, 142.369, "M6.4 — off the coast", 0.64, meta={"magnitude": 6.4}),
        _f("seismic", "2", -33.447, -70.673, "M5.1 — central region", 0.51, meta={"magnitude": 5.1}),
        _f("seismic", "3", 37.750, 141.920, "M4.2 — coastal", 0.42, meta={"magnitude": 4.2}),
        _f("seismic", "4", 28.230, 84.731, "M5.8 — mountain range", 0.58, meta={"magnitude": 5.8}),
    ],
    "wildfire": [
        _f("wildfire", "1", 38.576, -121.478, "Active fire — high radiative power", 0.7, meta={"frp": 700}),
        _f("wildfire", "2", -35.280, 149.130, "Bushfire spreading", 0.6, meta={"frp": 600}),
        _f("wildfire", "3", 37.983, 23.727, "Wildfire near hills", 0.45, meta={"frp": 450}),
    ],
    "climate_anomaly": [
        _f("climate_anomaly", "1", 78.923, 11.928, "Temperature anomaly +6.2°C", 0.8, meta={"tempDelta": 6.2}),
        _f("climate_anomaly", "2", -8.784, 34.509, "Precipitation deficit", 0.5, meta={"precipDelta": -40}),
    ],
    "climate_disaster": [
        _f("climate_disaster", "1", 23.685, 90.356, "Flooding — 1.2M affected", 1.0, meta={"affectedPopulation": 1_200_000}),
        _f("climate_disaster", "2", 14.599, 120.984, "Typhoon landfall", 0.7, meta={"affectedPopulation": 700_000}),
        _f("climate_disaster", "3", -19.016, 29.155, "Drought conditions worsening", 0.4, meta={"affectedPopulation": 400_000}),
    ],
    "air_quality": [
        _f("air_quality", "1", 28.614, 77.209, "Delhi — AQI 210", 0.42, meta={"aqi": 210}),
        _f("air_quality", "2", 39.904, 116.407, "Beijing — AQI 168", 0.34, meta={"aqi": 168}),
        _f("air_quality", "3", 34.052, -118.244, "Los Angeles — AQI 92", 0.18, meta={"aqi": 92}),
    ],
    "aircraft": [
        _f("aircraft", "1", 51.470, -0.454, "BAW117", meta={"callsign": "BAW117"}),
        _f("aircraft", "2", 40.641, -73.778, "UAL42", meta={"callsign": "UAL42"}),
        _f("aircraft", "3", 25.253, 55.365, "UAE201", meta={"callsign": "UAE201"}),
        _f("aircraft", "4", 1.364, 103.991, "SIA321", meta={"callsign": "SIA321"}),
    ],
    "airport_delays": [
        _f("airport_delays", "1", 40.6413, -73.7781, "JFK — 62 min avg delay", 0.34, meta={"iata": "JFK", "avgDelayMinutes": 62}),
        _f("airport_delays", "2", 51.4700, -0.4543, "LHR — 38 min avg delay", 0.21, meta={"iata": "LHR", "avgDelayMinutes": 38}),
        _f("airport_delays", "3", 25.2532, 55.3657, "DXB — 24 min avg delay", 0.13, meta={"iata": "DXB", "avgDelayMinutes": 24}),
    ],
    "maritime": [
        _f("maritime", "1", 1.264, 103.840, "Container vessel — Singapore Strait", meta={"vesselType": "cargo"}),
        _f("maritime", "2", 30.447, 32.353, "Tanker — Suez approach", meta={"vesselType": "tanker"}),
        _f("maritime", "3", 12.897, 43.317, "Bulk carrier — Bab-el-Mandeb", meta={"vesselType": "bulk"}),
    ],
}


def mock_features(layer_key: str) -> list[MapFeature]:
    return list(_MOCK.get(layer_key, []))
