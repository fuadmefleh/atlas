"""Layer registry — the single source of truth for what the map shows.

Each layer is backed by one or more `SourceAdapter`s. An adapter carries an
*absolute* URL to a public data API, a parser that turns that API's response
into `MapFeature`s, and (for key-gated sources) the env vars it needs. Adding a
new source later is a matter of appending a `LayerDef` here — no new routes, no
frontend changes.

Sources (all direct, no worldmonitor):
  • USGS      earthquakes            — keyless GeoJSON
  • NASA EONET natural/climate events — keyless JSON (per category)
  • OpenSky   live aircraft           — keyless JSON (state vectors)
  • NASA FIRMS wildfire hotspots      — key: NASA_FIRMS_MAP_KEY (CSV)
  • WAQI      air-quality stations    — key: WAQI_TOKEN
  • ACLED     armed-conflict events   — key: ACLED_KEY + ACLED_EMAIL
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from src.core.logging_config import get_api_logger
from .gdelt import LASTUPDATE as GDELT_LASTUPDATE, fetch_gdelt_rows, parse_gdelt
from .geocode import geolocate, jitter
from .model import (
    MapFeature,
    _num,
    clamp01,
    ms_to_iso,
    polygon_centroid,
)

logger = get_api_logger()

Parser = Callable[[Any, str], list]

# Global feeds can be enormous; cap points so the map (and payload) stay sane.
OPENSKY_CAP = 1500
FIRMS_CAP = 2000


@dataclass
class SourceAdapter:
    url: str  # absolute; {ENV_VAR} placeholders are filled from the environment
    parse: Parser
    params: dict = field(default_factory=dict)
    headers: dict = field(default_factory=dict)
    response_type: str = "json"  # "json" | "text"
    requires_env: tuple = ()  # env vars that must be set, else the layer is disabled
    # Optional custom async fetch(timeout) → raw, for multi-step / binary sources
    # (e.g. GDELT: lastupdate.txt → download zip → CSV rows) that don't fit a
    # single HTTP GET. When set, `url`/`params`/`response_type` are ignored.
    fetch: Optional[Callable] = None


@dataclass
class LayerDef:
    key: str
    label: str
    group: str  # conflict | natural | climate | transport
    color: str
    default_on: bool
    adapters: list
    cache_ttl: Optional[int] = None  # per-layer override (for rate-limited sources)
    kind: str = "points"  # "points" (deck.gl markers) | "raster" (map tile overlay, e.g. radar)

    def to_public(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "group": self.group,
            "color": self.color,
            "default_on": self.default_on,
            "kind": self.kind,
        }


# ── parsers ──────────────────────────────────────────────────────────────────

def parse_usgs(raw: Any, layer: str) -> list:
    out = []
    for f in (raw.get("features") if isinstance(raw, dict) else []) or []:
        geom = f.get("geometry") or {}
        coords = geom.get("coordinates") or []
        if len(coords) < 2:
            continue
        lon, lat = _num(coords[0]), _num(coords[1])
        if lat is None or lon is None:
            continue
        p = f.get("properties") or {}
        mag = _num(p.get("mag"))
        out.append(MapFeature(
            id=str(f.get("id") or f"usgs:{lat},{lon}"),
            layer=layer, lat=lat, lon=lon,
            title=p.get("place") or "Earthquake",
            severity=clamp01(mag / 10.0) if mag is not None else None,
            ts=ms_to_iso(p.get("time")),
            summary=f"Magnitude {mag}" if mag is not None else None,
            meta={"magnitude": mag, "depthKm": _num(coords[2]) if len(coords) > 2 else None},
            sources=[{"title": "USGS", "url": p["url"]}] if p.get("url") else [],
        ))
    return out


def parse_eonet(raw: Any, layer: str) -> list:
    out = []
    for e in (raw.get("events") if isinstance(raw, dict) else []) or []:
        geoms = e.get("geometry") or []
        if not geoms:
            continue
        g = geoms[-1]  # most recent geometry
        pt = polygon_centroid(g.get("coordinates"))
        if not pt:
            continue
        lon, lat = pt
        mv = _num(g.get("magnitudeValue"))
        unit = g.get("magnitudeUnit")
        srcs = [{"title": s.get("id") or "source", "url": s["url"]}
                for s in (e.get("sources") or []) if s.get("url")]
        out.append(MapFeature(
            id=str(e.get("id") or f"eonet:{lat},{lon}"),
            layer=layer, lat=lat, lon=lon,
            title=e.get("title") or layer.replace("_", " ").title(),
            severity=None,  # EONET magnitude units vary by category; not normalizable
            ts=g.get("date"),
            summary=e.get("description") or (f"{mv} {unit}" if mv is not None else None),
            meta={"magnitudeValue": mv, "magnitudeUnit": unit},
            sources=srcs,
        ))
    return out


def _aircraft_from_state(s: Any, layer: str):
    """OpenSky state vector → MapFeature. [icao24,callsign,country,...,lon(5),lat(6),alt(7),...,vel(9)]"""
    if not isinstance(s, (list, tuple)) or len(s) < 7:
        return None
    lon, lat = _num(s[5]), _num(s[6])
    if lat is None or lon is None:
        return None
    callsign = (str(s[1]).strip() if s[1] else "")
    return MapFeature(
        id=f"ac:{s[0]}",
        layer=layer, lat=lat, lon=lon,
        title=callsign or "Aircraft",
        meta={
            "callsign": callsign,
            "country": s[2],
            "altitudeM": _num(s[7]) if len(s) > 7 else None,
            "velocityMs": _num(s[9]) if len(s) > 9 else None,
        },
    )


def parse_opensky(raw: Any, layer: str) -> list:
    states = (raw.get("states") if isinstance(raw, dict) else None) or []
    feats = [f for f in (_aircraft_from_state(s, layer) for s in states) if f]
    if len(feats) > OPENSKY_CAP:
        logger.info("worldmap: OpenSky returned %d aircraft, capping to %d", len(feats), OPENSKY_CAP)
        feats = feats[:OPENSKY_CAP]
    return feats


def parse_firms(text: Any, layer: str) -> list:
    """NASA FIRMS area CSV → hotspots, capped to the highest-FRP points."""
    feats = []
    for r in csv.DictReader(io.StringIO(text if isinstance(text, str) else "")):
        lat, lon = _num(r.get("latitude")), _num(r.get("longitude"))
        if lat is None or lon is None:
            continue
        frp = _num(r.get("frp"))
        t = str(r.get("acq_time", "")).zfill(4)
        acq = f"{r.get('acq_date', '')}T{t[:2]}:{t[2:]}:00Z" if r.get("acq_date") else None
        feats.append(MapFeature(
            id=f"firms:{lat},{lon},{r.get('acq_date')},{r.get('acq_time')}",
            layer=layer, lat=lat, lon=lon,
            title=f"Fire hotspot (FRP {frp})" if frp is not None else "Fire hotspot",
            severity=clamp01(frp / 100.0) if frp is not None else None,
            ts=acq,
            meta={"frp": frp, "confidence": r.get("confidence"), "brightnessK": _num(r.get("bright_ti4"))},
            sources=[{"title": "NASA FIRMS", "url": "https://firms.modaps.eosdis.nasa.gov/"}],
        ))
    feats.sort(key=lambda f: (f.meta.get("frp") or 0), reverse=True)
    if len(feats) > FIRMS_CAP:
        logger.info("worldmap: FIRMS returned %d hotspots, capping to %d", len(feats), FIRMS_CAP)
        feats = feats[:FIRMS_CAP]
    return feats


def parse_waqi(raw: Any, layer: str) -> list:
    if not isinstance(raw, dict) or raw.get("status") != "ok":
        return []
    out = []
    for st in raw.get("data") or []:
        lat, lon, aqi = _num(st.get("lat")), _num(st.get("lon")), _num(st.get("aqi"))
        if lat is None or lon is None or aqi is None:  # aqi "-" → None → skip
            continue
        name = (st.get("station") or {}).get("name") or "Station"
        out.append(MapFeature(
            id=f"waqi:{st.get('uid')}",
            layer=layer, lat=lat, lon=lon,
            title=f"{name} — AQI {int(aqi)}",
            severity=clamp01(aqi / 300.0),  # 300+ = hazardous
            meta={"aqi": aqi, "station": name},
            sources=[{"title": "WAQI", "url": "https://waqi.info/"}],
        ))
    return out


_GDACS_TYPES = {"EQ": "Earthquake", "TC": "Cyclone", "FL": "Flood",
                "WF": "Wildfire", "VO": "Volcano", "DR": "Drought"}
_GDACS_SEVERITY = {"green": 0.25, "orange": 0.6, "red": 1.0}


def parse_gdacs(raw: Any, layer: str) -> list:
    """GDACS multi-hazard GeoJSON → alert-scored disaster events."""
    out = []
    for f in (raw.get("features") if isinstance(raw, dict) else []) or []:
        coords = (f.get("geometry") or {}).get("coordinates") or []
        if len(coords) < 2:
            continue
        lon, lat = _num(coords[0]), _num(coords[1])
        if lat is None or lon is None:
            continue
        p = f.get("properties") or {}
        etype = _GDACS_TYPES.get(p.get("eventtype"), p.get("eventtype") or "Event")
        name = p.get("eventname") or p.get("name") or ""
        # Prefix the hazard type unless the name already conveys it (GDACS names
        # like "Earthquake in Vanuatu" already do; cyclone names like "FAUSTO-26"
        # don't). Fall back to type + country when there's no name at all.
        if name:
            title = name if etype.lower() in name.lower() else f"{etype} — {name}"
        else:
            title = f"{etype} — {p.get('country')}" if p.get("country") else etype
        sev = p.get("severitydata") or {}
        url = p.get("url") or {}
        report = url.get("report") if isinstance(url, dict) else (url if isinstance(url, str) else None)
        out.append(MapFeature(
            id=str(p.get("eventid") or f"gdacs:{lat},{lon}"),
            layer=layer, lat=lat, lon=lon,
            title=title,
            severity=_GDACS_SEVERITY.get(str(p.get("alertlevel", "")).lower()),
            ts=p.get("fromdate"),
            summary=sev.get("severitytext") or p.get("description"),
            meta={"eventType": etype, "alertLevel": p.get("alertlevel"),
                  "country": p.get("country"), "severity": sev.get("severity")},
            sources=[{"title": "GDACS", "url": report}] if report else [],
        ))
    return out


def parse_noozra(raw: Any, layer: str) -> list:
    """Noozra headlines → points, geolocated from the headline text (+ description).

    Headlines with no recognizable place are dropped. Overlapping headlines about
    the same place are fanned out with a small deterministic jitter.
    """
    arts = raw.get("articles") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    out = []
    for a in arts or []:
        if not isinstance(a, dict):
            continue
        headline = a.get("headline") or a.get("title") or ""
        desc = a.get("description") or ""
        loc = geolocate(headline) or geolocate(desc)
        if not loc:
            continue
        lat, lon, place = loc
        art_id = str(a.get("id") or f"{headline[:24]}")
        out.append(MapFeature(
            id=f"news:{art_id}", layer=layer,
            lat=lat + jitter(art_id + "a"), lon=lon + jitter(art_id + "b"),
            title=headline,
            ts=a.get("published_at"),
            summary=desc or None,
            meta={"source": a.get("source"), "category": a.get("category"), "place": place},
            sources=[{"title": a.get("source") or "Read", "url": a["url"]}] if a.get("url") else [],
        ))
    return out


def make_openuv_parser(city: str, lat: float, lon: float) -> Parser:
    """OpenUV returns UV for one point (no coords in the body), so each city gets
    a parser closure that stamps the response onto that city's location."""
    def _parse(raw: Any, layer: str) -> list:
        if not isinstance(raw, dict):
            return []
        data = raw.get("result") if isinstance(raw.get("result"), dict) else raw  # OpenUV nests under "result"
        uv = _num(data.get("uv"))
        if uv is None:
            return []
        uv_max = _num(data.get("uv_max"))
        return [MapFeature(
            id=f"uv:{city}", layer=layer, lat=lat, lon=lon,
            title=f"{city} — UV {uv:.1f}",  # current UV (0 at night — an accurate day/night gradient)
            severity=clamp01(uv / 12.0),  # UV 11+ is "extreme"
            ts=data.get("uv_time"),
            summary=(f"Peak today {uv_max:.1f}" if uv_max is not None else None),
            meta={"uv": round(uv, 2), "uvMax": uv_max, "ozone": data.get("ozone")},
            sources=[{"title": "OpenUV", "url": "https://www.openuv.io/"}],
        )]
    return _parse


