# World Map — Atlas-native map surface fed by self-hosted worldmonitor

**Date:** 2026-07-24
**Status:** Approved for implementation

## Summary

A new Atlas-native page `/world-map` renders geolocated world events on a flat
MapLibre map. Data comes from a **self-hosted [worldmonitor](https://github.com/koala73/worldmonitor)**
instance via a new proxy in `chatty-web-server` that fans out to worldmonitor's
`/api/*/v1/list-*` endpoints and normalizes their ~40 differently-shaped
responses into one common `MapFeature` type.

This is deliberately *not* a port of worldmonitor's vanilla-TS codebase. Atlas
is React 19 + Vite + Tailwind with a FastAPI backend; we build a native React
map and treat worldmonitor purely as a data service.

## Architecture

```
React <WorldMap page>              FastAPI (chatty-web-server, :8016)        Self-hosted
  MapLibre + deck.gl overlay  ──►  /api/chatty/worldmonitor/features     ──►  worldmonitor
  layer-toggle panel               • fan-out to selected layer adapters        /api/*/v1/list-*
  feature popup / detail           • normalize → MapFeature[]                  (API key, server-side)
  auto + manual refresh            • per-layer error isolation
                                   • TTL cache (~60s, rate-limit friendly)
                                   • MOCK mode when no base URL configured
```

Two deliberate bets:

1. **Backend proxy, not direct browser calls.** Keeps the API key server-side,
   eliminates CORS, and is the single place ~40 response shapes get normalized.
2. **Mock mode from day one.** When `WORLDMONITOR_BASE_URL` is unset the proxy
   serves bundled fixture features, so the whole map is buildable/testable
   before worldmonitor is stood up, and it gives the backend tests a target.

## Phasing

- **Phase 0 (prerequisite, documented, non-blocking):** deploy self-hosted
  worldmonitor; obtain a reachable base URL + API key; set
  `WORLDMONITOR_BASE_URL` / `WORLDMONITOR_API_KEY` in Atlas's env. Until then
  the proxy runs in mock mode.
- **Phase 1 (this spec):** backend proxy + normalization + mock mode; frontend
  map page + layer panel + nav entry; a config-driven **layer registry** so
  adding the other ~30 domains later is a data change, not a rewrite. Ships the
  four groups: conflict/military, natural/seismic, climate/air, aviation/maritime.

## Data model

The whole design hinges on collapsing worldmonitor's many response shapes into
one feature type:

```ts
interface MapFeature {
  id: string;
  layer: string;          // registry key, e.g. "seismic"
  lat: number;
  lon: number;
  title: string;          // headline for the popup
  severity?: number;      // normalized 0..1 → drives marker color/size
  ts?: string;            // ISO timestamp
  summary?: string;
  meta?: Record<string, unknown>;   // layer-specific extras (magnitude, callsign…)
  sources?: { title: string; url: string }[];
}
```

Severity is normalized to a single 0..1 scale across every layer (magnitude,
delay minutes, AQI, affected population all map onto it) so the map is
color-consistent.

## Layer registry

A single source of truth, shared conceptually by both sides. Backend registry
entries also declare how to fetch + normalize:

```py
LayerDef(
  key="seismic",
  label="Earthquakes",
  group="natural",           # conflict | natural | climate | transport
  color="#e2a455",           # Atlas token-aligned hex
  default_on=True,
  adapters=[EndpointAdapter(path=..., params=..., map_fn=raw→list[MapFeature])],
)
```

Adding a domain later = append a registry entry. No new routes, no new
components.

### Phase-1 layers (10 across 4 groups)

| group     | key               | worldmonitor endpoint (Phase-0 confirm)        | notes |
|-----------|-------------------|------------------------------------------------|-------|
| conflict  | `conflict`        | `/api/conflict/v1/list-events`                 | tolerant field extraction |
| conflict  | `military`        | `/api/military/v1/list-events`                 | tolerant field extraction |
| natural   | `seismic`         | `/api/seismology/v1/list-earthquakes`          | severity ← magnitude |
| natural   | `wildfire`        | `/api/thermal/v1/list-fires`                   | severity ← FRP/brightness |
| climate   | `climate_anomaly` | `/api/climate/v1/list-climate-anomalies`       | lat/lon **confirmed** |
| climate   | `climate_disaster`| `/api/climate/v1/list-climate-disasters`       | lat/lng **confirmed** |
| climate   | `air_quality`     | `/api/climate/v1/list-air-quality-data`        | lat/lng **confirmed**, severity ← AQI |
| transport | `aircraft`        | `/api/opensky` (bulk states)                   | lat/lon **confirmed** |
| transport | `airport_delays`  | `/api/aviation/v1/list-airport-delays`         | entity-based → IATA→lat/lon table |
| transport | `maritime`        | `/api/maritime/v1/list-vessels`                | tolerant field extraction |

Adapters use **tolerant extraction** (accept `lat`/`latitude`, `lon`/`lng`/`longitude`,
etc.) because only the climate + aviation shapes are confirmed from
worldmonitor's OpenAPI today; the rest are validated in Phase 0. Mock fixtures
cover every layer regardless.

`airport_delays` demonstrates **entity → coordinate resolution**: worldmonitor
returns `iata`/city, not lat/lon, so a bundled compact IATA→centroid table
resolves them (extensible; unknown codes are dropped, not guessed).

## Backend

New router `src/web/routers/worldmonitor.py`, prefix
`/api/chatty/worldmonitor`, guarded by `require_api_key` (matching every other
chatty router). Core logic lives in a small package `src/managers/worldmonitor/`
(registry, adapters, client, mock) for testability.

Endpoints:

- `GET /layers` → the registry (key, label, group, color, default_on) so the
  frontend panel is server-driven and never drifts.
- `GET /features?layers=seismic,conflict,…` →
  `{ features: MapFeature[], layers: { <key>: {status, count, error?} }, mock: bool, updated_at }`
- `GET /health` → `{ configured: bool, mode: "live"|"mock", base_url_set: bool }`

Config additions (`src/web/config.py`):

```py
WORLDMONITOR_BASE_URL = os.getenv("WORLDMONITOR_BASE_URL", "")
WORLDMONITOR_API_KEY  = os.getenv("WORLDMONITOR_API_KEY", "")
WORLDMONITOR_CACHE_TTL = int(os.getenv("WORLDMONITOR_CACHE_TTL_SECONDS", "60"))
```

Resilience:

- **Per-layer isolation** — adapters fetched concurrently (`asyncio.gather`);
  a failing/429/timeout adapter yields `status:"error"` for *that* layer only;
  the rest of the map still renders.
- **TTL cache** (~60s, per layer) — serves last-good on upstream error and keeps
  us under worldmonitor's `X-RateLimit`.
- **Per-call timeouts** so one slow domain can't hang the whole response.

Outbound HTTP uses `httpx.AsyncClient` (repo convention), sending the API key as
`X-WorldMonitor-Key`.

## Frontend

New deps: `maplibre-gl`, `@deck.gl/core`, `@deck.gl/layers`, `@deck.gl/mapbox`.
deck.gl's `MapboxOverlay` renders data layers over MapLibre with built-in
picking (needed once aircraft layers turn on; MapLibre-native circles would
strain there).

- **Page:** `src/pages/WorldMap.tsx`, route `/world-map`.
- **Components:** `src/components/worldmap/` — `LayerPanel`, `FeatureDetail`,
  `Legend`.
- **API:** fetchers in `chattyApi.ts` (`fetchWorldMapLayers`,
  `fetchWorldMapFeatures`) + shared TS types (`MapFeature`, `WorldLayerDef`,
  `WorldMapFeaturesResponse`).
- **Basemap:** CARTO dark-matter (dark theme) / positron (light theme) GL styles
  — free, no key, attribution shown. Chosen by Atlas's current theme.
- **Layout:** full-bleed; `PageHeader` ("World Map", `live ●` PulseDot + Refresh);
  left collapsible layer panel (groups → per-layer checkboxes seeded from
  registry `default_on`, each with a count and a ⚠ badge if that layer failed);
  map fills the rest; click a point → `FeatureDetail` (right strip on wide
  screens, popup on narrow) with title, severity chip, timestamp, summary,
  source links; severity legend + group swatches.
- **Behaviors:** auto-poll (default 60s, pausable) + manual Refresh +
  "last updated"; viewport (center/zoom) persisted in the URL for
  shareable/reload-safe views; "Showing sample data — worldmonitor not
  connected" banner whenever the backend reports `mock: true`.
- **Nav:** add "World Map" to `nav-config.tsx` (Assistant group), next to
  Global Watch.

Marker encoding: color by layer (registry color), radius/opacity by normalized
severity — keeps groups visually distinct while severity reads at a glance.

## Testing

Backend (pytest, `conftest.py` present) — the high-value tests, buildable now:

- Adapter normalization for confirmed shapes (climate anomaly, air quality,
  opensky) → correct `MapFeature` lat/lon/severity.
- IATA → lat/lon resolution for `airport_delays` (known code resolves, unknown
  dropped).
- Severity normalization stays within `[0,1]`.
- Registry integrity: unique keys, valid group, every layer has ≥1 adapter.
- Mock mode returns features for all layers.
- Per-layer error isolation: one adapter raising ⇒ its layer `status:"error"`,
  others `ok`.
- Cache: second call within TTL does not refetch upstream (injected fetch
  counter).

Frontend — light: a severity-scale / registry unit test if a runner is present;
otherwise manual verification in the running app (rebuild `dist/` +
`pm2 restart order-explorer-frontend`, per CLAUDE.md).

## Out of scope for Phase 1

The 3D globe; the remaining ~30 worldmonitor domains beyond the four groups;
worldmonitor's finance / news-brief / MCP features; writing back to
worldmonitor. All reachable later via new registry entries.
