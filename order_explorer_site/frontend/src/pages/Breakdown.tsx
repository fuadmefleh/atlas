import React, { Fragment, useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import axios from 'axios';
import {
  addIncome,
  deleteTransaction,
  deleteYearlyRule,
  fetchAllCategories,
  fetchBreakdown,
  fetchYearlyRules,
  setYearly,
  updateItemCategories,
  type BreakdownCategory,
  type BreakdownData,
  type BreakdownLine,
  type YearlyRule,
} from '../api';
import { useToast } from '../hooks/useToast';
import TransactionEditor from '../components/ledger/TransactionEditor';
import RenameItem from '../components/ledger/RenameItem';
import ItemNote from '../components/ledger/ItemNote';
import PageHeader from '../components/ui/PageHeader';
import Card from '../components/ui/Card';
import Spinner from '../components/ui/Spinner';
import Select from '../components/ui/form/Select';

// ---------------------------------------------------------------------------
// Period model. The URL is the source of truth so a view can be bookmarked:
//   ?mode=month&at=2026-11   ?mode=quarter&at=2026-10   ?mode=year&at=2026
//   ?mode=custom&start=2026-01-15&end=2026-02-20       (+ &store=…&cat=…)
// ---------------------------------------------------------------------------

type Mode = 'month' | 'quarter' | 'year' | 'custom';
const MODES: { id: Mode; label: string }[] = [
  { id: 'month', label: 'Month' },
  { id: 'quarter', label: 'Quarter' },
  { id: 'year', label: 'Year' },
  { id: 'custom', label: 'Custom' },
];
const MONTH_NAMES = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const OVERHEAD = 'Tax, fees & tips';

const pad = (n: number) => String(n).padStart(2, '0');
const thisMonth = () => {
  const d = new Date();
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}`;
};
const shiftMonth = (ym: string, n: number) => {
  const d = new Date(Number(ym.slice(0, 4)), Number(ym.slice(5, 7)) - 1 + n, 1);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}`;
};
const lastDay = (ym: string) => new Date(Number(ym.slice(0, 4)), Number(ym.slice(5, 7)), 0).getDate();
const quarterStart = (ym: string) => {
  const m = Number(ym.slice(5, 7));
  return `${ym.slice(0, 4)}-${pad(Math.floor((m - 1) / 3) * 3 + 1)}`;
};
// 'YYYY-13' is a year's 13th period, "Yearly": expenses marked yearly (an HOA due,
// an annual membership) live there instead of in the month they were charged.
const isYearly = (ym: string) => ym.slice(5, 7) === '13';
const monthLabel = (ym: string) =>
  isYearly(ym) ? `${ym.slice(0, 4)} · Yearly` : `${MONTH_NAMES[Number(ym.slice(5, 7)) - 1]} ${ym.slice(0, 4)}`;
const shortMonth = (ym: string) =>
  isYearly(ym) ? `Yearly ’${ym.slice(2, 4)}` : `${MONTH_NAMES[Number(ym.slice(5, 7)) - 1]} ’${ym.slice(2, 4)}`;
// Month stepping that passes through the Yearly period: … Nov, Dec, Yearly, Jan …
const stepMonth = (ym: string, dir: -1 | 1) => {
  const y = Number(ym.slice(0, 4));
  if (isYearly(ym)) return dir === 1 ? `${y + 1}-01` : `${y}-12`;
  if (dir === 1 && ym.endsWith('-12')) return `${y}-13`;
  if (dir === -1 && ym.endsWith('-01')) return `${y - 1}-13`;
  return shiftMonth(ym, dir);
};
const realMonth = (ym: string) => (isYearly(ym) ? `${ym.slice(0, 4)}-12` : ym);

function rangeFor(mode: Mode, at: string, start?: string, end?: string): { start: string; end: string; label: string; yearly?: string } {
  switch (mode) {
    case 'month':
      if (isYearly(at)) return { start: `${at.slice(0, 4)}-01-01`, end: `${at.slice(0, 4)}-12-31`, label: monthLabel(at), yearly: at.slice(0, 4) };
      return { start: `${at}-01`, end: `${at}-${pad(lastDay(at))}`, label: monthLabel(at) };
    case 'quarter': {
      const q0 = quarterStart(at);
      const q2 = shiftMonth(q0, 2);
      return {
        start: `${q0}-01`,
        end: `${q2}-${pad(lastDay(q2))}`,
        label: `Q${Math.floor((Number(q0.slice(5, 7)) - 1) / 3) + 1} ${q0.slice(0, 4)}`,
      };
    }
    case 'year':
      return { start: `${at.slice(0, 4)}-01-01`, end: `${at.slice(0, 4)}-12-31`, label: at.slice(0, 4) };
    default: {
      const s = start ?? `${thisMonth()}-01`;
      const e = end ?? `${thisMonth()}-${pad(lastDay(thisMonth()))}`;
      return { start: s, end: e, label: `${s} → ${e}` };
    }
  }
}

