import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Bar, BarChart, CartesianGrid, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import {
  fetchAnalytics,
  fetchCategorizeStatus,
  startCategorize,
  undoCategorize,
  type AnalyticsCategory,
  type AnalyticsData,
  type AnalyticsItem,
  type CategorizeStatus,
} from '../api';
import PageHeader from '../components/ui/PageHeader';
import Card from '../components/ui/Card';
import Spinner from '../components/ui/Spinner';
import Select from '../components/ui/form/Select';
import { useToast } from '../hooks/useToast';

// ---------------------------------------------------------------------------
// Colors: a category keeps its color everywhere and whatever the filter
// (color follows the entity, never its rank). Eight fixed slots; every other
// category folds into the neutral "More categories".
// ---------------------------------------------------------------------------

const CATEGORY_SLOT: Record<string, number> = {
  Food: 1,
  Household: 2,
  Clothing: 3,
  Electronics: 4,
  'Personal Care': 5,
  'Home & Garden': 6,
  'Baby & Kids': 7,
  Toys: 8,
};
const MORE = 'More categories';
const OVERHEAD = 'Tax, fees & tips';

const colorFor = (category: string) =>
  category === OVERHEAD
    ? 'var(--series-overhead)'
    : CATEGORY_SLOT[category]
      ? `var(--series-${CATEGORY_SLOT[category]})`
      : 'var(--series-other)';

// ---------------------------------------------------------------------------
// Periods
// ---------------------------------------------------------------------------

type PeriodId = 'month' | '3m' | 'year' | '12m' | 'all';
const PERIODS: { id: PeriodId; label: string }[] = [
  { id: 'month', label: 'This month' },
  { id: '3m', label: 'Last 3 months' },
  { id: 'year', label: 'This year' },
  { id: '12m', label: 'Last 12 months' },
  { id: 'all', label: 'All time' },
];

const ymd = (d: Date) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;

const periodRange = (id: PeriodId): { start?: string; end?: string } => {
  const now = new Date();
  const end = ymd(now);
  const monthsBack = (n: number) => ymd(new Date(now.getFullYear(), now.getMonth() - n, 1));
  switch (id) {
    case 'month':
      return { start: monthsBack(0), end };
    case '3m':
      return { start: monthsBack(2), end };
    case 'year':
      return { start: `${now.getFullYear()}-01-01`, end };
    case '12m':
      return { start: monthsBack(11), end };
    default:
      return {};
  }
};

// ---------------------------------------------------------------------------
// Formatting
// ---------------------------------------------------------------------------

const usd = (n: number, cents = true) =>
  n.toLocaleString(undefined, {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: cents ? 2 : 0,
    maximumFractionDigits: cents ? 2 : 0,
  });

const usdShort = (n: number) => (Math.abs(n) >= 1000 ? `$${(n / 1000).toFixed(n >= 10000 ? 0 : 1)}k` : `$${Math.round(n)}`);

const monthLabel = (m: string, withYear = false) => {
  const d = new Date(Number(m.slice(0, 4)), Number(m.slice(5, 7)) - 1, 1);
  return d.toLocaleDateString(undefined, withYear ? { month: 'short', year: 'numeric' } : { month: 'short' });
};

const Change: React.FC<{ pct: number | null }> = ({ pct }) => {
  if (pct === null) return <span className="text-muted">new</span>;
  const up = pct > 0;
  return (
    <span className="whitespace-nowrap text-ink-dim">
      <span aria-hidden>{up ? '▲' : pct < 0 ? '▼' : '•'}</span> {up ? '+' : ''}
      {pct.toFixed(0)}%
    </span>
  );
};

const SectionTitle: React.FC<{ children: React.ReactNode; sub?: React.ReactNode }> = ({ children, sub }) => (
  <div className="mb-4">
    <h2 className="font-mono text-xs uppercase tracking-wider text-muted">{children}</h2>
    {sub && <p className="mt-1 text-xs text-muted">{sub}</p>}
  </div>
);

const Kpi: React.FC<{ label: string; value: string; sub?: React.ReactNode }> = ({ label, value, sub }) => (
  <Card padding={18}>
    <div className="mb-2 font-mono text-[11px] uppercase tracking-wider text-muted">{label}</div>
    <div className="font-mono text-2xl font-bold text-ink">{value}</div>
    {sub && <div className="mt-1.5 text-xs text-muted">{sub}</div>}
  </Card>
);

