"""Tests for the World Map data layer + endpoints.

Covers normalization (adapters), registry integrity, the client's mock mode /
per-layer isolation / TTL cache, and the FastAPI routes.
"""
import asyncio
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent))

import chatty_web_server as server
from src.managers.worldmonitor import REGISTRY, REGISTRY_BY_KEY, WorldMonitorClient
from src.managers.worldmonitor.model import MapFeature
from src.managers.worldmonitor.registry import (
    GROUPS,
    _aircraft_map_fn,
    _airport_delays_map_fn,
    extract_rows,
    make_map_fn,
)
from src.web import config


# ── Normalization / adapters ─────────────────────────────────────────────────

def test_generic_map_fn_extracts_latlon_and_title():
    fn = make_map_fn(title_keys=("place", "title"))
    feat = fn({"id": "q1", "place": "Off coast", "latitude": 38.3, "longitude": 142.4}, "seismic")
    assert isinstance(feat, MapFeature)
    assert feat.lat == 38.3 and feat.lon == 142.4
    assert feat.title == "Off coast"
    assert feat.layer == "seismic"


def test_map_fn_drops_rows_without_coordinates():
    fn = make_map_fn(title_keys=("title",))
    assert fn({"title": "no coords"}, "seismic") is None


def test_tolerant_lon_key_variants():
    fn = make_map_fn(title_keys=("title",))
    # climate disasters use lat/lng, not lon
    feat = fn({"title": "flood", "lat": 23.6, "lng": 90.3}, "climate_disaster")
    assert feat.lat == 23.6 and feat.lon == 90.3


def test_magnitude_severity_normalized_to_0_1():
    from src.managers.worldmonitor.registry import _sev_magnitude
    fn = make_map_fn(title_keys=("place",), severity_fn=_sev_magnitude)
    feat = fn({"place": "x", "lat": 1, "lon": 2, "magnitude": 6.5}, "seismic")
    assert feat.severity == pytest.approx(0.65)


def test_severity_is_clamped_to_ceiling():
    from src.managers.worldmonitor.registry import _sev_magnitude
    fn = make_map_fn(title_keys=("place",), severity_fn=_sev_magnitude)
    feat = fn({"place": "x", "lat": 1, "lon": 2, "magnitude": 42}, "seismic")
    assert feat.severity == 1.0


def test_aqi_severity_uses_500_scale():
    from src.managers.worldmonitor.registry import _sev_aqi
    fn = make_map_fn(title_keys=("city",), severity_fn=_sev_aqi)
    feat = fn({"city": "Delhi", "lat": 28.6, "lng": 77.2, "aqi": 250}, "air_quality")
    assert feat.severity == pytest.approx(0.5)


def test_aircraft_map_fn_parses_opensky_state_vector():
    # OpenSky: [icao24, callsign, origin_country, ..., lon(5), lat(6), ...]
    state = ["abc123", "BAW117 ", "United Kingdom", 0, 0, -0.454, 51.470, 11000]
    feat = _aircraft_map_fn(state, "aircraft")
    assert feat.lat == 51.470 and feat.lon == -0.454
    assert feat.title == "BAW117"
    assert feat.meta["callsign"] == "BAW117"


def test_aircraft_map_fn_handles_dict_rows():
    feat = _aircraft_map_fn({"callsign": "UAL42", "lat": 40.6, "lon": -73.8}, "aircraft")
    assert feat.title == "UAL42" and feat.lat == 40.6


def test_airport_delays_resolves_iata_to_coordinates():
    feat = _airport_delays_map_fn({"iata": "JFK", "city": "New York", "avgDelayMinutes": 62}, "airport_delays")
    assert feat is not None
    assert feat.lat == pytest.approx(40.6413) and feat.lon == pytest.approx(-73.7781)
    assert feat.severity == pytest.approx(62 / 180.0)


def test_airport_delays_drops_unknown_iata():
    assert _airport_delays_map_fn({"iata": "ZZZ", "avgDelayMinutes": 10}, "airport_delays") is None


# ── extract_rows ─────────────────────────────────────────────────────────────

def test_extract_rows_from_named_key():
    assert extract_rows({"earthquakes": [1, 2]}, ("earthquakes", "items")) == [1, 2]


def test_extract_rows_from_nested_data():
    assert extract_rows({"data": {"items": [3]}}, ("items",)) == [3]


def test_extract_rows_from_bare_list():
    assert extract_rows([9, 8], ("items",)) == [9, 8]


def test_extract_rows_missing_returns_empty():
    assert extract_rows({"nope": 1}, ("items",)) == []


# ── Registry integrity ───────────────────────────────────────────────────────

def test_registry_keys_unique():
    keys = [layer.key for layer in REGISTRY]
    assert len(keys) == len(set(keys))


def test_every_layer_valid():
    for layer in REGISTRY:
        assert layer.group in GROUPS, f"{layer.key} has bad group {layer.group}"
        assert layer.adapters, f"{layer.key} has no adapters"
        assert layer.color.startswith("#") and len(layer.color) == 7


def test_registry_covers_all_four_groups():
    assert {layer.group for layer in REGISTRY} == set(GROUPS)