const usd = (n: number) => `$${n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const usd0 = (n: number) => `$${Math.round(n).toLocaleString()}`;

// More spending reads as a warning, less as good news.
const Delta: React.FC<{ change: number; pct: number | null; muted?: boolean; noData?: boolean }> = ({ change, pct, muted, noData }) => {
  if (noData) return <span className="text-muted" title="No orders were imported for the prior period">no data</span>;
  if (Math.abs(change) < 0.005) return <span className="text-muted">—</span>;
  const up = change > 0;
  return (
    <span className={muted ? 'text-muted' : up ? 'text-alert-red' : 'text-alert-green'}>
      {up ? '▲' : '▼'} {usd(Math.abs(change))}
      {pct !== null && <span className="ml-1 text-xs opacity-80">({up ? '+' : ''}{pct.toFixed(0)}%)</span>}
    </span>
  );
};

const VsTypical: React.FC<{ spend: number; typical: number | null }> = ({ spend, typical }) => {
  if (typical === null) return <span className="text-muted">—</span>;
  if (typical < 0.01) return spend > 0 ? <span className="text-xs text-alert-amber">new</span> : <span className="text-muted">—</span>;
  const ratio = spend / typical;
  const tone = ratio >= 1.5 ? 'text-alert-red' : ratio <= 0.67 ? 'text-alert-green' : 'text-ink-dim';
  return (
    <span className={tone} title={`Typical: ${usd(typical)}`}>
      {ratio.toFixed(1)}× <span className="text-xs text-muted">of {usd0(typical)}</span>
    </span>
  );
};

function downloadCsv(data: BreakdownData, label: string) {
  const esc = (v: string | number | null) => {
    const s = v === null ? '' : String(v);
    return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const rows = [['category', 'date', 'item', 'store', 'qty', 'unit_price', 'total', 'order_id']];
  for (const c of data.categories) {
    for (const l of c.lines) rows.push([c.category, l.date, l.name, l.store, String(l.qty), l.unit === null ? '' : String(l.unit), String(l.total), l.order_id]);
  }
  const blob = new Blob([rows.map((r) => r.map(esc).join(',')).join('\n')], { type: 'text/csv' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `spending-by-category-${label.replace(/[^\w-]+/g, '_')}.csv`;
  a.click();
  URL.revokeObjectURL(a.href);
}

// ---------------------------------------------------------------------------

const Breakdown: React.FC = () => {
  const [params, setParams] = useSearchParams();
  const mode = (params.get('mode') as Mode) || 'month';
  const at = params.get('at') || thisMonth();
  const store = params.get('store') || '';
  const openCat = params.get('cat');
  const range = rangeFor(mode, at, params.get('start') ?? undefined, params.get('end') ?? undefined);

  const [data, setData] = useState<BreakdownData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [showZero, setShowZero] = useState(false);
  const [showIncome, setShowIncome] = useState(false);
  const [incomeForm, setIncomeForm] = useState<{ date: string; name: string; amount: string; note: string } | null>(null);
  const [incomeSaving, setIncomeSaving] = useState(false);
  const [lineFilter, setLineFilter] = useState('');
  const [reloadKey, setReloadKey] = useState(0);
  const [knownCategories, setKnownCategories] = useState<string[]>([]);
  // The last move, kept so it can be undone: each item's category before it.
  const [lastMove, setLastMove] = useState<Record<string, string> | null>(null);
  const [moving, setMoving] = useState(false);
  const { showToast } = useToast();

  useEffect(() => {
    fetchAllCategories().then(setKnownCategories).catch(() => {});
  }, [reloadKey]);

  useEffect(() => {
    let live = true;
    setLoading(true);
    fetchBreakdown({ start: range.start, end: range.end, store: store || undefined, yearly: range.yearly })
      .then((d) => {
        if (live) {
          setData(d);
          setError(null);
        }
      })
      .catch((e) => live && setError(String(e?.message ?? e)))
      .finally(() => live && setLoading(false));
    return () => {
      live = false;
    };
  }, [range.start, range.end, range.yearly, store, reloadKey]);

  const update = (patch: Record<string, string | null>) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) {
      if (v === null || v === '') next.delete(k);
      else next.set(k, v);
    }
    setParams(next, { replace: true });
  };

  const setMode = (m: Mode) => {
    if (m === 'custom') update({ mode: m, start: range.start, end: range.end, at: null });
    else
      update({
        mode: m,
        at: m === 'year' ? at.slice(0, 4) : at.length === 4 ? `${at}-01` : m === 'quarter' ? realMonth(at) : at,
        start: null,
        end: null,
      });
  };
  const step = (dir: -1 | 1) => {
    if (mode === 'month') update({ at: stepMonth(at, dir) });
    else if (mode === 'quarter') update({ at: shiftMonth(quarterStart(at), dir * 3) });
    else if (mode === 'year') update({ at: String(Number(at.slice(0, 4)) + dir) });
  };
  const toggleCat = (c: string) => update({ cat: openCat === c ? null : c });
  const jumpToCell = (month: string, category: string) => update({ mode: 'month', at: month, start: null, end: null, cat: category });

  const categoryOptions = useMemo(
    () => [...new Set([...knownCategories, ...(data?.categories.map((c) => c.category) ?? [])])].sort((a, b) => a.localeCompare(b)),
    [knownCategories, data],
  );

  // Sends items to categories (name → target), one request per target. Every
  // purchase of an item moves, in every month — the same rule as the Items page.
  const applyMoves = useCallback(async (targets: Record<string, string>) => {
    const byTarget: Record<string, string[]> = {};
    for (const [name, cat] of Object.entries(targets)) (byTarget[cat] ??= []).push(name);
    for (const [cat, names] of Object.entries(byTarget)) await updateItemCategories(names, cat);
  }, []);

  const runMove = useCallback(
    async (targets: Record<string, string>, undo: Record<string, string> | null, message: string) => {
      setMoving(true);
      try {
        await applyMoves(targets);
        setLastMove(undo);
        showToast(message, undo ? 'green' : 'amber');
        setReloadKey((k) => k + 1);
      } catch (e) {
        showToast(`Couldn’t move: ${e instanceof Error ? e.message : String(e)}`, 'red');
      } finally {
        setMoving(false);
      }
    },
    [applyMoves, showToast],
  );

  // current: item name → its category now.
  const moveItems = useCallback(
    (current: Record<string, string>, to: string) => {
      const names = Object.keys(current).filter((n) => current[n] !== to);
      if (names.length === 0) return;
      const undo = Object.fromEntries(names.map((n) => [n, current[n]]));
      return runMove(
        Object.fromEntries(names.map((n) => [n, to])),
        undo,
        `Moved ${names.length} item${names.length > 1 ? 's' : ''} to ${to}`,
      );
    },
    [runMove],
  );
  const undoLast = () => {
    if (!lastMove) return;
    const n = Object.keys(lastMove).length;
    runMove(lastMove, null, `Undone: ${n} item${n > 1 ? 's' : ''} moved back`);
  };

  const [yearlyRules, setYearlyRules] = useState<YearlyRule[]>([]);
  const [editingTxn, setEditingTxn] = useState<number | null>(null);
  const closeEditor = useCallback(() => setEditingTxn(null), []);
  useEffect(() => {
    fetchYearlyRules().then(setYearlyRules).catch(() => {});
  }, [reloadKey]);

  const markYearly = useCallback(
    async (txnId: number, yearly: boolean, scope: 'charge' | 'merchant') => {
      setMoving(true);
      try {
        const r = await setYearly(txnId, yearly, scope);
        showToast(
          yearly
            ? `${scope === 'merchant' ? `Every ${r.merchant} charge is` : `${r.merchant} is`} now a yearly expense`
            : `${r.merchant} counts in its month again`,
          'green',
        );
        setReloadKey((k) => k + 1);
      } catch (e) {
        showToast(`Couldn’t change it: ${e instanceof Error ? e.message : String(e)}`, 'red');
      } finally {
        setMoving(false);
      }
    },
    [showToast],
  );
  const removeYearlyRule = useCallback(
    async (ruleId: number) => {
      setMoving(true);
      try {
        await deleteYearlyRule(ruleId);
        showToast('Back to monthly: the charge counts in its own month again', 'amber');
        setReloadKey((k) => k + 1);
      } catch (e) {
        showToast(`Couldn’t remove: ${e instanceof Error ? e.message : String(e)}`, 'red');
      } finally {
        setMoving(false);
      }
    },
    [showToast],
  );

  const visible = useMemo(
    () => (data ? data.categories.filter((c) => showZero || c.spend > 0) : []),
    [data, showZero],
  );
  const hiddenZero = data ? data.categories.length - data.categories.filter((c) => c.spend > 0).length : 0;
  const maxSpend = Math.max(0.01, ...visible.map((c) => c.spend));
  const noPrev = !!data && data.summary.prev_orders === 0;
  const hasBudget = !!data && data.budget_total != null && !data.yearly;

  return (
    <div className="mx-auto max-w-[1200px] px-4 py-6 md:px-6">
      <PageHeader eyebrow="Ledger / Breakdown" title="Spending by category" />

      {/* ---- Controls ---------------------------------------------------- */}
      <Card className="mb-5" padding={14}>
        <div className="flex flex-wrap items-center gap-3">
          <div className="flex overflow-hidden rounded-lg border border-line">
            {MODES.map((m) => (
              <button
                key={m.id}
                type="button"
                onClick={() => setMode(m.id)}
                className={`px-3 py-1.5 text-sm transition-colors ${
                  mode === m.id ? 'bg-signal text-white' : 'bg-surface text-ink-dim hover:bg-surface-dim'
                }`}
              >
                {m.label}
              </button>
            ))}
          </div>

          {mode !== 'custom' ? (
            <div className="flex items-center gap-1">
              <button type="button" onClick={() => step(-1)} className="rounded-md border border-line px-2.5 py-1.5 text-sm text-ink-dim hover:bg-surface-dim" aria-label="Previous period">
                ‹
              </button>
              {mode === 'year' ? (
                <input
                  type="number"
                  value={at.slice(0, 4)}
                  onChange={(e) => e.target.value.length === 4 && update({ at: e.target.value })}
                  className="w-24 rounded-lg border border-line bg-surface px-3 py-1.5 text-center font-mono text-sm text-ink"
                />
              ) : (
                <input
                  type="month"
                  value={mode === 'quarter' ? quarterStart(at) : realMonth(at)}
                  onChange={(e) => e.target.value && update({ at: e.target.value })}
                  className={`rounded-lg border bg-surface px-3 py-1.5 font-mono text-sm text-ink ${isYearly(at) ? 'border-line opacity-40' : 'border-line'}`}
                />
              )}
              {mode === 'month' && (
                <button
                  type="button"
                  onClick={() => update({ at: isYearly(at) ? `${at.slice(0, 4)}-12` : `${at.slice(0, 4)}-13` })}
                  title="The year's 13th period: expenses marked yearly"
                  className={`rounded-md border px-2.5 py-1.5 text-sm ${isYearly(at) ? 'border-signal bg-signal text-white' : 'border-line text-ink-dim hover:bg-surface-dim'}`}
                >
                  Yearly {at.slice(0, 4)}
                </button>
              )}
              <button type="button" onClick={() => step(1)} className="rounded-md border border-line px-2.5 py-1.5 text-sm text-ink-dim hover:bg-surface-dim" aria-label="Next period">
                ›
              </button>
              {(mode === 'quarter' || mode === 'month') && (
                <span className="ml-2 font-mono text-sm text-muted">{range.label}</span>
              )}
            </div>
          ) : (
            <div className="flex items-center gap-2">
              <input type="date" value={range.start} onChange={(e) => e.target.value && update({ start: e.target.value })} className="rounded-lg border border-line bg-surface px-3 py-1.5 font-mono text-sm text-ink" />
              <span className="text-muted">→</span>
              <input type="date" value={range.end} onChange={(e) => e.target.value && update({ end: e.target.value })} className="rounded-lg border border-line bg-surface px-3 py-1.5 font-mono text-sm text-ink" />
            </div>
          )}

          <div className="ml-auto flex items-center gap-2">
            <Select value={store} onChange={(e) => update({ store: e.target.value })} className="!w-auto">
              <option value="">All stores</option>
              {data?.stores_available.map((s) => (
                <option key={s} value={s}>{s}</option>
              ))}
            </Select>
            {data && (
              <button
                type="button"
                onClick={() => downloadCsv(data, range.label)}
                className="rounded-lg border border-line px-3 py-2 text-sm text-ink-dim hover:bg-surface-dim"
              >
                CSV
              </button>
            )}
          </div>
        </div>
      </Card>

      {error && <Card className="mb-5"><p className="text-alert-red">Couldn’t load the breakdown: {error}</p></Card>}
      {!data && loading && <Spinner label="Loading breakdown…" />}

      {data && (
        <div className={loading ? 'opacity-60 transition-opacity' : ''}>
          {/* ---- Summary ---------------------------------------------------- */}
          {data.summary.income != null && (
            <div className={`mb-3 grid grid-cols-1 gap-3 sm:grid-cols-3 ${data.projection ? 'lg:grid-cols-5' : ''}`}>
              <Card padding={14}>
                <div className="mb-1.5 font-mono text-[11px] uppercase tracking-wider text-muted">Income · {range.label}</div>
                <div className="font-mono text-2xl font-bold text-alert-green">{usd(data.summary.income)}</div>
                <div className="mt-1 text-xs text-muted">
                  {noPrev || data.summary.prev_income == null ? 'Income category' : <>prior period {usd(data.summary.prev_income)}</>}
                </div>
                  <div className="mt-2 flex items-center gap-3 text-xs">
                    {(data.income?.length ?? 0) > 0 && (
                      <button type="button" onClick={() => setShowIncome((v) => !v)} className="text-signal hover:underline">
                        {showIncome ? 'Hide' : `Show ${data.income!.length}`}
                      </button>
                    )}
                    {!data.yearly && (
                      <button
                        type="button"
                        onClick={() => {
                          const today = new Date().toISOString().slice(0, 10);
                          setIncomeForm({ date: today < data.range.end ? (today > data.range.start ? today : data.range.start) : data.range.end, name: '', amount: '', note: '' });
                          setShowIncome(true);
                        }}
                        className="text-signal hover:underline"
                      >
                        + Add
                      </button>
                    )}
                  </div>
              </Card>
              <Card padding={14}>
                <div className="mb-1.5 font-mono text-[11px] uppercase tracking-wider text-muted">{(data.summary.saved ?? 0) >= 0 ? 'Saved' : 'Overspent'}</div>
                <div className={`font-mono text-2xl font-bold ${(data.summary.saved ?? 0) >= 0 ? 'text-alert-green' : 'text-alert-red'}`}>
                  {usd(Math.abs(data.summary.saved ?? 0))}
                </div>
                <div className="mt-1 text-xs text-muted">
                  income − spending
                  {data.summary.prev_saved != null && !noPrev && <> · prior {data.summary.prev_saved < 0 ? '−' : ''}{usd(Math.abs(data.summary.prev_saved))}</>}
                </div>
              </Card>
              <Card padding={14}>
                <div className="mb-1.5 font-mono text-[11px] uppercase tracking-wider text-muted">Savings rate</div>
                <div className={`font-mono text-2xl font-bold ${(data.summary.savings_rate ?? 0) >= 0 ? 'text-alert-green' : 'text-alert-red'}`}>
                  {data.summary.savings_rate != null ? `${data.summary.savings_rate.toFixed(1)}%` : '—'}
                </div>
                <div className="mt-1 text-xs text-muted">of income kept</div>
              </Card>
              {data.projection && (
                <>
                  <Card padding={14}>
                    <div className="mb-1.5 font-mono text-[11px] uppercase tracking-wider text-muted">Budget left</div>
                    <div className="font-mono text-2xl font-bold text-ink">{usd(data.projection.budget_left)}</div>
                    <div className="mt-1 text-xs text-muted">
                      of {usd(data.budget_total ?? 0)}
                      {data.projection.over_count > 0 && (
                        <span className="text-alert-red">
                          {' '}· {data.projection.over_count} over by {usd(data.projection.over_budget)}
                        </span>
                      )}
                    </div>
                  </Card>
                  {data.projection.saved_if_used != null && (
                    <Card padding={14}>
                      <div
                        className="mb-1.5 font-mono text-[11px] uppercase tracking-wider text-muted"
                        title="Income minus what you'd spend if every budget gets fully used. A budget that's already over counts at what was actually spent."
                      >
                        Saved if budgets are used
                      </div>
                      <div className={`font-mono text-2xl font-bold ${data.projection.saved_if_used >= 0 ? 'text-alert-green' : 'text-alert-red'}`}>
                        {data.projection.saved_if_used < 0 ? '−' : ''}
                        {usd(Math.abs(data.projection.saved_if_used))}
                      </div>
                      <div className="mt-1 text-xs text-muted">
                        income − {usd(data.projection.spend_if_used)}
                        {data.summary.income ? ` · ${((data.projection.saved_if_used / data.summary.income) * 100).toFixed(1)}%` : ''}
                      </div>
                    </Card>
                  )}
                </>
              )}
            </div>
          )}
          {incomeForm && (
            <Card padding={14} className="mb-3">
              <form
                className="flex flex-wrap items-end gap-2"
                onSubmit={async (e) => {
                  e.preventDefault();
                  const amount = Number(incomeForm.amount.replace(/[$,\s]/g, ''));
                  if (!incomeForm.name.trim() || !Number.isFinite(amount) || amount === 0) {
                    showToast('Give the income a name and an amount', 'red');
                    return;
                  }
                  setIncomeSaving(true);
                  try {
                    await addIncome({ date: incomeForm.date, name: incomeForm.name.trim(), amount, note: incomeForm.note.trim() });
                    showToast(`Added ${usd(amount)} income`, 'green');
                    setIncomeForm(null);
                    setReloadKey((k) => k + 1);
                  } catch (err) {
                    showToast(`Couldn’t add income: ${axios.isAxiosError(err) ? (err.response?.data as { detail?: string })?.detail ?? err.message : String(err)}`, 'red');
                  } finally {
                    setIncomeSaving(false);
                  }
                }}
              >
                <label className="flex flex-col gap-1 text-[11px] text-muted">
                  Date
                  <input type="date" required value={incomeForm.date} onChange={(e) => setIncomeForm({ ...incomeForm, date: e.target.value })} className="rounded-md border border-line bg-surface px-2 py-1.5 text-sm text-ink" />
                </label>
                <label className="flex min-w-[180px] flex-1 flex-col gap-1 text-[11px] text-muted">
                  From
                  <input autoFocus value={incomeForm.name} onChange={(e) => setIncomeForm({ ...incomeForm, name: e.target.value })} placeholder="e.g. Rental income, Side work, Monthly income" className="rounded-md border border-line bg-surface px-2 py-1.5 text-sm text-ink" />
                </label>
                <label className="flex w-32 flex-col gap-1 text-[11px] text-muted">
                  Amount
                  <input inputMode="decimal" value={incomeForm.amount} onChange={(e) => setIncomeForm({ ...incomeForm, amount: e.target.value })} placeholder="0.00" className="rounded-md border border-line bg-surface px-2 py-1.5 text-right font-mono text-sm text-ink" />
                </label>
                <label className="flex min-w-[160px] flex-1 flex-col gap-1 text-[11px] text-muted">
                  Note
                  <input value={incomeForm.note} onChange={(e) => setIncomeForm({ ...incomeForm, note: e.target.value })} placeholder="optional" className="rounded-md border border-line bg-surface px-2 py-1.5 text-sm text-ink" />
                </label>
                <button type="submit" disabled={incomeSaving} className="rounded-md bg-signal px-3 py-1.5 text-sm font-semibold text-white disabled:opacity-50">
                  {incomeSaving ? 'Adding…' : 'Add income'}
                </button>
                <button type="button" onClick={() => setIncomeForm(null)} className="px-2 py-1.5 text-sm text-muted hover:text-ink">
                  Cancel
                </button>
              </form>
              <p className="mt-2 text-[11px] text-muted">
                If Rocket Money later imports the same deposit (same amount, within 5 days), it fills in this entry instead of counting it twice.
              </p>
            </Card>
          )}
          {showIncome && data.income && data.income.length > 0 && (
            <Card padding={0} className="mb-3 overflow-hidden">
              <table className="w-full text-sm">
                <tbody>
                  {data.income.map((x) => (
                    <tr key={x.id} className="border-b border-line last:border-b-0">
                      <td className="px-4 py-2 font-mono text-xs text-muted">{x.date}</td>
                      <td className="px-3 py-2 text-ink">
                        {x.name}
                        {x.note && <span className="ml-2 text-xs italic text-muted">“{x.note}”</span>}
                      </td>
                      <td className="hidden px-3 py-2 text-xs text-muted sm:table-cell">{x.account}</td>
                      <td className={`px-4 py-2 text-right font-mono ${x.amount >= 0 ? 'text-alert-green' : 'text-alert-red'}`}>{usd(x.amount)}</td>
                      <td className="w-16 pr-4 text-right">
                        {x.manual && (
                          <button
                            type="button"
                            onClick={async () => {
                              if (!window.confirm(`Move ${x.name} (${usd(x.amount)}) to the trash? You can restore it for 30 days.`)) return;
                              try {
                                await deleteTransaction(x.id);
                                showToast('Income moved to trash', 'green');
                                setReloadKey((k) => k + 1);
                              } catch {
                                showToast('Couldn’t delete that', 'red');
                              }
                            }}
                            className="text-xs text-muted hover:text-alert-red"
                          >
                            Delete
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
          )}
          <div className="mb-5 grid grid-cols-2 gap-3 md:grid-cols-4">
            <Card padding={14}>
              <div className="mb-1.5 font-mono text-[11px] uppercase tracking-wider text-muted">Spent · {range.label}</div>
              <div className="font-mono text-2xl font-bold text-alert-amber">{usd(data.summary.total)}</div>
              <div className="mt-1 text-xs">
                <Delta change={data.summary.total - data.summary.prev_total} pct={data.summary.change_pct} noData={noPrev} />
                <span className="ml-1 text-muted">vs prior period</span>
              </div>
            </Card>
            <Card padding={14}>
              <div className="mb-1.5 font-mono text-[11px] uppercase tracking-wider text-muted">Items / tax & fees</div>
              <div className="font-mono text-xl font-bold text-ink">{usd(data.summary.item_spend)}</div>
              <div className="mt-1 text-xs text-muted">+ {usd(data.summary.overhead)} tax, fees & tips</div>
            </Card>
            <Card padding={14}>
              <div className="mb-1.5 font-mono text-[11px] uppercase tracking-wider text-muted">Categories</div>
              <div className="font-mono text-2xl font-bold text-signal">{data.summary.categories}</div>
              <div className="mt-1 text-xs text-muted">{data.summary.orders} orders</div>
            </Card>
            <Card padding={14}>
              <div className="mb-1.5 font-mono text-[11px] uppercase tracking-wider text-muted">Prior period</div>
              <div className="font-mono text-xl font-bold text-ink-dim">{noPrev ? 'No data' : usd(data.summary.prev_total)}</div>
              <div className="mt-1 font-mono text-xs text-muted">{data.range.prev_start} → {data.range.prev_end}</div>
            </Card>
          </div>

          {lastMove && (
            <div className="mb-3 flex items-center gap-3 rounded-lg border border-line bg-surface px-4 py-2 text-sm">
              <span className="text-ink-dim">
                Moved {Object.keys(lastMove).length === 1 ? `“${Object.keys(lastMove)[0]}”` : `${Object.keys(lastMove).length} items`}.
              </span>
              <button type="button" onClick={undoLast} disabled={moving} className="font-semibold text-signal hover:underline disabled:opacity-50">
                Undo
              </button>
              <button type="button" onClick={() => setLastMove(null)} className="ml-auto text-muted hover:text-ink" aria-label="Dismiss">
                ×
              </button>
            </div>
          )}

          {data.yearly ? (
            <p className="mb-4 text-sm text-muted">
              Expenses you marked as yearly, charged in {data.yearly}. They aren’t counted in any month, only here and in {data.yearly}’s total.
            </p>
          ) : data.summary.moved_to_yearly.count > 0 ? (
            <p className="mb-4 text-sm text-muted">
              {usd(data.summary.moved_to_yearly.total)} in {data.summary.moved_to_yearly.count} yearly expense
              {data.summary.moved_to_yearly.count === 1 ? '' : 's'} charged in this period {data.summary.moved_to_yearly.count === 1 ? 'is' : 'are'} counted in{' '}
              {data.summary.moved_to_yearly.years.map((y, i) => (
                <Fragment key={y}>
                  {i > 0 && ', '}
                  <button type="button" className="text-signal hover:underline" onClick={() => update({ mode: 'month', at: `${y}-13`, start: null, end: null })}>
                    {y} · Yearly
                  </button>
                </Fragment>
              ))}{' '}
              instead.
            </p>
          ) : data.summary.yearly_spend > 0 ? (
            <p className="mb-4 text-sm text-muted">Includes {usd(data.summary.yearly_spend)} of yearly expenses.</p>
          ) : null}

          {/* ---- Category table -------------------------------------------- */}
          <Card className="mb-5" padding={0}>
            <div className="flex flex-wrap items-center gap-3 border-b border-line px-4 py-3">
              <h2 className="m-0 font-mono text-xs uppercase tracking-wider text-muted">Categories · {range.label}</h2>
              <div className="ml-auto flex items-center gap-3">
                <input
                  type="search"
                  placeholder="Filter items…"
                  value={lineFilter}
                  onChange={(e) => setLineFilter(e.target.value)}
                  className="w-44 rounded-lg border border-line bg-surface px-3 py-1.5 text-sm text-ink"
                />
                {hiddenZero > 0 && (
                  <label className="flex cursor-pointer items-center gap-1.5 text-xs text-muted">
                    <input type="checkbox" checked={showZero} onChange={(e) => setShowZero(e.target.checked)} />
                    show {hiddenZero} with $0 this period
                  </label>
                )}
              </div>
            </div>
            {visible.length === 0 ? (
              <p className="px-4 py-8 text-center text-muted">No purchases in this period{store ? ` at ${store}` : ''}.</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-sm">
                  <thead>
                    <tr className="border-b border-line bg-surface-dim text-left font-mono text-[11px] uppercase tracking-wider text-muted">
                      <th className="w-8 px-2 py-2.5" />
                      <th className="px-3 py-2.5">Category</th>
                      <th className="px-3 py-2.5 text-right">Spent</th>
                      {hasBudget && (
                        <th className="px-3 py-2.5 text-right" title="Your budget for this period (monthly budget × months), and what's been spent against it">
                          Budget
                        </th>
                      )}
                      <th className="hidden px-3 py-2.5 sm:table-cell" style={{ width: '22%' }}>Share</th>
                      <th className="px-3 py-2.5 text-right">vs prior</th>
                      <th className="hidden px-3 py-2.5 text-right md:table-cell" title={`Average over the ${data.summary.typical_months} months with data before this period, scaled to its length`}>
                        vs typical
                      </th>
                      <th className="hidden px-3 py-2.5 text-right md:table-cell">Orders</th>
                      <th className="hidden px-3 py-2.5 text-right md:table-cell">Units</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visible.map((c) => (
                      <CategoryRow
                        key={c.category}
                        c={c}
                        open={openCat === c.category}
                        maxSpend={maxSpend}
                        noPrev={noPrev}
                        filter={lineFilter}
                        options={categoryOptions}
                        moving={moving}
                        onMove={moveItems}
                        onYearly={markYearly}
                        onEdit={setEditingTxn}
                        onRenamed={() => setReloadKey((k) => k + 1)}
                        inYearlyView={!!data.yearly}
                        showBudget={hasBudget}
                        onToggle={() => toggleCat(c.category)}
                      />
                    ))}
                    <tr className="border-t border-line text-ink-dim">
                      <td />
                      <td className="px-3 py-2.5 italic">{OVERHEAD}</td>
                      <td className="px-3 py-2.5 text-right font-mono">{usd(data.summary.overhead)}</td>
                      {hasBudget && <td className="px-3 py-2.5 text-right text-[11px] text-muted">split into budgets</td>}
                      <td className="hidden sm:table-cell" />
                      <td className="px-3 py-2.5 text-right font-mono text-xs">
                        <Delta change={data.summary.overhead - data.summary.prev_overhead} pct={null} muted noData={noPrev} />
                      </td>
                      <td className="hidden md:table-cell" colSpan={3} />
                    </tr>
                    <tr className="border-t-2 border-line font-semibold">
                      <td />
                      <td className="px-3 py-2.5">Total</td>
                      <td className="px-3 py-2.5 text-right font-mono text-alert-amber">{usd(data.summary.total)}</td>
                      {hasBudget && (
                        <td className="px-3 py-2.5 text-right">
                          <BudgetCell spent={data.summary.total} amount={data.budget_total ?? 0} label="all budgets" />
                        </td>
                      )}
                      <td className="hidden sm:table-cell" />
                      <td className="px-3 py-2.5 text-right font-mono text-xs">
                        <Delta change={data.summary.total - data.summary.prev_total} pct={data.summary.change_pct} noData={noPrev} />
                      </td>
                      <td className="hidden md:table-cell" colSpan={3} />
                    </tr>
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          {/* ---- Month × category grid -------------------------------------- */}
          <MonthGrid data={data} selected={mode === 'month' ? at : null} openCat={openCat} onPick={jumpToCell} />

          <YearlyList rules={yearlyRules} busy={moving} onRemove={removeYearlyRule} />
          <TransactionEditor txnId={editingTxn} onClose={closeEditor} onSaved={() => setReloadKey((k) => k + 1)} />
        </div>
      )}
    </div>
  );
};

// ---------------------------------------------------------------------------

// A category picker: existing categories, or type a new one.
const CategoryPicker: React.FC<{
  value: string;
  options: string[];
  disabled?: boolean;
  placeholder?: string;
  onPick: (category: string) => void;
}> = ({ value, options, disabled, placeholder, onPick }) => {
  const [adding, setAdding] = useState(false);
  const [draft, setDraft] = useState('');
  const commit = () => {
    const v = draft.trim();
    setAdding(false);
    setDraft('');
    if (v) onPick(v);
  };
  if (adding) {
    return (
      <span className="inline-flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
        <input
          autoFocus
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') commit();
            if (e.key === 'Escape') setAdding(false);
          }}
          placeholder="New category"
          className="w-36 rounded-md border border-signal bg-surface px-2 py-1 text-xs text-ink"
        />
        <button type="button" onClick={commit} className="rounded-md bg-signal px-2 py-1 text-xs text-white">OK</button>
      </span>
    );
  }
  return (
    <select
      value={placeholder ? '' : value}
      disabled={disabled}
      onClick={(e) => e.stopPropagation()}
      onChange={(e) => {
        const v = e.target.value;
        if (v === '__new__') setAdding(true);
        else if (v && v !== value) onPick(v);
      }}
      className="max-w-[11rem] rounded-md border border-line bg-surface px-1.5 py-1 text-xs text-ink-dim outline-none hover:border-signal focus:border-signal disabled:opacity-50"
    >
      {placeholder && <option value="">{placeholder}</option>}
      {options.map((o) => (
        <option key={o} value={o}>{o}</option>
      ))}
      <option value="__new__">+ New category…</option>
    </select>
  );
};

/** "$984 of $700" with a small bar: green under budget, red over. */
const BudgetCell: React.FC<{ spent: number; amount: number; label: string; others?: string[] }> = ({ spent, amount, label, others = [] }) => {
  const over = spent > amount + 0.005;
  const pct = amount > 0 ? Math.min(100, (spent / amount) * 100) : spent > 0 ? 100 : 0;
  const title =
    `${label} budget: ${usd(spent)} spent of ${usd(amount)}` +
    (others.length ? ` (also counts ${others.join(', ')}; tax & fees included)` : ' (tax & fees included)');
  return (
    <div className="ml-auto w-[76px] sm:w-28" title={title}>
      <div className="whitespace-nowrap font-mono text-xs text-ink-dim">
        of <span className="font-semibold text-ink">{usd0(amount)}</span>
      </div>
      <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-line">
        <div className={`h-full rounded-full ${over ? 'bg-alert-red' : 'bg-alert-green'}`} style={{ width: `${pct}%` }} />
      </div>
      <div className={`mt-0.5 whitespace-nowrap font-mono text-[11px] ${over ? 'text-alert-red' : 'text-alert-green'}`}>
        {over ? `${usd0(spent - amount)} over` : `${usd0(amount - spent)} left`}
        {others.length > 0 && <span className="hidden text-muted sm:inline"> · +{others.length}</span>}
      </div>
    </div>
  );
};

const CategoryRow: React.FC<{
  c: BreakdownCategory;
  open: boolean;
  maxSpend: number;
  noPrev: boolean;
  filter: string;
  options: string[];
  moving: boolean;
  onMove: (current: Record<string, string>, to: string) => void;
  onYearly: (txnId: number, yearly: boolean, scope: 'charge' | 'merchant') => void;
  inYearlyView: boolean;
  onEdit: (txnId: number) => void;
  onRenamed: () => void;
  showBudget?: boolean;
  onToggle: () => void;
}> = ({ c, open, maxSpend, noPrev, filter, options, moving, onMove, onYearly, inYearlyView, onEdit, onRenamed, showBudget, onToggle }) => {
  const q = filter.trim().toLowerCase();
  const lines = q ? c.lines.filter((l) => l.name.toLowerCase().includes(q)) : c.lines;
  const dimmed = q && lines.length === 0;
  const [selected, setSelected] = useState<Set<string>>(new Set());
  // Moved items leave this category on reload; drop them from the selection.
  useEffect(() => {
    const present = new Set(c.lines.map((l) => l.name));
    setSelected((cur) => {
      const next = new Set([...cur].filter((n) => present.has(n)));
      return next.size === cur.size ? cur : next;
    });
  }, [c.lines]);

  const visibleNames = [...new Set(lines.map((l) => l.name))];
  const allChecked = visibleNames.length > 0 && visibleNames.every((n) => selected.has(n));
  const toggleOne = (name: string) =>
    setSelected((cur) => {
      const next = new Set(cur);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  const toggleAll = () => setSelected(allChecked ? new Set() : new Set(visibleNames));
  const moveSelected = (to: string) => onMove(Object.fromEntries([...selected].map((n) => [n, c.category])), to);

  return (
    <Fragment>
      <tr
        onClick={onToggle}
        className={`cursor-pointer border-b border-line transition-colors hover:bg-surface-dim ${open ? 'bg-surface-dim' : ''} ${dimmed ? 'opacity-40' : ''}`}
      >
        <td className="px-2 py-2.5 text-center text-muted">{open ? '▾' : '▸'}</td>
        <td className="px-3 py-2.5 font-semibold text-ink">
          {c.category}
          {q && lines.length > 0 && <span className="ml-2 text-xs font-normal text-signal">{lines.length} match</span>}
        </td>
        <td className="px-3 py-2.5 text-right font-mono font-bold text-ink">{usd(c.spend)}</td>
        {showBudget && (
          <td className="px-3 py-2.5 text-right">
            {c.budget ? (
              c.budget.own ? (
                <BudgetCell
                  spent={c.budget.spent}
                  amount={c.budget.amount}
                  label={c.budget.name}
                  others={c.budget.sources.filter((s) => s !== c.category)}
                />
              ) : (
                <Link
                  to="/budget"
                  onClick={(e) => e.stopPropagation()}
                  title={`${c.category} has no budget of its own; it counts toward ${c.budget.name} (change that on the Budget page)`}
                  className="block text-xs text-muted hover:text-ink"
                >
                  → {c.budget.name}
                  <span className="block font-mono text-[11px]">
                    {usd0(c.budget.spent)} of {usd0(c.budget.amount)}
                  </span>
                </Link>
              )
            ) : (
              <span className="text-muted">—</span>
            )}
          </td>
        )}
        <td className="hidden px-3 py-2.5 sm:table-cell">
          <div className="flex items-center gap-2">
            <div className="h-2 flex-1 overflow-hidden rounded-full bg-surface-dim">
              <div className="h-full rounded-full bg-alert-amber" style={{ width: `${(c.spend / maxSpend) * 100}%` }} />
            </div>
            <span className="w-10 text-right font-mono text-xs text-muted">{c.share.toFixed(0)}%</span>
          </div>
        </td>
        <td className="px-3 py-2.5 text-right font-mono text-xs">
          <Delta change={c.change} pct={c.change_pct} noData={noPrev} />
        </td>
        <td className="hidden px-3 py-2.5 text-right font-mono text-xs md:table-cell">
          <VsTypical spend={c.spend} typical={c.typical} />
        </td>
        <td className="hidden px-3 py-2.5 text-right text-ink-dim md:table-cell">{c.orders}</td>
        <td className="hidden px-3 py-2.5 text-right text-ink-dim md:table-cell">{c.units}</td>
      </tr>
      {open && (
        <tr className="border-b border-line bg-surface-dim/50">
          <td />
          <td colSpan={showBudget ? 8 : 7} className="px-3 pb-4 pt-1">
            {lines.length === 0 ? (
              <p className="py-3 text-sm text-muted">
                {c.lines.length === 0 ? `Nothing bought in this category this period (prior period: ${usd(c.prev_spend)}).` : 'No items match the filter.'}
              </p>
            ) : (
              <>
                <div className="flex min-h-[2.25rem] flex-wrap items-center gap-2 py-1.5 text-xs">
                  {selected.size > 0 ? (
                    <>
                      <span className="font-semibold text-ink">{selected.size} selected</span>
                      <CategoryPicker
                        value={c.category}
                        options={options.filter((o) => o !== c.category)}
                        disabled={moving}
                        placeholder="Move to…"
                        onPick={moveSelected}
                      />
                      <button type="button" onClick={() => setSelected(new Set())} className="text-muted hover:text-ink">
                        clear
                      </button>
                    </>
                  ) : (
                    <span className="text-muted">
                      Wrong category? Change it per item, or tick several and move them together. A change applies to every purchase of that item, in every month.
                    </span>
                  )}
                </div>
                <table className="w-full text-sm">
                  <thead>
                    <tr className="text-left font-mono text-[10px] uppercase tracking-wider text-muted">
                      <th className="w-6 py-1.5 pr-2">
                        <input type="checkbox" checked={allChecked} onChange={toggleAll} aria-label="Select all items" />
                      </th>
                      <th className="py-1.5 pr-3">Date</th>
                      <th className="py-1.5 pr-3">Item</th>
                      <th className="hidden py-1.5 pr-3 sm:table-cell">Store</th>
                      <th className="py-1.5 pr-3 text-right">Qty</th>
                      <th className="py-1.5 pr-3 text-right">Total</th>
                      <th className="py-1.5">Category</th>
                    </tr>
                  </thead>
                  <tbody>
                    {lines.map((l, i) => (
                      <tr key={`${l.order_id}-${i}`} className={`border-t border-line/60 ${selected.has(l.name) ? 'bg-signal/5' : ''}`}>
                        <td className="py-1.5 pr-2">
                          <input type="checkbox" checked={selected.has(l.name)} onChange={() => toggleOne(l.name)} aria-label={`Select ${l.name}`} />
                        </td>
                        <td className="whitespace-nowrap py-1.5 pr-3 font-mono text-xs text-muted">{l.date}</td>
                        <td className="py-1.5 pr-3">
                          <Link to={`/items/${encodeURIComponent(l.name)}`} className="text-signal hover:underline" onClick={(e) => e.stopPropagation()}>
                            {l.name}
                          </Link>
                          {l.orig && l.orig !== l.name && (
                            <div className="mt-0.5 truncate text-xs text-muted" title={l.orig}>imported as {l.orig}</div>
                          )}
                          {l.txn_name && <div className="mt-0.5 text-xs text-muted">from {l.txn_name}</div>}
                          {l.name !== 'Discounts & adjustments' && (
                            <ItemNote
                              orderId={l.order_id}
                              itemName={l.orig ?? l.name}
                              itemId={l.item_id}
                              note={l.note}
                              onSaved={onRenamed}
                            />
                          )}
                          {l.yearly && !inYearlyView && (
                            <span className="ml-2 rounded bg-signal/10 px-1.5 py-0.5 font-mono text-[10px] uppercase tracking-wider text-signal">
                              Yearly
                            </span>
                          )}
                        </td>
                        <td className="hidden py-1.5 pr-3 text-xs text-muted sm:table-cell">{l.store}</td>
                        <td className="py-1.5 pr-3 text-right text-ink-dim">{l.qty}</td>
                        <td className="py-1.5 pr-3 text-right font-mono text-ink">{usd(l.total)}</td>
                        <td className="py-1.5">
                          <CategoryPicker
                            value={c.category}
                            options={options}
                            disabled={moving}
                            onPick={(to) => onMove({ [l.name]: c.category }, to)}
                          />
                          {l.rm_id ? <YearlyControl line={l} busy={moving} onYearly={onYearly} /> : null}
                          {l.orig ? <RenameItem compact current={l.name} originals={[l.orig]} onRenamed={onRenamed} /> : null}
                          {l.rm_id ? (
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                onEdit(l.rm_id!);
                              }}
                              title="Rename, add a note, or list what this charge bought"
                              className="ml-1.5 rounded-md border border-line px-1.5 py-1 text-xs text-muted hover:border-signal hover:text-ink"
                            >
                              Edit
                            </button>
                          ) : null}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </>
            )}
          </td>
        </tr>
      )}
    </Fragment>
  );
};

// Mark a bank charge as a yearly expense: it leaves the month it was charged in
// and counts in its year's Yearly period (and the year's total) instead.
const YearlyControl: React.FC<{
  line: BreakdownLine;
  busy: boolean;
  onYearly: (txnId: number, yearly: boolean, scope: 'charge' | 'merchant') => void;
}> = ({ line, busy, onYearly }) => {
  const [open, setOpen] = useState(false);
  const [everyCharge, setEveryCharge] = useState(true);
  const isOn = !!line.yearly;
  const apply = (yearly: boolean) => {
    setOpen(false);
    onYearly(line.rm_id!, yearly, everyCharge ? 'merchant' : 'charge');
  };
  return (
    <span className="relative ml-1.5 inline-block" onClick={(e) => e.stopPropagation()}>
      <button
        type="button"
        disabled={busy}
        onClick={() => (isOn ? apply(false) : setOpen((o) => !o))}
        title={isOn ? 'Count this in its month again' : 'Move to the year’s Yearly period'}
        className={`rounded-md border px-1.5 py-1 text-xs disabled:opacity-50 ${
          isOn ? 'border-signal bg-signal/10 text-signal' : 'border-line text-muted hover:border-signal hover:text-ink'
        }`}
      >
        {isOn ? '✓ Yearly' : 'Yearly'}
      </button>
      {open && (
        <div className="absolute right-0 z-20 mt-1 w-64 rounded-lg border border-line bg-surface p-3 text-left text-xs shadow-lg">
          <div className="mb-1.5 font-semibold text-ink">Make this a yearly expense?</div>
          <p className="mb-2 text-muted">
            It leaves {line.date.slice(0, 7)} and counts in {line.date.slice(0, 4)} · Yearly, and in {line.date.slice(0, 4)}’s total.
          </p>
          <label className="mb-2.5 flex items-start gap-1.5 text-ink-dim">
            <input type="checkbox" checked={everyCharge} onChange={(e) => setEveryCharge(e.target.checked)} className="mt-0.5" />
            <span>Every charge from <b className="text-ink">{line.name}</b>, including future ones</span>
          </label>
          <div className="flex items-center gap-2">
            <button type="button" onClick={() => apply(true)} className="rounded-md bg-signal px-2.5 py-1 font-semibold text-white">
              Make yearly
            </button>
            <button type="button" onClick={() => setOpen(false)} className="ml-auto text-muted hover:text-ink">
              Cancel
            </button>
          </div>
        </div>
      )}
    </span>
  );
};

const YearlyList: React.FC<{ rules: YearlyRule[]; busy: boolean; onRemove: (id: number) => void }> = ({ rules, busy, onRemove }) => {
  if (rules.length === 0) return null;
  return (
    <Card className="mt-5" padding={0}>
      <div className="border-b border-line px-4 py-3">
        <h2 className="m-0 font-mono text-xs uppercase tracking-wider text-muted">Yearly expenses · {rules.length}</h2>
        <p className="mt-1 text-xs text-muted">Counted in their year’s Yearly period instead of the month they were charged.</p>
      </div>
      <ul className="divide-y divide-line">
        {rules.map((r) => (
          <li key={r.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2.5 text-sm">
            <span className="min-w-0 flex-1 truncate text-ink">{r.name}</span>
            <span className="text-xs text-muted">
              {r.kind === 'merchant'
                ? `every charge (${r.charges} so far)`
                : `${r.date ?? ''}${r.amount !== null ? ` · ${usd(r.amount)}` : ''}`}
            </span>
            <button type="button" disabled={busy} onClick={() => onRemove(r.id)} className="text-xs text-muted hover:text-alert-red disabled:opacity-50">
              Back to monthly
            </button>
          </li>
        ))}
      </ul>
    </Card>
  );
};

// Heatmap: each cell's shade is relative to that category's own busiest month,
// so a small category's spike is as visible as a big one's.
const MonthGrid: React.FC<{
  data: BreakdownData;
  selected: string | null;
  openCat: string | null;
  onPick: (month: string, category: string) => void;
}> = ({ data, selected, openCat, onPick }) => {
  const { months, rows, totals, has_data, income, saved } = data.matrix;
  if (rows.length === 0) return null;
  return (
    <Card padding={0}>
      <div className="border-b border-line px-4 py-3">
        <h2 className="m-0 font-mono text-xs uppercase tracking-wider text-muted">Month × category</h2>
        <p className="mt-1 text-xs text-muted">Darker = a bigger month for that category. Click a cell to open that month and category.</p>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full border-collapse font-mono text-xs">
          <thead>
            <tr className="border-b border-line bg-surface-dim text-muted">
              <th className="sticky left-0 z-10 bg-surface-dim px-3 py-2 text-left font-normal">Category</th>
              {months.map((m, i) => (
                <th
                  key={m}
                  className={`px-2 py-2 text-right font-normal whitespace-nowrap ${m === selected ? 'text-signal' : ''} ${has_data[i] ? '' : 'opacity-40'}`}
                  title={has_data[i] ? undefined : 'No orders imported for this month'}
                >
                  {shortMonth(m)}
                </th>
              ))}
              <th className="px-3 py-2 text-right font-normal">Total</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const max = Math.max(...r.values);
              return (
                <tr key={r.category} className={`border-b border-line/60 ${r.category === openCat ? 'bg-surface-dim' : ''}`}>
                  <td className="sticky left-0 z-10 whitespace-nowrap bg-surface px-3 py-1.5 font-body text-sm text-ink">{r.category}</td>
                  {r.values.map((v, i) => {
                    const t = max > 0 ? v / max : 0;
                    return (
                      <td key={months[i]} className="p-0.5">
                        <button
                          type="button"
                          onClick={() => onPick(months[i], r.category)}
                          title={`${r.category} · ${monthLabel(months[i])}: ${usd(v)}`}
                          className={`w-full rounded px-1.5 py-1 text-right transition-shadow hover:ring-1 hover:ring-signal ${
                            months[i] === selected ? 'ring-1 ring-signal/60' : ''
                          } ${v === 0 ? 'text-muted/50' : t > 0.55 ? 'text-white' : 'text-ink'}`}
                          style={v > 0 ? { background: `color-mix(in srgb, var(--alert-amber) ${Math.round(12 + t * 78)}%, transparent)` } : undefined}
                        >
                          {v === 0 ? '·' : usd0(v)}
                        </button>
                      </td>
                    );
                  })}
                  <td className="px-3 py-1.5 text-right text-ink-dim">{usd0(r.total)}</td>
                </tr>
              );
            })}
            <tr className="border-t-2 border-line font-semibold">
              <td className="sticky left-0 z-10 bg-surface px-3 py-2 font-body text-sm">All spending</td>
              {totals.map((t, i) => (
                <td key={months[i]} className={`px-2 py-2 text-right ${months[i] === selected ? 'text-signal' : 'text-ink'}`}>
                  {t ? usd0(t) : '·'}
                </td>
              ))}
              <td className="px-3 py-2 text-right text-alert-amber">{usd0(totals.reduce((a, b) => a + b, 0))}</td>
            </tr>
            {income && saved && (
              <>
                <tr className="font-semibold">
                  <td className="sticky left-0 z-10 bg-surface px-3 py-2 font-body text-sm">Income</td>
                  {income.map((v, i) => (
                    <td key={months[i]} className="px-2 py-2 text-right text-alert-green">
                      {v == null ? '' : v ? usd0(v) : '·'}
                    </td>
                  ))}
                  <td className="px-3 py-2 text-right text-alert-green">{usd0(income.reduce<number>((a, b) => a + (b ?? 0), 0))}</td>
                </tr>
                <tr className="border-t border-line font-semibold">
                  <td className="sticky left-0 z-10 bg-surface px-3 py-2 font-body text-sm" title="Income − all spending (yearly expenses are in their Yearly column, not a month)">Saved</td>
                  {saved.map((v, i) => {
                    const inc = income[i];
                    const rate = v != null && inc ? Math.round((v / inc) * 100) : null;
                    return (
                      <td key={months[i]} className={`whitespace-nowrap px-2 py-1.5 text-right ${v == null ? '' : v >= 0 ? 'text-alert-green' : 'text-alert-red'}`}>
                        {v == null ? '' : (
                          <>
                            {v < 0 ? '−' : ''}{usd0(Math.abs(v))}
                            {rate != null && <div className="text-[10px] font-normal opacity-80">{rate}%</div>}
                          </>
                        )}
                      </td>
                    );
                  })}
                  {(() => {
                    const t = saved.reduce<number>((a, b) => a + (b ?? 0), 0);
                    return <td className={`px-3 py-2 text-right ${t >= 0 ? 'text-alert-green' : 'text-alert-red'}`}>{t < 0 ? '−' : ''}{usd0(Math.abs(t))}</td>;
                  })()}
                </tr>
              </>
            )}
          </tbody>
        </table>
      </div>
    </Card>
  );
};

export default Breakdown;
