"""Tests for the World Map data layer + endpoints (direct public-API sources).

Covers the per-source parsers, registry integrity, the client's live/mock modes,
per-layer isolation, key-gated "disabled" status, TTL cache, and the routes.
"""
import asyncio
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent))

import chatty_web_server as server
from src.managers.worldmap import REGISTRY, REGISTRY_BY_KEY, WorldMapClient
from src.managers.worldmap.client import _subst
from src.managers.worldmap.model import ms_to_iso, polygon_centroid
from src.managers.worldmap.gdelt import _title_from_url, parse_gdelt
from src.managers.worldmap.geocode import geolocate, jitter
from src.managers.worldmap.radar import build_radar
from src.managers.worldmap.registry import (
    GROUPS,
    make_openuv_parser,
    parse_acled,
    parse_noozra,
    parse_eonet,
    parse_firms,
    parse_gdacs,
    parse_iss,
    parse_launches,
    parse_opensky,
    parse_usgs,
    parse_waqi,
)
from src.web import config


# ── model helpers ────────────────────────────────────────────────────────────

def test_ms_to_iso_converts_epoch_millis():
    assert ms_to_iso(1784802103909).startswith("2026-")
    assert ms_to_iso(None) is None


def test_polygon_centroid_point_passthrough():
    assert polygon_centroid([-121.0, 44.8]) == (-121.0, 44.8)


def test_polygon_centroid_reduces_polygon():
    ring = [[[0.0, 0.0], [2.0, 0.0], [2.0, 2.0], [0.0, 2.0]]]
    lon, lat = polygon_centroid(ring)
    assert lon == pytest.approx(1.0) and lat == pytest.approx(1.0)


# ── parsers ──────────────────────────────────────────────────────────────────

def test_parse_usgs_geojson():
    raw = {"features": [{
        "id": "tx1", "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [-100.976, 35.902, 5.6]},
        "properties": {"mag": 5.0, "place": "Texas", "time": 1784802103909,
                       "url": "https://usgs/eq/tx1"},
    }]}
    feats = parse_usgs(raw, "earthquakes")
    assert len(feats) == 1
    f = feats[0]
    assert f.lat == 35.902 and f.lon == -100.976
    assert f.title == "Texas"
    assert f.severity == pytest.approx(0.5)
    assert f.meta["depthKm"] == 5.6
    assert f.sources[0]["url"] == "https://usgs/eq/tx1"
    assert f.ts.startswith("2026-")


def test_parse_eonet_point_and_polygon():
    raw = {"events": [
        {"id": "p", "title": "Wildfire A", "sources": [{"id": "IRWIN", "url": "http://x"}],
         "geometry": [{"date": "2026-07-23T11:55:00Z", "type": "Point",
                       "coordinates": [-121.0, 44.8], "magnitudeValue": 800, "magnitudeUnit": "acres"}]},
        {"id": "poly", "title": "Storm B",
         "geometry": [{"date": "2026-07-23T00:00:00Z", "type": "Polygon",
                       "coordinates": [[[0.0, 0.0], [2.0, 0.0], [2.0, 2.0], [0.0, 2.0]]]}]},
    ]}
    feats = parse_eonet(raw, "wildfires")
    assert len(feats) == 2
    assert feats[0].lat == 44.8 and feats[0].meta["magnitudeValue"] == 800
    assert feats[0].sources[0]["url"] == "http://x"
    assert feats[1].lon == pytest.approx(1.0) and feats[1].lat == pytest.approx(1.0)


def test_parse_opensky_state_vectors():
    raw = {"states": [
        ["abc", "BAW117 ", "United Kingdom", 0, 0, -0.454, 51.470, 11000, False, 250],
        ["def", None, "France", 0, 0, 7.9, 46.1, 10000, False, 228],
    ]}
    feats = parse_opensky(raw, "aircraft")
    assert len(feats) == 2
    assert feats[0].title == "BAW117" and feats[0].lat == 51.470
    assert feats[1].title == "Aircraft"  # blank callsign


def test_parse_opensky_skips_null_coords():
    raw = {"states": [["x", "Y", "US", 0, 0, None, None, 0]]}
    assert parse_opensky(raw, "aircraft") == []