def test_to_public_omits_callables():
    pub = REGISTRY[0].to_public()
    assert set(pub) == {"key", "label", "group", "color", "default_on"}


# ── Client: mock mode ────────────────────────────────────────────────────────

def test_mock_mode_returns_features_for_all_layers():
    client = WorldMonitorClient(base_url="")  # no base url → mock
    assert client.mode == "mock"
    keys = list(REGISTRY_BY_KEY)
    features, statuses, mock = asyncio.run(client.fetch_features(keys))
    assert mock is True
    assert len(features) > 0
    assert all(st.status == "ok" for st in statuses.values())
    # every requested layer has a status entry
    assert set(statuses) == set(keys)


# ── Client: live mode, per-layer isolation ───────────────────────────────────

def test_per_layer_isolation_one_failure_does_not_break_others():
    async def fake_fetch(path, params):
        if "seismology" in path:
            return {"earthquakes": [
                {"id": "q1", "place": "Off coast", "latitude": 38.3, "longitude": 142.4, "magnitude": 6.5},
            ]}
        if "conflict" in path:
            raise RuntimeError("upstream boom")
        return {}

    client = WorldMonitorClient(base_url="http://wm", api_key="k", ttl=60, fetch_json=fake_fetch)
    assert client.mode == "live"
    features, statuses, mock = asyncio.run(client.fetch_features(["seismic", "conflict"]))
    assert mock is False
    assert statuses["seismic"].status == "ok" and statuses["seismic"].count == 1
    assert statuses["conflict"].status == "error"
    assert "boom" in statuses["conflict"].error
    assert any(f.layer == "seismic" and f.severity == pytest.approx(0.65) for f in features)


def test_unknown_layer_keys_are_ignored():
    client = WorldMonitorClient(base_url="")
    features, statuses, _ = asyncio.run(client.fetch_features(["seismic", "does_not_exist"]))
    assert "does_not_exist" not in statuses
    assert "seismic" in statuses


# ── Client: TTL cache ────────────────────────────────────────────────────────

def test_cache_prevents_refetch_within_ttl():
    calls = {"n": 0}

    async def fake_fetch(path, params):
        calls["n"] += 1
        return {"earthquakes": [{"id": "q1", "place": "x", "lat": 1, "lon": 2, "magnitude": 5}]}

    t = {"v": 0.0}
    client = WorldMonitorClient(base_url="http://wm", ttl=10, fetch_json=fake_fetch, clock=lambda: t["v"])

    asyncio.run(client.fetch_features(["seismic"]))
    assert calls["n"] == 1
    t["v"] = 5.0  # still within ttl
    asyncio.run(client.fetch_features(["seismic"]))
    assert calls["n"] == 1  # served from cache
    t["v"] = 20.0  # past ttl
    asyncio.run(client.fetch_features(["seismic"]))
    assert calls["n"] == 2  # refetched


def test_cache_serves_last_good_on_error():
    calls = {"n": 0}

    async def flaky(path, params):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"earthquakes": [{"id": "q1", "place": "x", "lat": 1, "lon": 2, "magnitude": 5}]}
        raise RuntimeError("later failure")

    t = {"v": 0.0}
    client = WorldMonitorClient(base_url="http://wm", ttl=10, fetch_json=flaky, clock=lambda: t["v"])
    asyncio.run(client.fetch_features(["seismic"]))
    t["v"] = 20.0  # expire cache so it refetches and hits the error
    features, statuses, _ = asyncio.run(client.fetch_features(["seismic"]))
    assert statuses["seismic"].status == "ok"  # last-good served
    assert len(features) == 1


# ── Routes ───────────────────────────────────────────────────────────────────

@pytest.fixture
def client():
    return TestClient(server.app)


def _headers():
    return {"X-API-Key": config.API_KEY}


def test_features_requires_api_key(client):
    resp = client.get("/api/chatty/worldmonitor/features", headers={"X-API-Key": "wrong"})
    assert resp.status_code == 401


def test_layers_route_returns_registry(client):
    resp = client.get("/api/chatty/worldmonitor/layers", headers=_headers())
    assert resp.status_code == 200
    layers = resp.json()["layers"]
    assert len(layers) == len(REGISTRY)
    assert {"key", "label", "group", "color", "default_on"} == set(layers[0])


def test_health_route_reports_mock_when_unconfigured(client):
    resp = client.get("/api/chatty/worldmonitor/health", headers=_headers())
    assert resp.status_code == 200
    body = resp.json()
    # default test env has no WORLDMONITOR_BASE_URL configured
    assert body["mode"] == "mock"
    assert body["configured"] is False


def test_features_route_returns_mock_features(client):
    resp = client.get("/api/chatty/worldmonitor/features?layers=seismic,conflict", headers=_headers())
    assert resp.status_code == 200
    body = resp.json()
    assert body["mock"] is True
    assert body["count"] > 0
    assert set(body["layers"]) == {"seismic", "conflict"}
    feat = body["features"][0]
    assert {"id", "layer", "lat", "lon", "title"} <= set(feat)


def test_features_route_defaults_to_all_layers(client):
    resp = client.get("/api/chatty/worldmonitor/features", headers=_headers())
    assert resp.status_code == 200
    assert set(resp.json()["layers"]) == set(REGISTRY_BY_KEY)