def parse_launches(raw: Any, layer: str) -> list:
    """Launch Library 2 upcoming launches → points at each launch pad."""
    out = []
    for x in (raw.get("results") if isinstance(raw, dict) else []) or []:
        pad = x.get("pad") or {}
        lat, lon = _num(pad.get("latitude")), _num(pad.get("longitude"))
        if lat is None or lon is None:
            continue
        status = (x.get("status") or {}).get("abbrev") or (x.get("status") or {}).get("name")
        prov = (x.get("launch_service_provider") or {}).get("name")
        out.append(MapFeature(
            id=str(x.get("id") or f"launch:{lat},{lon}"),
            layer=layer, lat=lat, lon=lon,
            title=x.get("name") or "Launch",
            ts=x.get("net"),
            summary=" · ".join(v for v in [prov, status] if v) or None,
            meta={"pad": pad.get("name"), "provider": prov, "status": status,
                  "location": (pad.get("location") or {}).get("name")},
            sources=[{"title": "The Space Devs", "url": "https://thespacedevs.com/"}],
        ))
    return out


def parse_iss(raw: Any, layer: str) -> list:
    """wheretheiss.at single-object response → the ISS's live position."""
    if not isinstance(raw, dict):
        return []
    lat, lon = _num(raw.get("latitude")), _num(raw.get("longitude"))
    if lat is None or lon is None:
        return []
    return [MapFeature(
        id="iss", layer=layer, lat=lat, lon=lon,
        title="ISS — International Space Station",
        meta={"altitudeKm": _num(raw.get("altitude")), "velocityKmh": _num(raw.get("velocity"))},
        sources=[{"title": "wheretheiss.at", "url": "https://wheretheiss.at/"}],
    )]


