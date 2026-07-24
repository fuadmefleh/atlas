# World Map — Atlas-native map surface fed by public data streams

**Date:** 2026-07-24
**Status:** Implemented

## Summary

A native Atlas page `/world-map` renders geolocated world events on a flat
MapLibre map (deck.gl overlay), styled to Atlas's design system. Data comes
**directly from public data APIs** — no external platform to host. A backend
module in `chatty-web-server` fetches each source, normalizes its response into
one common `MapFeature` type, and serves it to the map.

> **History:** v1 (commit `ad19cbb`) proxied a *self-hosted worldmonitor*.
> That proved too heavy to run, so the data layer was re-pointed at public APIs
> directly. The map/registry/`MapFeature`/frontend were unchanged by the pivot —
> only the adapters and the module name (`worldmonitor` → `worldmap`) changed.

## Architecture

```
React <WorldMap page>            FastAPI (chatty-web-server, :8016)      Public APIs
  MapLibre + deck.gl overlay  ─► /api/chatty/worldmap/features       ─►  USGS, NASA EONET,
  layer-toggle panel             • per-layer SourceAdapter (abs URL)      NASA FIRMS, OpenSky,
  feature popup / detail         • parse → MapFeature[]                   WAQI, ACLED
  auto + manual refresh          • per-layer error isolation
                                 • key-gated layers → "disabled"
                                 • TTL cache (~60s), FRP/point caps
```

Each layer is one or more `SourceAdapter`s: an **absolute URL**, a **parser**,
optional `params`/`headers`, a `response_type` (`json`/`text`, since FIRMS is
CSV), and `requires_env` (the API-key env vars it needs). `{ENV_VAR}`
placeholders in the URL/params are filled from the environment at request time,
so adding a key and restarting is all it takes to light a layer up.

## Data model

```ts
interface MapFeature {
  id; layer; lat; lon; title;
  severity?;   // normalized 0..1 across all layers → marker color/size
  ts?; summary?; meta?; sources?;
}
```

## Layers (11 across 4 groups)

| Layer | Source | Group | Key | Default |
|---|---|---|---|---|
| Earthquakes | USGS `2.5_day.geojson` | natural | — | ✓ |
| Wildfires | NASA EONET (wildfires) | natural | — | ✓ |
| Wildfire hotspots | NASA FIRMS area CSV | natural | 🔑 `NASA_FIRMS_MAP_KEY` | — |
| Severe storms | NASA EONET (severeStorms) | natural | — | ✓ |
| Volcanoes | NASA EONET (volcanoes) | natural | — | — |
| Floods | NASA EONET (floods) | climate | — | ✓ |
| Drought & temp extremes | NASA EONET (drought + temperatureExtremes) | climate | — | — |
| Sea & lake ice | NASA EONET (seaLakeIce) | climate | — | — |
| Air quality | WAQI `map/bounds` | climate | 🔑 `WAQI_TOKEN` | — |
| Conflict events | ACLED `acled/read` | conflict | 🔑 `ACLED_KEY` + `ACLED_EMAIL` | ✓ |
| Aircraft (live) | OpenSky `states/all` | transport | — | — |

**Keyless layers are live by default** (verified: USGS/EONET/OpenSky all reachable
from this box). GDELT was evaluated for conflict but its geo endpoint is dead and
its other APIs are throttled to 1 req/5s — dropped in favor of ACLED (key). GDACS
(keyless, alert-scored multi-hazard) is a noted future add.

## Resilience & limits

- **Per-layer isolation** — layers fetched concurrently; one failing/slow source
  yields `error` for that layer only; the rest still render.
- **Key-gating** — a layer whose sources all need an unset env var returns
  `disabled` (not error), with a `note` naming the missing var. The panel shows
  🔑; the layer lights up on the next restart once the key is set.
- **TTL cache** (~60s) — polite to upstreams, serves last-good on error, covers
  OpenSky's anonymous rate limit.
- **Point caps** — OpenSky capped to 1500 aircraft, FIRMS to the top 2000 by fire
  radiative power; both `log()` what was dropped (no silent truncation).
- **EONET geometry** — points pass through; polygons collapse to a centroid.

## Backend layout

- `src/managers/worldmap/` — `model.py` (MapFeature + helpers), `registry.py`
  (SourceAdapter, LayerDef, parsers, REGISTRY), `client.py` (fetch/cache/isolation/
  key-gating), `mock.py` (deterministic fixtures for `WORLDMAP_MOCK`/tests).
- `src/web/routers/worldmap.py` — `/api/chatty/worldmap/{layers,features,health}`,
  guarded by `require_api_key`.
- Config: `WORLDMAP_CACHE_TTL_SECONDS`, `WORLDMAP_MOCK`, and the source keys
  (`NASA_FIRMS_MAP_KEY`, `WAQI_TOKEN`, `ACLED_KEY`, `ACLED_EMAIL`) read from the
  environment.

## Frontend

Unchanged from v1 except: API path `worldmonitor`→`worldmap`, a `disabled`
layer status rendered as 🔑 (tooltip = which env var to set), and updated banner
copy. Still lazy-loaded so maplibre+deck.gl stay off the shared bundle.

## Testing

`tests/test_worldmap.py` (pytest): per-source parsers (USGS/EONET/OpenSky/FIRMS/
WAQI/ACLED), polygon centroid, env substitution, registry integrity, mock mode,
per-layer isolation, key-gated disabled (+ enabled with key), TTL cache, routes.

## Out of scope

3D globe; GDACS/ReliefWeb and other sources (easy registry adds); writing back
anywhere. All reachable later via new `LayerDef`s.
