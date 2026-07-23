import React, { useEffect, useState, useCallback } from 'react';
import { fetchGlobalWatch, startScan } from '../chattyApi';
import type { GlobalWatchResponse, GlobalWatchTile, GlobalWatchCategory, ChattyWatchTopic } from '../chattyApi';
import PageHeader from '../components/ui/PageHeader';
import Card from '../components/ui/Card';
import Badge from '../components/ui/Badge';
import Spinner from '../components/ui/Spinner';
import EmptyState from '../components/ui/EmptyState';

const CATEGORY_META: Record<GlobalWatchCategory, { label: string; tone: 'danger' | 'gold' | 'teal'; icon: string; description: string }> = {
  geopolitical: {
    label: 'Geopolitical',
    tone: 'danger',
    icon: '🌐',
    description: 'Political, diplomatic, conflict, and policy updates',
  },
  infrastructure: {
    label: 'Infrastructure',
    tone: 'gold',
    icon: '🏗️',
    description: 'Outages, supply chain, energy, transport, and cyber events',
  },
  general: {
    label: 'General',
    tone: 'teal',
    icon: '📋',
    description: 'Market moves, product launches, and other noteworthy updates',
  },
};

const CATEGORY_ORDER: GlobalWatchCategory[] = ['geopolitical', 'infrastructure', 'general'];

const SIGNIFICANCE_DOTS: Record<number, string> = {
  2: 'minor',
  3: 'notable',
  4: 'significant',
  5: 'major',
};

const SignificanceDots: React.FC<{ value?: number }> = ({ value }) => {
  if (value == null) return null;
  return (
    <span className="flex items-center gap-0.5" title={`Significance ${value}/5 — ${SIGNIFICANCE_DOTS[value] ?? 'unrated'}`}>
      {[1, 2, 3, 4, 5].map((n) => (
        <span
          key={n}
          className={`h-1.5 w-1.5 rounded-full ${
            n <= value ? (value >= 4 ? 'bg-signal' : 'bg-muted') : 'bg-line'
          }`}
        />
      ))}
    </span>
  );
};

