import { useState } from 'react';
import type { WorldLayerDef, WorldLayerStatus } from '../../chattyApi';
import { GROUP_LABELS, GROUP_ORDER } from './worldmap-shared';

interface LayerPanelProps {
  layers: WorldLayerDef[];
  activeKeys: Set<string>;
  statuses: Record<string, WorldLayerStatus>;
  onToggle: (key: string) => void;
}

const LayerPanel: React.FC<LayerPanelProps> = ({ layers, activeKeys, statuses, onToggle }) => {
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});

  return (
    <div className="flex flex-col gap-3">
      {GROUP_ORDER.map((group) => {
        const groupLayers = layers.filter((l) => l.group === group);
        if (groupLayers.length === 0) return null;
        const isCollapsed = collapsed[group];
        return (
          <div key={group}>
            <button
              onClick={() => setCollapsed((c) => ({ ...c, [group]: !c[group] }))}
              className="mb-1.5 flex w-full items-center gap-1.5 border-0 bg-transparent p-0 text-left font-mono text-[11px] uppercase tracking-wider text-muted hover:text-ink"
            >
              <span className={`transition-transform ${isCollapsed ? '' : 'rotate-90'}`}>▸</span>
              {GROUP_LABELS[group]}
            </button>
            {!isCollapsed && (
              <div className="flex flex-col gap-0.5 pl-1">
                {groupLayers.map((layer) => {
                  const active = activeKeys.has(layer.key);
                  const status = statuses[layer.key];
                  return (
                    <label
                      key={layer.key}
                      className="flex cursor-pointer items-center gap-2 rounded px-1.5 py-1 text-[13px] hover:bg-surface-dim"
                    >
                      <input
                        type="checkbox"
                        checked={active}
                        onChange={() => onToggle(layer.key)}
                        className="h-3.5 w-3.5 accent-signal"
                      />
                      <span
                        className="h-2.5 w-2.5 shrink-0 rounded-full"
                        style={{ backgroundColor: layer.color }}
                      />
                      <span className={active ? 'text-ink' : 'text-muted'}>{layer.label}</span>
                      {status?.status === 'disabled' ? (
                        <span className="ml-auto text-[11px]" title={status.note || 'API key not configured'}>🔑</span>
                      ) : status?.status === 'error' ? (
                        <span className="ml-auto text-[11px] text-alert-red" title={status.error}>⚠</span>
                      ) : (
                        active && status && (
                          <span className="ml-auto font-mono text-[10.5px] text-muted">{status.count}</span>
                        )
                      )}
                    </label>
                  );
                })}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
};

export default LayerPanel;