// ---------------------------------------------------------------------------
// Monthly stacked chart
// ---------------------------------------------------------------------------

interface StackRow {
  month: string;
  total: number;
  orders: number;
  in_range: boolean;
  [series: string]: number | string | boolean;
}

const MonthlyTooltip: React.FC<{
  active?: boolean;
  payload?: { dataKey: string; value: number; payload: StackRow }[];
}> = ({ active, payload }) => {
  if (!active || !payload?.length) return null;
  const row = payload[0].payload;
  const parts = payload.filter((p) => p.value > 0).sort((a, b) => b.value - a.value);
  return (
    <div className="min-w-[220px] rounded-lg border border-line bg-surface px-3 py-2.5 text-xs shadow-lg">
      <div className="mb-1.5 flex justify-between gap-4 font-semibold text-ink">
        <span>{monthLabel(row.month, true)}</span>
        <span className="font-mono">{usd(row.total)}</span>
      </div>
      {parts.map((p) => (
        <div key={p.dataKey} className="flex items-center justify-between gap-4 py-0.5 text-ink-dim">
          <span className="flex items-center gap-1.5">
            <span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: colorFor(p.dataKey) }} />
            {p.dataKey}
          </span>
          <span className="font-mono">{usd(p.value)}</span>
        </div>
      ))}
      <div className="mt-1 border-t border-line pt-1 text-muted">
        {row.orders} order{row.orders === 1 ? '' : 's'}
      </div>
    </div>
  );
};

const MonthlyChart: React.FC<{ data: AnalyticsData }> = ({ data }) => {
  const { rows, series } = useMemo(() => {
    // Rank categories by spend across the chart window; named slots keep their color.
    const totals: Record<string, number> = {};
    data.monthly.forEach((m) =>
      Object.entries(m.by_category).forEach(([c, v]) => (totals[c] = (totals[c] || 0) + v)),
    );
    const named = Object.keys(totals)
      .filter((c) => CATEGORY_SLOT[c])
      .sort((a, b) => totals[b] - totals[a]);
    const hasMore = Object.keys(totals).some((c) => !CATEGORY_SLOT[c]);
    const series = [...named, ...(hasMore ? [MORE] : []), OVERHEAD];
    const rows: StackRow[] = data.monthly.map((m) => {
      const r: StackRow = { month: m.month, total: m.total, orders: m.orders, in_range: m.in_range };
      named.forEach((c) => (r[c] = m.by_category[c] || 0));
      if (hasMore)
        r[MORE] = Object.entries(m.by_category)
          .filter(([c]) => !CATEGORY_SLOT[c])
          .reduce((s, [, v]) => s + v, 0);
      r[OVERHEAD] = m.overhead;
      return r;
    });
    return { rows, series };
  }, [data]);

  const anyOutOfRange = rows.some((r) => !r.in_range);

  return (
    <Card className="mb-6">
      <SectionTitle
        sub={
          anyOutOfRange
            ? 'Last 12 months shown for context; the selected period is highlighted.'
            : 'Item spending by category, plus tax, fees & tips — each bar is what you actually paid that month.'
        }
      >
        Spending by month
      </SectionTitle>
      <div className="h-80">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={rows} margin={{ top: 4, right: 4, left: 0, bottom: 0 }} barCategoryGap="22%">
            <CartesianGrid vertical={false} stroke="var(--line)" />
            <XAxis
              dataKey="month"
              tickFormatter={(m: string) => (m.endsWith('-01') ? monthLabel(m, true) : monthLabel(m))}
              tick={{ fontSize: 11, fill: 'var(--muted)' }}
              axisLine={{ stroke: 'var(--line)' }}
              tickLine={false}
              interval="preserveStartEnd"
            />
            <YAxis
              tickFormatter={usdShort}
              tick={{ fontSize: 11, fill: 'var(--muted)' }}
              axisLine={false}
              tickLine={false}
              width={48}
            />
            <Tooltip content={<MonthlyTooltip />} cursor={{ fill: 'var(--surface-dim)', opacity: 0.6 }} />
            {series.map((s, idx) => (
              <Bar
                key={s}
                dataKey={s}
                stackId="spend"
                fill={colorFor(s)}
                stroke="var(--surface)"
                strokeWidth={1}
                radius={idx === series.length - 1 ? [4, 4, 0, 0] : 0}
                isAnimationActive={false}
              >
                {rows.map((r) => (
                  <Cell key={r.month} fillOpacity={r.in_range ? 1 : 0.35} />
                ))}
              </Bar>
            ))}
          </BarChart>
        </ResponsiveContainer>
      </div>
      <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1.5 text-xs text-ink-dim">
        {series.map((s) => (
          <span key={s} className="flex items-center gap-1.5">
            <span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: colorFor(s) }} />
            {s}
          </span>
        ))}
      </div>
    </Card>
  );
};