def parse_acled(raw: Any, layer: str) -> list:
    out = []
    for e in (raw.get("data") if isinstance(raw, dict) else []) or []:
        lat, lon = _num(e.get("latitude")), _num(e.get("longitude"))
        if lat is None or lon is None:
            continue
        fatalities = _num(e.get("fatalities")) or 0
        out.append(MapFeature(
            id=str(e.get("event_id_cnty") or e.get("data_id") or f"acled:{lat},{lon}"),
            layer=layer, lat=lat, lon=lon,
            title=e.get("event_type") or "Conflict event",
            severity=clamp01(fatalities / 50.0),
            ts=e.get("event_date"),
            summary=e.get("notes"),
            meta={
                "event_type": e.get("event_type"),
                "sub_event_type": e.get("sub_event_type"),
                "country": e.get("country"),
                "fatalities": fatalities,
                "actors": " / ".join(x for x in [e.get("actor1"), e.get("actor2")] if x),
            },
            sources=[{"title": e.get("source") or "ACLED", "url": "https://acleddata.com/"}],
        ))
    return out


# ── source URLs ──────────────────────────────────────────────────────────────

USGS_QUAKE = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/2.5_day.geojson"
EONET = "https://eonet.gsfc.nasa.gov/api/v3/events"
OPENSKY = "https://opensky-network.org/api/states/all"
FIRMS = "https://firms.modaps.eosdis.nasa.gov/api/area/csv/{NASA_FIRMS_MAP_KEY}/VIIRS_SNPP_NRT/world/1"
WAQI = "https://api.waqi.info/map/bounds"
ACLED = "https://api.acleddata.com/acled/read"
GDACS = "https://www.gdacs.org/gdacsapi/api/events/geteventlist/EVENTS4APP"
ISS = "https://api.wheretheiss.at/v1/satellites/25544"
LAUNCHES = "https://ll.thespacedevs.com/2.2.0/launch/upcoming/"
OPENUV = "https://api.openuv.io/api/v1/uv"
NOOZRA = "https://noozra.com/api/articles"