def test_parse_firms_csv_sorts_by_frp():
    csv_text = (
        "latitude,longitude,bright_ti4,acq_date,acq_time,confidence,frp\n"
        "10.0,20.0,300,2026-07-24,1130,n,15.0\n"
        "11.0,21.0,320,2026-07-24,1131,n,88.0\n"
    )
    feats = parse_firms(csv_text, "wildfire_hotspots")
    assert len(feats) == 2
    assert feats[0].meta["frp"] == 88.0  # highest FRP first
    assert feats[0].severity == pytest.approx(0.88)
    assert feats[0].ts == "2026-07-24T11:31:00Z"


def test_parse_waqi_skips_missing_aqi():
    raw = {"status": "ok", "data": [
        {"lat": 28.6, "lon": 77.2, "aqi": "210", "uid": 1, "station": {"name": "Delhi"}},
        {"lat": 1.0, "lon": 2.0, "aqi": "-", "uid": 2, "station": {"name": "NoData"}},
    ]}
    feats = parse_waqi(raw, "air_quality")
    assert len(feats) == 1
    assert feats[0].meta["aqi"] == 210
    assert feats[0].severity == pytest.approx(210 / 300.0)


def test_parse_gdacs_alertlevel_severity_and_type():
    raw = {"features": [{
        "geometry": {"type": "Point", "coordinates": [168.0, -17.0]},
        "properties": {"eventid": "e1", "eventtype": "EQ", "eventname": "",
                       "alertlevel": "Orange", "country": "Vanuatu", "fromdate": "2026-07-24T21:37:56",
                       "severitydata": {"severitytext": "Magnitude 6M"},
                       "url": {"report": "https://gdacs/e1"}},
    }]}
    feats = parse_gdacs(raw, "disaster_alerts")
    assert len(feats) == 1
    f = feats[0]
    assert f.lat == -17.0 and f.lon == 168.0
    assert f.title == "Earthquake — Vanuatu"  # eventtype code expanded, country as name
    assert f.severity == pytest.approx(0.6)   # Orange
    assert f.sources[0]["url"] == "https://gdacs/e1"


def test_parse_iss_single_object():
    feats = parse_iss({"name": "iss", "latitude": -29.1, "longitude": 173.4,
                       "altitude": 423.2, "velocity": 27575.6}, "iss")
    assert len(feats) == 1
    assert feats[0].lat == -29.1 and feats[0].lon == 173.4
    assert feats[0].meta["altitudeKm"] == pytest.approx(423.2)


def test_parse_iss_rejects_non_dict():
    assert parse_iss([], "iss") == []


def test_parse_launches_uses_pad_coords():
    raw = {"results": [{
        "id": "l1", "name": "Starship | Flight 13", "net": "2026-07-24T22:51:00Z",
        "status": {"abbrev": "Go"},
        "launch_service_provider": {"name": "SpaceX"},
        "pad": {"name": "OLP 2", "latitude": "25.99677", "longitude": "-97.15799",
                "location": {"name": "Starbase"}},
    }]}
    feats = parse_launches(raw, "launches")
    assert len(feats) == 1
    f = feats[0]
    assert f.lat == pytest.approx(25.99677) and f.lon == pytest.approx(-97.15799)
    assert f.title == "Starship | Flight 13"
    assert f.summary == "SpaceX · Go"
    assert f.meta["location"] == "Starbase"


def test_launches_layer_has_longer_cache_ttl():
    assert REGISTRY_BY_KEY["launches"].cache_ttl == 900


# ── radar (raster overlay) ───────────────────────────────────────────────────

def test_build_radar_makes_tile_template():
    catalog = {"host": "https://tilecache.rainviewer.com",
               "radar": {"past": [{"time": 1, "path": "/v2/radar/aaa"},
                                  {"time": 2, "path": "/v2/radar/bbb"}],
                         "nowcast": [{"time": 3, "path": "/v2/radar/ccc"}]}}
    r = build_radar(catalog)
    assert r["tile_url"] == "https://tilecache.rainviewer.com/v2/radar/bbb/256/{z}/{x}/{y}/2/1_1.png"
    assert len(r["frames"]) == 3  # past + nowcast
    assert r["updated_at"] == 2


