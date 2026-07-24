import type { WorldLayerGroup } from '../../chattyApi';

export const GROUP_ORDER: WorldLayerGroup[] = ['news', 'conflict', 'natural', 'climate', 'transport'];

export const GROUP_LABELS: Record<WorldLayerGroup, string> = {
  news: 'News',
  conflict: 'Conflict & military',
  natural: 'Natural & seismic',
  climate: 'Climate & air',
  transport: 'Aviation & maritime',
};

/** "#rrggbb" → [r, g, b] for deck.gl getFillColor. */
export function hexToRgb(hex: string): [number, number, number] {
  const h = hex.replace('#', '');
  return [
    parseInt(h.slice(0, 2), 16),
    parseInt(h.slice(2, 4), 16),
    parseInt(h.slice(4, 6), 16),
  ];
}