// ---------------------------------------------------------------------------
// Ranked category list (click to see what's inside)
// ---------------------------------------------------------------------------

const CategoryList: React.FC<{ categories: AnalyticsCategory[] }> = ({ categories }) => {
  const [open, setOpen] = useState<string | null>(null);
  const max = Math.max(...categories.map((c) => c.spend), 1);
  return (
    <ul className="space-y-1">
      {categories.map((c) => {
        const isOpen = open === c.category;
        return (
          <li key={c.category}>
            <button
              type="button"
              onClick={() => setOpen(isOpen ? null : c.category)}
              aria-expanded={isOpen}
              className="w-full rounded-lg border-0 bg-transparent px-2 py-2 text-left hover:bg-surface-dim"
            >
              <div className="mb-1.5 flex items-baseline justify-between gap-3 text-sm">
                <span className="flex min-w-0 items-center gap-2 font-medium text-ink">
                  <span className="inline-block h-2.5 w-2.5 shrink-0 rounded-sm" style={{ background: colorFor(c.category) }} />
                  <span className="truncate">{c.category}</span>
                </span>
                <span className="flex shrink-0 items-baseline gap-3">
                  <span className="text-xs"><Change pct={c.change_pct} /></span>
                  <span className="w-12 text-right text-xs text-muted">{c.share.toFixed(0)}%</span>
                  <span className="w-20 text-right font-mono font-semibold text-ink">{usd(c.spend, false)}</span>
                </span>
              </div>
              <div className="h-2 rounded-full bg-surface-dim">
                <div
                  className="h-2 rounded-full"
                  style={{ width: `${Math.max((c.spend / max) * 100, 1)}%`, background: colorFor(c.category) }}
                />
              </div>
            </button>
            {isOpen && (
              <div className="mb-2 ml-6 mr-2 mt-1 space-y-1 border-l-2 border-line pl-3 text-xs">
                {c.top_items.map((it) => (
                  <div key={it.name} className="flex gap-3 text-ink-dim">
                    <Link to={`/items/${encodeURIComponent(it.name)}`} className="min-w-0 flex-1 truncate hover:text-signal">
                      {it.qty > 1 && <span className="text-muted">{it.qty} × </span>}
                      {it.name}
                    </Link>
                    <span className="shrink-0 font-mono">{usd(it.spend)}</span>
                  </div>
                ))}
                <div className="pt-1 text-muted">
                  {c.units} item{c.units === 1 ? '' : 's'} bought
                  {c.prev_spend > 0 && ` · ${usd(c.prev_spend, false)} the period before`}
                </div>
              </div>
            )}
          </li>
        );
      })}
    </ul>
  );
};

// ---------------------------------------------------------------------------
// Item tables
// ---------------------------------------------------------------------------