def test_build_radar_none_without_frames():
    assert build_radar({"host": "h", "radar": {"past": []}}) is None


def test_radar_layer_is_raster_kind():
    radar = REGISTRY_BY_KEY["radar"]
    assert radar.kind == "raster"
    assert radar.adapters == []
    assert radar.to_public()["kind"] == "raster"


def test_features_route_skips_raster_layers(client):
    with patch("src.web.routers.worldmap._client", WorldMapClient(mock=True)):
        resp = client.get("/api/chatty/worldmap/features?layers=earthquakes,radar", headers=_headers())
    # radar is raster → excluded from the point-features response entirely
    assert set(resp.json()["layers"]) == {"earthquakes"}


def test_radar_route_mock(client):
    import src.web.routers.worldmap as wm
    with patch.object(wm.config, "WORLDMAP_MOCK", True):
        resp = client.get("/api/chatty/worldmap/radar", headers=_headers())
    assert resp.status_code == 200
    assert resp.json() == {"tile_url": None, "mock": True}


# ── OpenUV (per-city, key-gated) ─────────────────────────────────────────────

def test_make_openuv_parser_unwraps_result_and_stamps_coords():
    parse = make_openuv_parser("Dubai", 25.2, 55.27)
    # OpenUV nests fields under "result"
    feats = parse({"result": {"uv": 7.12, "uv_max": 9.5, "uv_time": "2026-07-24T10:00:00Z", "ozone": 290}}, "uv_index")
    assert len(feats) == 1
    f = feats[0]
    assert f.lat == 25.2 and f.lon == 55.27
    assert f.title == "Dubai — UV 7.1"
    assert f.severity == pytest.approx(7.12 / 12.0)
    assert f.meta["uv"] == 7.12
    assert f.summary == "Peak today 9.5"


def test_uv_layer_key_gated_and_cached():
    uv = REGISTRY_BY_KEY["uv_index"]
    assert uv.cache_ttl == 21600
    assert all(a.requires_env == ("OPENUV_KEY",) for a in uv.adapters)
    assert all(a.headers.get("x-access-token") == "{OPENUV_KEY}" for a in uv.adapters)


def test_parse_acled_uses_fatalities_for_severity():
    raw = {"data": [{"event_id_cnty": "SYR1", "latitude": "34.8", "longitude": "38.9",
                     "event_type": "Battle", "fatalities": "25", "event_date": "2026-07-20",
                     "country": "Syria", "notes": "x"}]}
    feats = parse_acled(raw, "conflict")
    assert len(feats) == 1
    assert feats[0].lat == 34.8 and feats[0].title == "Battle"
    assert feats[0].severity == pytest.approx(0.5)


# ── env substitution ─────────────────────────────────────────────────────────

def test_subst_fills_env(monkeypatch):
    monkeypatch.setenv("WAQI_TOKEN", "secret123")
    assert _subst("https://api/?token={WAQI_TOKEN}") == "https://api/?token=secret123"


# ── GDELT raw events ─────────────────────────────────────────────────────────

def _gdelt_row(gid="1", quad="4", gold="-6.0", mentions="12", tone="-3.1",
               lat="50.45", lon="30.52", geoname="Kyiv, Ukraine", a1="RUSSIA",
               url="https://ex.com/news/troops-clash-near-border-city"):
    r = [""] * 61
    r[0] = gid; r[6] = a1; r[26] = "190"; r[29] = quad; r[30] = gold
    r[31] = mentions; r[34] = tone; r[52] = geoname; r[56] = lat; r[57] = lon; r[60] = url
    return r


def test_parse_gdelt_keeps_conflict_with_geo():
    feats = parse_gdelt([_gdelt_row()], "gdelt_conflict")
    assert len(feats) == 1
    f = feats[0]
    assert f.lat == 50.45 and f.lon == 30.52
    assert f.severity == pytest.approx(0.6)  # -(-6)/10
    assert f.meta["mentions"] == 12 and f.meta["quadClass"] == 4
    assert f.sources[0]["url"].startswith("https://ex.com")
    assert "Troops Clash Near Border City" in f.title or f.title.startswith("Troops clash")


