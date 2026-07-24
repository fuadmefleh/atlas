import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import * as maplibregl from 'maplibre-gl';
import { MapboxOverlay } from '@deck.gl/mapbox';
import { ScatterplotLayer } from '@deck.gl/layers';
import 'maplibre-gl/dist/maplibre-gl.css';

// maplibre-gl v6 fetches its worker (and the worker's ./maplibre-gl-shared.mjs
// sibling) at runtime. vite.config's maplibreWorkerAssets plugin emits both,
// unhashed and co-located, under /maplibre/ — point maplibre at the worker
// there so the worker's relative shared-import resolves correctly.
maplibregl.setWorkerUrl('/maplibre/maplibre-gl-worker.mjs');
import {
  fetchWorldMapLayers,
  fetchWorldMapFeatures,
  fetchRadar,
  type WorldLayerDef,
  type WorldMapFeature,
  type WorldLayerStatus,
} from '../chattyApi';
import PageHeader from '../components/ui/PageHeader';
import PulseDot from '../components/ui/PulseDot';
import Spinner from '../components/ui/Spinner';
import LayerPanel from '../components/worldmap/LayerPanel';
import FeatureDetail from '../components/worldmap/FeatureDetail';
import Legend from '../components/worldmap/Legend';
import { hexToRgb } from '../components/worldmap/worldmap-shared';

const REFRESH_MS = 60_000;
const DARK_STYLE = 'https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json';
const LIGHT_STYLE = 'https://basemaps.cartocdn.com/gl/positron-gl-style/style.json';

const isDark = () => document.documentElement.classList.contains('dark');
const styleUrl = () => (isDark() ? DARK_STYLE : LIGHT_STYLE);

/** Read initial map view from the URL (?c=lat,lon&z=zoom) so views are shareable. */
const initialView = () => {
  const p = new URLSearchParams(window.location.search);
  const c = p.get('c')?.split(',').map(Number);
  const z = Number(p.get('z'));
  if (c && c.length === 2 && Number.isFinite(c[0]) && Number.isFinite(c[1])) {
    return { center: [c[1], c[0]] as [number, number], zoom: Number.isFinite(z) ? z : 1.6 };
  }
  return { center: [10, 25] as [number, number], zoom: 1.4 };
};

/** Great-circle distance in km between two [lat, lon] points. */
const distanceKm = (a: [number, number], b: [number, number]): number => {
  const R = 6371, toR = (d: number) => (d * Math.PI) / 180;
  const dLat = toR(b[0] - a[0]), dLon = toR(b[1] - a[1]);
  const s = Math.sin(dLat / 2) ** 2 +
    Math.cos(toR(a[0])) * Math.cos(toR(b[0])) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(s));
};

const NEARBY_KM = 800;