const ItemTable: React.FC<{ items: AnalyticsItem[]; mode: 'spend' | 'frequent' }> = ({ items, mode }) => (
  <table className="w-full table-fixed text-sm">
    <thead>
      <tr className="border-b border-line text-left font-mono text-[11px] uppercase tracking-wider text-muted">
        <th className="py-2 pr-3 font-normal">Item</th>
        <th className="w-16 py-2 px-2 text-right font-normal">{mode === 'spend' ? 'Bought' : 'Times'}</th>
        <th className="w-24 py-2 pl-2 text-right font-normal">Spent</th>
      </tr>
    </thead>
    <tbody>
      {items.map((it) => (
        <tr key={it.name} className="border-b border-line/60">
          <td className="py-2 pr-3">
            <Link to={`/items/${encodeURIComponent(it.name)}`} className="block truncate text-ink hover:text-signal">
              {it.name}
            </Link>
            <span className="flex items-center gap-1.5 text-xs text-muted">
              <span className="inline-block h-2 w-2 rounded-sm" style={{ background: colorFor(it.category) }} />
              {it.category} · last {it.last_date}
            </span>
          </td>
          <td className="whitespace-nowrap px-2 py-2 text-right text-ink-dim">
            {mode === 'spend' ? `${it.qty}×` : `${it.purchases}×`}
          </td>
          <td className="whitespace-nowrap py-2 pl-2 text-right font-mono text-ink">{usd(it.spend)}</td>
        </tr>
      ))}
    </tbody>
  </table>
);

// ---------------------------------------------------------------------------
// "Sort uncategorized items" (LLM job)
// ---------------------------------------------------------------------------

const CategorizePanel: React.FC<{ uncategorized: AnalyticsData['uncategorized']; onChanged: () => void }> = ({
  uncategorized,
  onChanged,
}) => {
  const { showToast } = useToast();
  const [status, setStatus] = useState<CategorizeStatus | null>(null);
  const wasRunning = useRef(false);

  const poll = useCallback(async () => {
    try {
      const s = await fetchCategorizeStatus();
      setStatus(s);
      if (wasRunning.current && !s.job.running) {
        showToast(`Sorted ${s.job.categorized ?? 0} items into categories`, 'green');
        onChanged();
      }
      wasRunning.current = s.job.running;
    } catch {
      /* status is best-effort */
    }
  }, [onChanged, showToast]);

  useEffect(() => {
    poll();
  }, [poll]);

  useEffect(() => {
    if (!status?.job.running) return;
    const t = setInterval(poll, 3000);
    return () => clearInterval(t);
  }, [status?.job.running, poll]);

  if (!status) return null;
  const job = status.job;
  const showUndo = !job.running && status.last_run && status.last_run.items > 0;
  if (!job.running && status.uncategorized_items === 0 && !showUndo) return null;

  return (
    <Card className="mb-6 border-l-[3px] border-l-alert-amber">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0 text-sm">
          {job.running ? (
            <>
              <div className="font-semibold text-ink">
                Atlas is sorting items… {job.done ?? 0} of {job.total ?? 0}
              </div>
              <div className="mt-1 text-xs text-muted">
                {job.categorized ?? 0} categorized so far. Runs on your local model; you can leave this page.
              </div>
              <div className="mt-2 h-1.5 w-64 max-w-full rounded-full bg-surface-dim">
                <div
                  className="h-1.5 rounded-full bg-alert-amber transition-all"
                  style={{ width: `${job.total ? ((job.done ?? 0) / job.total) * 100 : 0}%` }}
                />
              </div>
            </>
          ) : status.uncategorized_items > 0 ? (
            <>
              <div className="font-semibold text-ink">
                {usd(status.uncategorized_spend, false)} of your spending (all time) is in “Other”
                {uncategorized.share > 0 && ` — ${uncategorized.share.toFixed(0)}% of this period’s`}
              </div>
              <div className="mt-1 text-xs text-muted">
                {status.uncategorized_items.toLocaleString()} item names have no real category, which hides where the money
                goes. Atlas can sort them with your local model. It only changes items in Other, never ones you set.
              </div>
            </>
          ) : (
            <div className="font-semibold text-ink">Everything has a category.</div>
          )}
          {job.error && !job.running && <div className="mt-1 text-xs text-alert-red">{job.error}</div>}
          {showUndo && status.last_run && (
            <div className="mt-1 text-xs text-muted">
              Last run sorted {status.last_run.items} items.{' '}
              <button
                type="button"
                className="font-semibold text-signal underline"
                onClick={async () => {
                  const r = await undoCategorize();
                  showToast(`Moved ${r.reverted} rows back to Other`, 'amber');
                  poll();
                  onChanged();
                }}
              >
                Undo that run
              </button>
            </div>
          )}
        </div>
        {!job.running && status.uncategorized_items > 0 && (
          <button
            type="button"
            className="h-10 shrink-0 rounded-lg bg-alert-amber px-4 text-sm font-bold text-white"
            onClick={async () => {
              const s = await startCategorize();
              wasRunning.current = true;
              setStatus(s);
            }}
          >
            Sort {status.uncategorized_items.toLocaleString()} items
          </button>
        )}
      </div>
    </Card>
  );
};

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