def test_parse_gdelt_drops_non_conflict_and_missing_geo():
    rows = [
        _gdelt_row(gid="a", quad="1"),          # cooperation → dropped
        _gdelt_row(gid="b", lat="", lon=""),    # no geo → dropped
        _gdelt_row(gid="c", quad="3"),          # verbal conflict → kept
    ]
    feats = parse_gdelt(rows, "gdelt_conflict")
    assert [f.id for f in feats] == ["gdelt:c"]


def test_parse_gdelt_sorts_by_mentions():
    rows = [_gdelt_row(gid="low", mentions="2"), _gdelt_row(gid="high", mentions="40")]
    feats = parse_gdelt(rows, "gdelt_conflict")
    assert feats[0].id == "gdelt:high"


def test_title_from_url_slug():
    assert _title_from_url("https://site.com/world/russia-launches-major-offensive.html") == "Russia launches major offensive"
    assert _title_from_url("https://site.com/12345") is None  # too short / numeric


# ── news geolocation ─────────────────────────────────────────────────────────

def test_geolocate_matches_country():
    r = geolocate("China outlines new five-year trade policy")
    assert r is not None and r[2] == "china"
    assert r[0] == pytest.approx(39.9) and r[1] == pytest.approx(116.4)


def test_geolocate_prefers_leftmost_multiword():
    # "South Korea" (multi-word) should win over a later bare country
    r = geolocate("South Korea and Japan hold summit")
    assert r[2] == "south korea"


def test_geolocate_demonym():
    r = geolocate("Ukrainian forces advance near the border")
    assert r[2] == "ukrainian"
    assert r[0] == pytest.approx(50.45)  # resolves to Ukraine's coords


def test_geolocate_none_when_no_place():
    assert geolocate("Local judge demands answers in court case") is None
    assert geolocate("") is None


def test_jitter_is_deterministic_and_bounded():
    assert jitter("abc") == jitter("abc")
    assert abs(jitter("xyz")) <= 0.4


def test_parse_noozra_geolocates_and_drops_unplaceable():
    raw = {"articles": [
        {"id": "1", "headline": "France announces new EU proposal", "url": "http://x/1",
         "source": "AFP", "category": "world", "published_at": "2026-07-24T10:00:00Z"},
        {"id": "2", "headline": "Local council approves parking rules", "source": "Local", "category": "world"},
    ]}
    feats = parse_noozra(raw, "news")
    assert len(feats) == 1  # the placeless one is dropped
    f = feats[0]
    assert f.title == "France announces new EU proposal"
    assert f.meta["place"] == "france"
    assert abs(f.lat - 48.9) <= 0.4 and abs(f.lon - 2.3) <= 0.4  # France + jitter
    assert f.sources[0]["url"] == "http://x/1"


def test_news_group_registered():
    assert "news" in GROUPS
    assert REGISTRY_BY_KEY["news"].group == "news"


# ── registry integrity ───────────────────────────────────────────────────────

def test_registry_keys_unique_and_valid():
    keys = [l.key for l in REGISTRY]
    assert len(keys) == len(set(keys))
    for layer in REGISTRY:
        assert layer.group in GROUPS
        assert layer.adapters or layer.kind == "raster"  # raster overlays have no point adapters
        assert layer.color.startswith("#") and len(layer.color) == 7


def test_registry_covers_all_groups():
    assert {l.group for l in REGISTRY} == set(GROUPS)


def test_key_gated_layers_declare_requires_env():
    aq = REGISTRY_BY_KEY["air_quality"].adapters[0]
    assert aq.requires_env == ("WAQI_TOKEN",)
    conflict = REGISTRY_BY_KEY["conflict"].adapters[0]
    assert set(conflict.requires_env) == {"ACLED_KEY", "ACLED_EMAIL"}


# ── client: mock mode ────────────────────────────────────────────────────────

def test_mock_mode_returns_features():
    client = WorldMapClient(mock=True)
    assert client.mode == "mock"
    feats, statuses, mock = asyncio.run(client.fetch_features(["earthquakes", "wildfires"]))
    assert mock is True and len(feats) > 0
    assert all(s.status == "ok" for s in statuses.values())


# ── client: live per-layer isolation ─────────────────────────────────────────