const Tile: React.FC<{ tile: GlobalWatchTile }> = ({ tile }) => {
  const [expanded, setExpanded] = useState(false);
  const headline = tile.headline || tile.topic;
  const body = tile.what_happened || tile.summary;
  const shouldExpandDefault = !tile.what_happened;

  useEffect(() => {
    setExpanded(shouldExpandDefault);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <Card padding="16px">
      <div className="mb-2 flex items-start justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="font-mono text-[11px] uppercase tracking-wider text-signal">
            {tile.topic}
          </span>
          <SignificanceDots value={tile.significance} />
        </div>
        <span className="font-mono text-[10.5px] text-muted">
          {new Date(tile.created_at).toLocaleDateString(undefined, {
            month: 'short',
            day: 'numeric',
            hour: '2-digit',
            minute: '2-digit',
          })}
        </span>
      </div>

      <button
        onClick={() => setExpanded(!expanded)}
        className="block w-full cursor-pointer border-0 bg-transparent p-0 text-left text-[14.5px] font-semibold leading-snug text-ink"
      >
        {headline}
        {!expanded && <span className="ml-1 text-[12px] font-normal text-muted">…</span>}
      </button>

      {expanded && (
        <>
          {body && (
            <p className="mt-2 text-[13.5px] leading-relaxed text-ink-dim">
              {body}
            </p>
          )}
          {tile.why_it_matters && (
            <p className="mt-2 text-[13px] leading-relaxed text-muted">
              <span className="font-semibold text-ink-dim">Why it matters:</span> {tile.why_it_matters}
            </p>
          )}
          {tile.sources.length > 0 && (
            <div className="mt-3 flex flex-col gap-1">
              {tile.sources.map((src) => (
                <a
                  key={src.url}
                  href={src.url}
                  target="_blank"
                  rel="noreferrer"
                  className="text-[12px] text-alert-amber no-underline hover:underline"
                >
                  {src.title}
                </a>
              ))}
            </div>
          )}
        </>
      )}
    </Card>
  );
};

const CategorySection: React.FC<{
  category: GlobalWatchCategory;
  tiles: GlobalWatchTile[];
}> = ({ category, tiles }) => {
  const meta = CATEGORY_META[category];
  return (
    <section className="mb-8">
      <div className="mb-3 flex items-center gap-3">
        <span className="text-xl" aria-hidden="true">{meta.icon}</span>
        <h2 className="font-display text-lg font-bold text-ink">{meta.label}</h2>
        <Badge tone={meta.tone}>{tiles.length}</Badge>
        <span className="text-[12px] text-muted">{meta.description}</span>
      </div>
      {tiles.length === 0 ? (
        <p className="pl-11 text-sm text-muted">No {category} updates to report.</p>
      ) : (
        <div className="grid grid-cols-1 gap-3 pl-11 md:grid-cols-2">
          {tiles.map((tile) => (
            <Tile key={tile.id} tile={tile} />
          ))}
        </div>
      )}
    </section>
  );
};

const TOPIC_TONES: Record<string, 'gold' | 'teal' | 'neutral'> = {
  news: 'teal',
  stock: 'gold',
  github: 'neutral',
};

const GlobalWatch: React.FC = () => {
  const [data, setData] = useState<GlobalWatchResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [refreshing, setRefreshing] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      setData(await fetchGlobalWatch());
    } catch {
      setError('Failed to load global watch feed');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const handleScanAll = async () => {
    setRefreshing(true);
    try {
      await startScan({ mode: 'all' });
    } catch {
      // Error is handled by the Insights page; we just refresh
    } finally {
      setRefreshing(false);
      load();
    }
  };

  const totalTiles = data
    ? CATEGORY_ORDER.reduce((sum, cat) => sum + (data.categories[cat]?.length ?? 0), 0)
    : 0;

  return (
    <div className="mx-auto max-w-[1100px] px-4 pb-12 pt-6 md:px-6">
      <PageHeader
        eyebrow="Assistant / Global Watch"
        eyebrowColor="var(--signal)"
        title="Global Watch"
        actions={
          <div className="flex items-center gap-2.5">
            {data && (
              <span className="font-mono text-[11px] text-muted">
                {data.total_topics} topic{data.total_topics !== 1 ? 's' : ''} · {totalTiles} update{totalTiles !== 1 ? 's' : ''}
              </span>
            )}
            <button
              onClick={handleScanAll}
              disabled={refreshing || !data || data.total_topics === 0}
              className="rounded-md border border-line bg-transparent px-3 py-1.5 text-xs font-semibold text-signal disabled:opacity-50"
            >
              {refreshing ? 'Scanning…' : 'Scan all'}
            </button>
            <button
              onClick={load}
              className="rounded-md border border-line bg-transparent px-3 py-1.5 text-xs font-semibold text-muted hover:text-ink"
            >
              Refresh
            </button>
          </div>
        }
      />

      {error && <p className="mb-4 text-sm text-alert-red">{error}</p>}

      {loading && !data && <Spinner label="Loading global watch…" />}

      {data && (
        <>
          {/* Watched topics summary */}
          {data.topics.length > 0 && (
            <div className="mb-8">
              <div className="mb-2.5 font-mono text-[11px] uppercase tracking-wider text-muted">
                Watched topics
              </div>
              <div className="flex flex-wrap gap-2">
                {data.topics.map((t: ChattyWatchTopic) => (
                  <Badge key={t.id} tone={TOPIC_TONES[t.kind] ?? 'neutral'}>
                    {t.topic}
                    <span className="ml-1 opacity-60">({t.kind})</span>
                  </Badge>
                ))}
              </div>
            </div>
          )}

          {/* Category tiles */}
          {CATEGORY_ORDER.map((cat) => (
            <CategorySection
              key={cat}
              category={cat}
              tiles={data.categories[cat] || []}
            />
          ))}

          {totalTiles === 0 && (
            <EmptyState
              title="No updates yet"
              description="Insights appear as watched topics are checked — scheduled by the heartbeat or via the Scan button above."
              action={
                data.total_topics === 0 ? (
                  <span className="text-sm text-muted">
                    Add topics on the <a href="/insights" className="text-signal underline">Insights</a> page.
                  </span>
                ) : undefined
              }
            />
          )}
        </>
      )}
    </div>
  );
};

export default GlobalWatch;