const Analytics: React.FC = () => {
  const [period, setPeriod] = useState<PeriodId>('12m');
  const [store, setStore] = useState('');
  const [data, setData] = useState<AnalyticsData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const [itemTab, setItemTab] = useState<'spend' | 'frequent'>('spend');

  useEffect(() => {
    let cancelled = false;
    setError(null);
    fetchAnalytics({ ...periodRange(period), store: store || undefined })
      .then((d) => !cancelled && setData(d))
      .catch(() => !cancelled && setError('Couldn’t load analytics.'));
    return () => {
      cancelled = true;
    };
  }, [period, store, reload]);

  const refresh = useCallback(() => setReload((n) => n + 1), []);

  if (!data) {
    return (
      <div className="mx-auto max-w-[1200px] px-4 py-6 md:px-6">
        {error ? <p className="text-sm text-alert-red">{error}</p> : <Spinner label="Crunching your spending…" />}
      </div>
    );
  }

  const k = data.kpis;
  const prevLabel = period === 'all' ? null : 'vs the period before';

  return (
    <div className="mx-auto max-w-[1200px] px-4 py-6 md:px-6">
      <PageHeader eyebrow="Ledger / Analytics" title="Where your money goes" />

      {/* Filters: one row above everything */}
      <div className="mb-6 flex flex-wrap items-center gap-2">
        {PERIODS.map((p) => (
          <button
            key={p.id}
            type="button"
            onClick={() => setPeriod(p.id)}
            className={`h-9 rounded-lg border px-3 text-sm font-semibold transition-colors ${
              period === p.id ? 'border-alert-amber bg-alert-amber text-white' : 'border-line text-ink hover:bg-surface-dim'
            }`}
          >
            {p.label}
          </button>
        ))}
        <div className="ml-auto w-44">
          <Select value={store} onChange={(e) => setStore(e.target.value)} aria-label="Store">
            <option value="">All stores</option>
            {data.stores_available.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </Select>
        </div>
      </div>

      {data.gaps.length > 0 && (
        <div className="mb-6 rounded-lg bg-alert-amber/10 px-4 py-3 text-sm text-ink-dim">
          <span className="font-semibold text-alert-amber">Missing data: </span>
          no orders recorded for{' '}
          {data.gaps
            .map((g) => (g.months === 1 ? monthLabel(g.from, true) : `${monthLabel(g.from, true)} – ${monthLabel(g.to, true)}`))
            .join(', ')}
          . Averages skip those months; comparisons against them will look low.{' '}
          <Link to="/import" className="font-semibold text-signal underline">
            Import the missing orders
          </Link>
        </div>
      )}

      <CategorizePanel uncategorized={data.uncategorized} onChanged={refresh} />

      {/* Headline numbers */}
      <div className="mb-6 grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Kpi
          label="Total spent"
          value={usd(k.total, false)}
          sub={
            prevLabel && k.prev_total > 0 ? (
              <>
                <Change pct={k.total_change_pct} /> {prevLabel} ({usd(k.prev_total, false)})
              </>
            ) : (
              `${data.range.start} to ${data.range.end}`
            )
          }
        />
        <Kpi
          label="Per month"
          value={usd(k.per_month, false)}
          sub={`average over ${k.months} month${k.months === 1 ? '' : 's'} with orders`}
        />
        <Kpi
          label="Orders"
          value={k.orders.toLocaleString()}
          sub={`${usd(k.avg_order)} average · ${k.units.toLocaleString()} items`}
        />
        <Kpi
          label="Tax, fees & tips"
          value={usd(k.overhead, false)}
          sub={`${k.total > 0 ? ((k.overhead / k.total) * 100).toFixed(1) : '0'}% of spending${
            k.tips > 0 ? ` · ${usd(k.tips)} tips` : ''
          }`}
        />
      </div>

      <MonthlyChart data={data} />

      <div className="mb-6 grid grid-cols-1 gap-6 lg:grid-cols-5">
        <Card className="lg:col-span-3">
          <SectionTitle sub="Share of item spending (before tax & fees). Click a category to see what's in it.">
            By category
          </SectionTitle>
          {data.categories.length ? (
            <CategoryList categories={data.categories} />
          ) : (
            <p className="text-sm text-muted">No purchases in this period.</p>
          )}
        </Card>

        <div className="flex flex-col gap-6 lg:col-span-2">
          <Card>
            <SectionTitle>By store</SectionTitle>
            <ul className="space-y-3">
              {data.stores.map((s) => (
                <li key={s.store}>
                  <div className="mb-1.5 flex items-baseline justify-between gap-3 text-sm">
                    <span className="font-medium text-ink">{s.store}</span>
                    <span className="font-mono font-semibold text-ink">{usd(s.spend, false)}</span>
                  </div>
                  <div className="h-2 rounded-full bg-surface-dim">
                    <div className="h-2 rounded-full bg-signal" style={{ width: `${Math.max(s.share, 1)}%` }} />
                  </div>
                  <div className="mt-1 flex justify-between text-xs text-muted">
                    <span>
                      {s.share.toFixed(0)}% · {s.orders} orders
                    </span>
                    {prevLabel && <Change pct={s.change_pct} />}
                  </div>
                </li>
              ))}
              {!data.stores.length && <li className="text-sm text-muted">No orders in this period.</li>}
            </ul>
          </Card>

          <Card>
            <SectionTitle>Biggest purchases</SectionTitle>
            <ul className="space-y-2 text-sm">
              {data.biggest.map((b, i) => (
                <li key={`${b.order_id}-${i}`} className="flex gap-3">
                  <div className="min-w-0 flex-1">
                    <Link to={`/items/${encodeURIComponent(b.name)}`} className="block truncate text-ink hover:text-signal">
                      {b.name}
                    </Link>
                    <span className="text-xs text-muted">
                      {b.date} · {b.store}
                    </span>
                  </div>
                  <span className="shrink-0 font-mono font-semibold text-ink">{usd(b.spend)}</span>
                </li>
              ))}
            </ul>
          </Card>
        </div>
      </div>

      <div className="mb-6 grid grid-cols-1 gap-6 lg:grid-cols-5">
        <Card className="lg:col-span-3">
          <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
            <h2 className="font-mono text-xs uppercase tracking-wider text-muted">Items</h2>
            <div className="flex gap-1.5">
              {(['spend', 'frequent'] as const).map((t) => (
                <button
                  key={t}
                  type="button"
                  onClick={() => setItemTab(t)}
                  className={`h-8 rounded-md px-3 text-xs font-semibold ${
                    itemTab === t ? 'bg-signal text-white' : 'bg-surface-dim text-ink-dim'
                  }`}
                >
                  {t === 'spend' ? 'Most spent on' : 'Bought most often'}
                </button>
              ))}
            </div>
          </div>
          <ItemTable items={itemTab === 'spend' ? data.top_items : data.frequent} mode={itemTab} />
        </Card>

        <Card className="lg:col-span-2">
          <SectionTitle sub="Things you buy again and again, first price vs latest (all time; Amazon left out because its export doesn't give real per-item prices).">
            Price watch
          </SectionTitle>
          {data.price_watch.length ? (
            <ul className="space-y-2.5 text-sm">
              {data.price_watch.map((p) => (
                <li key={p.name}>
                  <div className="flex gap-3">
                    <Link to={`/items/${encodeURIComponent(p.name)}`} className="min-w-0 flex-1 truncate text-ink hover:text-signal">
                      {p.name}
                    </Link>
                    <span className={`shrink-0 font-mono font-semibold ${p.change_pct > 0 ? 'text-alert-red' : 'text-alert-green'}`}>
                      {p.change_pct > 0 ? '▲ +' : '▼ '}
                      {p.change_pct.toFixed(0)}%
                    </span>
                  </div>
                  <div className="text-xs text-muted">
                    {usd(p.first_price)} ({p.first_date.slice(0, 7)}) → {usd(p.last_price)} ({p.last_date.slice(0, 7)}) ·{' '}
                    {p.purchases}× bought
                  </div>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-sm text-muted">Not enough repeat purchases yet.</p>
          )}
        </Card>
      </div>
    </div>
  );
};

export default Analytics;