def test_per_layer_isolation():
    async def fake_fetch(adapter):
        if "earthquake" in adapter.url:
            return {"features": [{"id": "q", "geometry": {"coordinates": [10, 20]},
                                  "properties": {"mag": 6.0, "place": "x", "time": 1784802103909}}]}
        raise RuntimeError("eonet down")

    client = WorldMapClient(fetch=fake_fetch)
    assert client.mode == "live"
    feats, statuses, mock = asyncio.run(client.fetch_features(["earthquakes", "wildfires"]))
    assert mock is False
    assert statuses["earthquakes"].status == "ok" and statuses["earthquakes"].count == 1
    assert statuses["wildfires"].status == "error" and "down" in statuses["wildfires"].error
    assert any(f.layer == "earthquakes" for f in feats)


# ── client: key-gated disabled ───────────────────────────────────────────────

def test_layer_disabled_when_key_missing(monkeypatch):
    monkeypatch.delenv("WAQI_TOKEN", raising=False)
    client = WorldMapClient()  # live; disabled short-circuits before any network call
    feats, statuses, _ = asyncio.run(client.fetch_features(["air_quality"]))
    assert statuses["air_quality"].status == "disabled"
    assert "WAQI_TOKEN" in statuses["air_quality"].note
    assert feats == []


def test_layer_enabled_when_key_present(monkeypatch):
    monkeypatch.setenv("WAQI_TOKEN", "tok")

    async def fake_fetch(adapter):
        return {"status": "ok", "data": [
            {"lat": 1.0, "lon": 2.0, "aqi": "50", "uid": 9, "station": {"name": "S"}}]}

    client = WorldMapClient(fetch=fake_fetch)
    feats, statuses, _ = asyncio.run(client.fetch_features(["air_quality"]))
    assert statuses["air_quality"].status == "ok"
    assert len(feats) == 1


# ── client: TTL cache ────────────────────────────────────────────────────────

def test_cache_within_ttl():
    calls = {"n": 0}

    async def fake_fetch(adapter):
        calls["n"] += 1
        return {"features": [{"id": "q", "geometry": {"coordinates": [1, 2]},
                              "properties": {"mag": 5, "place": "x", "time": 1}}]}

    t = {"v": 0.0}
    client = WorldMapClient(fetch=fake_fetch, ttl=10, clock=lambda: t["v"])
    asyncio.run(client.fetch_features(["earthquakes"]))
    assert calls["n"] == 1
    t["v"] = 5.0
    asyncio.run(client.fetch_features(["earthquakes"]))
    assert calls["n"] == 1  # cached
    t["v"] = 20.0
    asyncio.run(client.fetch_features(["earthquakes"]))
    assert calls["n"] == 2  # expired → refetched


# ── routes ───────────────────────────────────────────────────────────────────

@pytest.fixture
def client():
    return TestClient(server.app)


def _headers():
    return {"X-API-Key": config.API_KEY}


def test_features_requires_api_key(client):
    assert client.get("/api/chatty/worldmap/features", headers={"X-API-Key": "wrong"}).status_code == 401


def test_layers_route_returns_registry(client):
    resp = client.get("/api/chatty/worldmap/layers", headers=_headers())
    assert resp.status_code == 200
    layers = resp.json()["layers"]
    assert len(layers) == len(REGISTRY)
    assert {"key", "label", "group", "color", "default_on", "kind"} == set(layers[0])


def test_health_route(client):
    resp = client.get("/api/chatty/worldmap/health", headers=_headers())
    assert resp.status_code == 200
    body = resp.json()
    assert body["mode"] in ("live", "mock")
    assert set(body["sources"]) == {"firms", "waqi", "acled"}


def test_features_route_mock(client):
    # Swap the module client for a deterministic mock one so we don't hit the network.
    with patch("src.web.routers.worldmap._client", WorldMapClient(mock=True)):
        resp = client.get("/api/chatty/worldmap/features?layers=earthquakes,wildfires", headers=_headers())
    assert resp.status_code == 200
    body = resp.json()
    assert body["mock"] is True and body["count"] > 0
    assert set(body["layers"]) == {"earthquakes", "wildfires"}
    assert {"id", "layer", "lat", "lon", "title"} <= set(body["features"][0])
