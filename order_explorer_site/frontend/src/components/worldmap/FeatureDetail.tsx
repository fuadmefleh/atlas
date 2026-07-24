import type { WorldLayerDef, WorldMapFeature } from '../../chattyApi';

interface FeatureDetailProps {
  feature: WorldMapFeature;
  layer?: WorldLayerDef;
  onClose: () => void;
}

const severityLabel = (s?: number | null): string => {
  if (s == null) return '—';
  if (s >= 0.75) return 'Major';
  if (s >= 0.5) return 'Significant';
  if (s >= 0.25) return 'Notable';
  return 'Minor';
};

const FeatureDetail: React.FC<FeatureDetailProps> = ({ feature, layer, onClose }) => {
  const metaEntries = Object.entries(feature.meta ?? {}).filter(
    ([, v]) => v !== null && v !== undefined && v !== '',
  );

  return (
    <div className="flex flex-col gap-3 p-4">
      <div className="flex items-start justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="h-2.5 w-2.5 shrink-0 rounded-full" style={{ backgroundColor: layer?.color }} />
          <span className="font-mono text-[11px] uppercase tracking-wider text-signal">
            {layer?.label ?? feature.layer}
          </span>
        </div>
        <button
          onClick={onClose}
          className="border-0 bg-transparent p-0 text-muted hover:text-ink"
          aria-label="Close"
        >
          ✕
        </button>
      </div>

      <h3 className="text-[15px] font-semibold leading-snug text-ink">{feature.title}</h3>

      <div className="flex flex-wrap items-center gap-2 text-[12px]">
        {feature.severity != null && (
          <span className="inline-flex items-center gap-1.5 rounded-full bg-surface-dim px-2 py-0.5">
            <span
              className="h-2 w-2 rounded-full"
              style={{ backgroundColor: layer?.color, opacity: 0.4 + feature.severity * 0.6 }}
            />
            {severityLabel(feature.severity)} · {(feature.severity * 100).toFixed(0)}%
          </span>
        )}
        {feature.ts && (
          <span className="font-mono text-[11px] text-muted">
            {new Date(feature.ts).toLocaleString(undefined, {
              month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
            })}
          </span>
        )}
      </div>

      {feature.summary && (
        <p className="text-[13px] leading-relaxed text-ink-dim">{feature.summary}</p>
      )}

      <p className="font-mono text-[11px] text-muted">
        {feature.lat.toFixed(3)}, {feature.lon.toFixed(3)}
      </p>

      {metaEntries.length > 0 && (
        <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-[12px]">
          {metaEntries.map(([k, v]) => (
            <div key={k} className="flex flex-col">
              <dt className="font-mono text-[10px] uppercase tracking-wider text-muted">{k}</dt>
              <dd className="text-ink-dim">{String(v)}</dd>
            </div>
          ))}
        </dl>
      )}

      {feature.sources && feature.sources.length > 0 && (
        <div className="flex flex-col gap-1 border-t border-line pt-2">
          {feature.sources.map((s) => (
            <a
              key={s.url}
              href={s.url}
              target="_blank"
              rel="noreferrer"
              className="text-[12px] text-alert-amber no-underline hover:underline"
            >
              {s.title}
            </a>
          ))}
        </div>
      )}
    </div>
  );
};

export default FeatureDetail;