const WorldMap: React.FC = () => {
  const mapContainer = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<maplibregl.Map | null>(null);
  const overlayRef = useRef<MapboxOverlay | null>(null);
  const userMarkerRef = useRef<maplibregl.Marker | null>(null);

  const [layers, setLayers] = useState<WorldLayerDef[]>([]);
  const [activeKeys, setActiveKeys] = useState<Set<string>>(new Set());
  const [features, setFeatures] = useState<WorldMapFeature[]>([]);
  const [statuses, setStatuses] = useState<Record<string, WorldLayerStatus>>({});
  const [mock, setMock] = useState(false);
  const [selected, setSelected] = useState<WorldMapFeature | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [paused, setPaused] = useState(false);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);
  const [userLoc, setUserLoc] = useState<{ lat: number; lon: number } | null>(null);
  const [locating, setLocating] = useState(false);

  const colorByLayer = useMemo(() => {
    const m: Record<string, [number, number, number]> = {};
    layers.forEach((l) => { m[l.key] = hexToRgb(l.color); });
    return m;
  }, [layers]);

  const layerByKey = useMemo(() => {
    const m: Record<string, WorldLayerDef> = {};
    layers.forEach((l) => { m[l.key] = l; });
    return m;
  }, [layers]);

  // ── Load the registry once, seed active layers from default_on ──────────────
  useEffect(() => {
    fetchWorldMapLayers()
      .then((defs) => {
        setLayers(defs);
        setActiveKeys(new Set(defs.filter((d) => d.default_on).map((d) => d.key)));
      })
      .catch(() => setError('Failed to load layer registry'));
  }, []);

  // ── Data loading (kept in a ref so the refresh interval stays stable) ───────
  const load = useCallback(async (keys: Set<string>) => {
    if (keys.size === 0) {
      setFeatures([]);
      setStatuses({});
      setLoading(false);
      return;
    }
    try {
      const res = await fetchWorldMapFeatures([...keys]);
      setFeatures(res.features);
      setStatuses(res.layers);
      setMock(res.mock);
      setLastUpdated(new Date());
      setError('');
    } catch {
      setError('Failed to load features');
    } finally {
      setLoading(false);
    }
  }, []);

  const loadRef = useRef(load);
  loadRef.current = load;
  const activeRef = useRef(activeKeys);
  activeRef.current = activeKeys;

  // Refetch whenever the active layer set changes.
  useEffect(() => {
    if (layers.length === 0) return;
    load(activeKeys);
  }, [activeKeys, layers.length, load]);

  // Auto-refresh.
  useEffect(() => {
    if (paused) return;
    const id = setInterval(() => loadRef.current(activeRef.current), REFRESH_MS);
    return () => clearInterval(id);
  }, [paused]);

  // ── Map init (once) ─────────────────────────────────────────────────────────
  useEffect(() => {
    if (!mapContainer.current || mapRef.current) return;
    const view = initialView();
    const map = new maplibregl.Map({
      container: mapContainer.current,
      style: styleUrl(),
      center: view.center,
      zoom: view.zoom,
      attributionControl: { compact: true },
    });
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'bottom-right');

    const overlay = new MapboxOverlay({ interleaved: false, layers: [] });
    map.addControl(overlay as unknown as maplibregl.IControl);

    mapRef.current = map;
    overlayRef.current = overlay;

    // The flex layout often resolves the container's real height *after*
    // MapLibre initializes, leaving it stuck at its 300px fallback canvas.
    // A ResizeObserver keeps the map filling whatever size the container
    // settles to (it also fires once on observe, fixing the initial size).
    const resizeObserver = new ResizeObserver(() => map.resize());
    resizeObserver.observe(mapContainer.current);

    // Persist viewport to the URL (shareable / reload-safe).
    const persist = () => {
      const c = map.getCenter();
      const params = new URLSearchParams(window.location.search);
      params.set('c', `${c.lat.toFixed(3)},${c.lng.toFixed(3)}`);
      params.set('z', map.getZoom().toFixed(2));
      window.history.replaceState(null, '', `${window.location.pathname}?${params}`);
    };
    map.on('moveend', persist);

    // Follow the app's light/dark toggle.
    const observer = new MutationObserver(() => {
      const next = styleUrl();
      if (map.getStyle()?.sprite && !next.includes(isDark() ? 'dark' : 'positron')) return;
      map.setStyle(next);
    });
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });

    return () => {
      resizeObserver.disconnect();
      observer.disconnect();
      userMarkerRef.current?.remove();
      userMarkerRef.current = null;
      map.remove();
      mapRef.current = null;
      overlayRef.current = null;
    };
  }, []);

  // ── Push features into the deck.gl overlay ──────────────────────────────────
  useEffect(() => {
    if (!overlayRef.current) return;
    const shown = features.filter((f) => activeKeys.has(f.layer));
    const scatter = new ScatterplotLayer<WorldMapFeature>({
      id: 'wm-features',
      data: shown,
      getPosition: (f) => [f.lon, f.lat],
      getFillColor: (f) => {
        const [r, g, b] = colorByLayer[f.layer] ?? [120, 120, 120];
        const a = Math.round(140 + (f.severity ?? 0.3) * 115);
        return [r, g, b, a];
      },
      stroked: true,
      getLineColor: [255, 255, 255, 90],
      lineWidthMinPixels: 0.5,
      radiusUnits: 'pixels',
      getRadius: (f) => 4 + (f.severity ?? 0.3) * 9,
      radiusMinPixels: 3,
      radiusMaxPixels: 18,
      pickable: true,
      onClick: (info) => {
        if (info.object) setSelected(info.object as WorldMapFeature);
        return true;
      },
      updateTriggers: { getFillColor: layers.length },
    });
    overlayRef.current.setProps({ layers: [scatter] });
  }, [features, activeKeys, colorByLayer, layers.length]);

  // ── Precipitation radar (kind:'raster' layer → MapLibre raster overlay) ─────
  // Raster layers aren't deck.gl points; a raster source/layer is added directly
  // to the map, fed by the /radar tile-URL, and refreshed as frames advance.
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    const wantRadar = layers.some((l) => l.kind === 'raster' && activeKeys.has(l.key));
    let cancelled = false;
    let refreshId: number | undefined;

    const applyTiles = (tileUrl: string) => {
      const m = mapRef.current;
      if (!m) return;
      const src = m.getSource('wm-radar') as maplibregl.RasterTileSource | undefined;
      if (src) {
        src.setTiles([tileUrl]);
      } else {
        m.addSource('wm-radar', { type: 'raster', tiles: [tileUrl], tileSize: 256 });
        m.addLayer({ id: 'wm-radar', type: 'raster', source: 'wm-radar', paint: { 'raster-opacity': 0.6 } });
      }
    };

    const ensure = async () => {
      const info = await fetchRadar().catch(() => null);
      if (cancelled || !info?.tile_url) return;
      const run = () => applyTiles(info.tile_url!);
      if (map.isStyleLoaded()) run(); else map.once('load', run);
    };

    const removeRadar = () => {
      const m = mapRef.current;
      if (!m) return;
      if (m.getLayer('wm-radar')) m.removeLayer('wm-radar');
      if (m.getSource('wm-radar')) m.removeSource('wm-radar');
    };

    if (wantRadar) {
      ensure();
      refreshId = window.setInterval(ensure, 5 * 60 * 1000);
      map.on('styledata', ensure); // a theme-driven setStyle drops custom layers — re-add
    } else {
      removeRadar();
    }

    return () => {
      cancelled = true;
      if (refreshId) window.clearInterval(refreshId);
      map.off('styledata', ensure);
    };
  }, [activeKeys, layers]);

  const toggle = useCallback((key: string) => {
    setActiveKeys((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }, []);

  // ── "Near me": geolocate, fly there, ensure news is on ──────────────────────
  const handleLocate = useCallback(() => {
    if (!navigator.geolocation) { setError('Geolocation is not available in this browser.'); return; }
    setLocating(true);
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setLocating(false);
        const { latitude, longitude } = pos.coords;
        setUserLoc({ lat: latitude, lon: longitude });
        setActiveKeys((prev) => new Set(prev).add('news')); // make sure local news is visible
        mapRef.current?.flyTo({ center: [longitude, latitude], zoom: 5, duration: 1500 });
      },
      () => { setLocating(false); setError('Could not get your location (permission denied?).'); },
      { enableHighAccuracy: false, timeout: 10000, maximumAge: 300000 },
    );
  }, []);

  // Place/update a "you are here" marker with a count of nearby headlines.
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !userLoc) return;
    const nearby = features.filter(
      (f) => f.layer === 'news' && distanceKm([userLoc.lat, userLoc.lon], [f.lat, f.lon]) <= NEARBY_KM,
    ).length;

    if (!userMarkerRef.current) {
      const el = document.createElement('div');
      el.style.cssText =
        'width:16px;height:16px;border-radius:50%;background:var(--signal);' +
        'border:3px solid #fff;box-shadow:0 0 0 2px color-mix(in srgb, var(--signal) 45%, transparent);cursor:pointer';
      userMarkerRef.current = new maplibregl.Marker({ element: el })
        .setLngLat([userLoc.lon, userLoc.lat])
        .setPopup(new maplibregl.Popup({ offset: 16, closeButton: false }))
        .addTo(map);
    } else {
      userMarkerRef.current.setLngLat([userLoc.lon, userLoc.lat]);
    }
    userMarkerRef.current.getPopup()?.setHTML(
      `<div style="font:600 12px var(--font-body,sans-serif);color:#12181b">You are here` +
      `<div style="font-weight:400;color:#4a5459">${nearby} headline${nearby === 1 ? '' : 's'} within ${NEARBY_KM} km</div></div>`,
    );
    if (!userMarkerRef.current.getPopup()?.isOpen()) userMarkerRef.current.togglePopup();
  }, [userLoc, features]);

  const shownCount = features.filter((f) => activeKeys.has(f.layer)).length;

  return (
    <div className="flex h-[calc(100vh-4rem)] flex-col px-4 pt-4 md:px-6">
      <PageHeader
        eyebrow="Assistant / World Map"
        eyebrowColor="var(--signal)"
        title="World Map"
        actions={
          <div className="flex items-center gap-2.5">
            {lastUpdated && (
              <span className="font-mono text-[11px] text-muted">
                {shownCount} feats · {lastUpdated.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })}
              </span>
            )}
            <button
              onClick={handleLocate}
              disabled={locating}
              className="rounded-md border border-line bg-transparent px-3 py-1.5 text-xs font-semibold text-signal hover:bg-signal-dim disabled:opacity-50"
              title="Center on your location and show nearby news"
            >
              {locating ? 'Locating…' : '📍 Near me'}
            </button>
            <button
              onClick={() => setPaused((p) => !p)}
              className="rounded-md border border-line bg-transparent px-2.5 py-1.5"
              title={paused ? 'Resume auto-refresh' : 'Pause auto-refresh'}
            >
              {paused ? (
                <span className="text-xs font-semibold text-muted">Paused</span>
              ) : (
                <PulseDot tone="signal" label="Live" />
              )}
            </button>
            <button
              onClick={() => load(activeKeys)}
              className="rounded-md border border-line bg-transparent px-3 py-1.5 text-xs font-semibold text-muted hover:text-ink"
            >
              Refresh
            </button>
          </div>
        }
      />

      {mock && (
        <div className="mb-2 rounded-md border border-alert-amber/40 bg-alert-amber/10 px-3 py-1.5 text-[12.5px] text-alert-amber">
          Showing sample data (<code className="font-mono">WORLDMAP_MOCK</code> is set). Live sources: USGS, NASA EONET, OpenSky.
        </div>
      )}
      {error && <p className="mb-2 text-sm text-alert-red">{error}</p>}

      <div className="relative flex min-h-0 flex-1 gap-4 pb-4">
        {/* Layer panel */}
        <div className="hidden w-56 shrink-0 overflow-y-auto rounded-xl border border-line bg-surface p-3 md:block">
          {layers.length === 0 ? (
            <Spinner label="Loading layers…" />
          ) : (
            <>
              <LayerPanel layers={layers} activeKeys={activeKeys} statuses={statuses} onToggle={toggle} />
              <div className="mt-3"><Legend /></div>
            </>
          )}
        </div>

        {/* Map */}
        <div className="relative min-w-0 flex-1 overflow-hidden rounded-xl border border-line">
          {/* h-full w-full (not absolute inset-0): maplibre-gl's own
              .maplibregl-map class forces position:relative, which would cancel
              an `absolute inset-0` and collapse the container to 0 height. */}
          <div ref={mapContainer} className="h-full w-full" />
          {loading && (
            <div className="pointer-events-none absolute left-3 top-3 rounded-md bg-surface/90 px-2.5 py-1 text-[11px] text-muted">
              Loading…
            </div>
          )}
          {selected && (
            <div className="absolute right-3 top-3 w-72 max-w-[calc(100%-1.5rem)] overflow-hidden rounded-xl border border-line bg-surface shadow-lg">
              <FeatureDetail
                feature={selected}
                layer={layerByKey[selected.layer]}
                onClose={() => setSelected(null)}
              />
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

export default WorldMap;