# OpenUV is a point-query API with a tight free quota (~50 req/day), so the UV
# layer samples a spread of major cities rather than a grid. Long cache + off by
# default keeps it well under quota.
_UV_CITIES = [
    ("Sydney", -33.87, 151.21), ("Singapore", 1.35, 103.82), ("Nairobi", -1.29, 36.82),
    ("Dubai", 25.20, 55.27), ("Los Angeles", 34.05, -118.24), ("Mexico City", 19.43, -99.13),
    ("São Paulo", -23.55, -46.63), ("Madrid", 40.42, -3.70),
]


def _uv_adapters() -> list:
    return [SourceAdapter(url=OPENUV, parse=make_openuv_parser(city, lat, lon),
                          params={"lat": lat, "lng": lon},
                          headers={"x-access-token": "{OPENUV_KEY}"},
                          requires_env=("OPENUV_KEY",))
            for city, lat, lon in _UV_CITIES]


def _eonet(category: str) -> SourceAdapter:
    return SourceAdapter(
        url=EONET, parse=parse_eonet,
        params={"category": category, "status": "open", "limit": 200},
    )


# ── the registry ─────────────────────────────────────────────────────────────

REGISTRY: list[LayerDef] = [
    # ── News ─────────────────────────────────────────────────────────────────
    LayerDef("news", "World news", "news", "#8a6fbf", True,
             [SourceAdapter(url=NOOZRA, parse=parse_noozra,
                            params={"category": "world", "limit": 100})],
             cache_ttl=1800),  # Noozra: 100 req/day/IP → cache 30 min
    # ── Natural & seismic ────────────────────────────────────────────────────
    LayerDef("earthquakes", "Earthquakes", "natural", "#e2a455", True,
             [SourceAdapter(url=USGS_QUAKE, parse=parse_usgs)]),
    LayerDef("wildfires", "Wildfires", "natural", "#d9773a", True,
             [_eonet("wildfires")]),
    LayerDef("wildfire_hotspots", "Wildfire hotspots (FIRMS)", "natural", "#e2705a", False,
             [SourceAdapter(url=FIRMS, parse=parse_firms, response_type="text",
                            requires_env=("NASA_FIRMS_MAP_KEY",))]),
    LayerDef("severe_storms", "Severe storms", "natural", "#7fa8d0", True,
             [_eonet("severeStorms")]),
    LayerDef("volcanoes", "Volcanoes", "natural", "#c85a48", False,
             [_eonet("volcanoes")]),
    LayerDef("disaster_alerts", "Disaster alerts (GDACS)", "natural", "#d0563e", True,
             [SourceAdapter(url=GDACS, parse=parse_gdacs)]),
    # ── Climate & air ────────────────────────────────────────────────────────
    LayerDef("floods", "Floods", "climate", "#5a9bc8", True,
             [_eonet("floods")]),
    LayerDef("drought", "Drought & temp extremes", "climate", "#c9a24a", False,
             [_eonet("drought"), _eonet("temperatureExtremes")]),
    LayerDef("sea_lake_ice", "Sea & lake ice", "climate", "#6fb7cb", False,
             [_eonet("seaLakeIce")]),
    LayerDef("air_quality", "Air quality (WAQI)", "climate", "#8bbf6f", False,
             [SourceAdapter(url=WAQI, parse=parse_waqi,
                            params={"token": "{WAQI_TOKEN}", "latlng": "-70,-180,70,180"},
                            requires_env=("WAQI_TOKEN",))]),
    LayerDef("radar", "Precipitation radar", "climate", "#5aa0c8", False,
             [], kind="raster"),  # rendered as a MapLibre raster overlay, see routers/worldmap.py /radar
    LayerDef("uv_index", "UV index (cities)", "climate", "#e0a52e", False,
             _uv_adapters(), cache_ttl=21600),  # 6h — OpenUV free quota ~50/day
    # ── Conflict ─────────────────────────────────────────────────────────────
    LayerDef("gdelt_conflict", "Conflict events (GDELT)", "conflict", "#d64545", True,
             [SourceAdapter(url=GDELT_LASTUPDATE, parse=parse_gdelt, fetch=fetch_gdelt_rows)],
             cache_ttl=900),  # keyless, precise geo, updates every 15 min
    LayerDef("conflict", "Conflict events (ACLED)", "conflict", "#e2705a", True,
             [SourceAdapter(url=ACLED, parse=parse_acled,
                            params={"key": "{ACLED_KEY}", "email": "{ACLED_EMAIL}",
                                    "limit": 500, "format": "json"},
                            requires_env=("ACLED_KEY", "ACLED_EMAIL"))]),
    # ── Transport ────────────────────────────────────────────────────────────
    LayerDef("aircraft", "Aircraft (live)", "transport", "#b7c0c4", False,
             [SourceAdapter(url=OPENSKY, parse=parse_opensky)]),
    LayerDef("iss", "Space station (ISS)", "transport", "#8b9bc4", False,
             [SourceAdapter(url=ISS, parse=parse_iss)]),
    LayerDef("launches", "Rocket launches", "transport", "#c06c84", False,
             [SourceAdapter(url=LAUNCHES, parse=parse_launches, params={"limit": 30})],
             cache_ttl=900),  # Launch Library rate-limits anon users (~15/hr)
]

REGISTRY_BY_KEY: dict[str, LayerDef] = {layer.key: layer for layer in REGISTRY}

GROUPS = ("news", "conflict", "natural", "climate", "transport")
