import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import axios from 'axios';
import { fetchBudgets, saveBudgets, setBudgetMapping, type BudgetData, type BudgetRowData } from '../api';
import PageHeader from '../components/ui/PageHeader';
import Card from '../components/ui/Card';
import StatCard from '../components/ui/StatCard';
import Spinner from '../components/ui/Spinner';
import { useToast } from '../hooks/useToast';

const usd = (n: number) => `${n < 0 ? '−' : ''}$${Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const usd0 = (n: number) => `${n < 0 ? '−' : ''}$${Math.round(Math.abs(n)).toLocaleString()}`;
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const label = (ym: string) => `${MONTHS[Number(ym.slice(5, 7)) - 1]} ${ym.slice(0, 4)}`;
const shift = (ym: string, n: number) => {
  const d = new Date(Number(ym.slice(0, 4)), Number(ym.slice(5, 7)) - 1 + n, 1);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
};
const thisMonth = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
};
const errorText = (e: unknown) =>
  (axios.isAxiosError(e) && (e.response?.data as { detail?: string })?.detail) || (e instanceof Error ? e.message : String(e));
const EVERYTHING_ELSE = 'Everything Else';

/** over: past the budget; pace: ahead of where the month is; ok: fine. */
const status = (r: BudgetRowData, pace: number) => {
  if (r.budget <= 0) return r.spent > 0.005 ? 'over' : 'ok';
  if (r.spent > r.budget + 0.005) return 'over';
  if (r.spent / r.budget > pace + 0.1) return 'pace';
  return 'ok';
};
const barColor = { over: 'bg-alert-red', pace: 'bg-alert-amber', ok: 'bg-alert-green' } as const;
const textColor = { over: 'text-alert-red', pace: 'text-alert-amber', ok: 'text-alert-green' } as const;

const BudgetRow: React.FC<{
  r: BudgetRowData;
  month: string;
  pace: number;
  isCurrent: boolean;
  open: boolean;
  onToggle: () => void;
  onSaveAmount: (amount: number) => Promise<void>;
}> = ({ r, month, pace, isCurrent, open, onToggle, onSaveAmount }) => {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(String(r.budget));
  const s = status(r, pace);
  const fill = r.budget > 0 ? Math.min(100, (r.spent / r.budget) * 100) : r.spent > 0 ? 100 : 0;
  const maxHist = Math.max(r.budget, ...r.history.map((h) => h.spent), 1);

  const commit = async () => {
    const v = Number(draft.replace(/[$,\s]/g, ''));
    if (!Number.isFinite(v) || v < 0) return;
    if (v !== r.budget) await onSaveAmount(Math.round(v * 100) / 100);
    setEditing(false);
  };

  return (
    <div className="border-b border-line last:border-b-0">
      <div className="flex cursor-pointer flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3 hover:bg-surface-2/50" onClick={onToggle}>
        <div className="w-full min-w-0 sm:w-48">
          <div className="flex items-center gap-2">
            <span className="text-muted">{open ? '▾' : '▸'}</span>
            <span className="truncate font-medium text-ink">{r.category}</span>
          </div>
          {r.avg !== null && <div className="ml-5 text-[11px] text-muted">usually {usd0(r.avg)}/mo</div>}
        </div>
        <div className="min-w-[140px] flex-1">
          <div className="relative h-2.5 overflow-hidden rounded-full bg-line">
            <div className={`h-full rounded-full ${barColor[s]}`} style={{ width: `${fill}%` }} />
            {isCurrent && r.budget > 0 && (
              <div className="absolute top-0 h-full w-0.5 bg-ink/50" style={{ left: `${Math.min(100, pace * 100)}%` }} title="Where you'd be at an even pace" />
            )}
          </div>
        </div>
        <div className="w-24 text-right font-mono text-sm text-ink">{usd(r.spent)}</div>
        <div className="w-28 text-right" onClick={(e) => e.stopPropagation()}>
          {editing ? (
            <input
              autoFocus
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onBlur={commit}
              onKeyDown={(e) => {
                if (e.key === 'Enter') commit();
                if (e.key === 'Escape') setEditing(false);
              }}
              inputMode="decimal"
              aria-label={`Budget for ${r.category}`}
              className="w-24 rounded-md border border-signal bg-surface px-2 py-1 text-right font-mono text-sm text-ink outline-none"
            />
          ) : (
            <button
              type="button"
              onClick={() => {
                setDraft(String(r.budget));
                setEditing(true);
              }}
              title="Change this budget"
              className="rounded-md border border-dashed border-line px-2 py-1 font-mono text-sm text-ink-dim hover:border-signal hover:text-ink"
            >
              of {usd0(r.budget)}
            </button>
          )}
        </div>
        <div className={`w-32 whitespace-nowrap text-right font-mono text-sm font-semibold ${textColor[s]}`}>
          {r.left >= 0 ? `${usd(r.left)} left` : `${usd(-r.left)} over`}
        </div>
      </div>
      {open && (
        <div className="grid gap-4 bg-surface-2/30 px-4 pb-4 pt-1 md:grid-cols-2">
          <div>
            <div className="mb-1.5 font-mono text-[10px] uppercase tracking-wider text-muted">Counted here in {label(month)}</div>
            {r.sources.length === 0 ? (
              <p className="text-sm text-muted">Nothing yet.</p>
            ) : (
              <ul className="flex flex-col gap-1 text-sm">
                {r.sources.map((src) => (
                  <li key={src.category} className="flex justify-between gap-3">
                    <Link
                      to={`/breakdown?mode=month&at=${month}&cat=${encodeURIComponent(src.category)}`}
                      className="text-signal hover:underline"
                    >
                      {src.category}
                    </Link>
                    <span className="font-mono text-ink-dim">{usd(src.spent)}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
          <div>
            <div className="mb-1.5 font-mono text-[10px] uppercase tracking-wider text-muted">Last {r.history.length} months</div>
            <div className="flex h-20 items-end gap-1.5">
              {r.history.map((h) => (
                <div key={h.month} className="flex flex-1 flex-col items-center gap-1" title={`${label(h.month)}: ${usd(h.spent)}`}>
                  <div
                    className={`w-full rounded-t ${r.budget > 0 && h.spent > r.budget ? 'bg-alert-red/70' : 'bg-signal/60'}`}
                    style={{ height: `${Math.max(2, (Math.max(0, h.spent) / maxHist) * 64)}px` }}
                  />
                  <span className="font-mono text-[9px] text-muted">{MONTHS[Number(h.month.slice(5, 7)) - 1]}</span>
                </div>
              ))}
            </div>
            {r.budget > 0 && (
              <p className="mt-1 text-[11px] text-muted">
                Over budget in {r.history.filter((h) => h.spent > r.budget).length} of {r.history.length} months
              </p>
            )}
          </div>
        </div>
      )}
    </div>
  );
};

const Budget: React.FC = () => {
  const { showToast } = useToast();
  const [month, setMonth] = useState(thisMonth);
  const [data, setData] = useState<BudgetData | null>(null);
  const [loading, setLoading] = useState(true);
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [newName, setNewName] = useState('');
  const [newAmount, setNewAmount] = useState('');

  const load = useCallback((m: string) => {
    setLoading(true);
    fetchBudgets(m)
      .then(setData)
      .catch((e) => showToast(`Couldn’t load the budget: ${errorText(e)}`, 'red'))
      .finally(() => setLoading(false));
  }, [showToast]);

  useEffect(() => load(month), [month, load]);

  const pace = data ? data.day / data.days : 1;
  const budgetNames = useMemo(() => (data ? data.rows.map((r) => r.category) : []), [data]);

  const writeBudgets = async (rows: { category: string; amount: number }[], msg: string) => {
    try {
      await saveBudgets(rows);
      showToast(msg, 'green');
      load(month);
    } catch (e) {
      showToast(`Couldn’t save: ${errorText(e)}`, 'red');
    }
  };
  const current = () => (data ? data.rows.map((r) => ({ category: r.category, amount: r.budget })) : []);

  const remap = async (category: string, budget: string) => {
    try {
      await setBudgetMapping(category, budget === EVERYTHING_ELSE ? null : budget);
      showToast(`${category} now counts toward ${budget}`, 'green');
      load(month);
    } catch (e) {
      showToast(`Couldn’t change that: ${errorText(e)}`, 'red');
    }
  };

  const over = data ? data.rows.filter((r) => status(r, pace) === 'over') : [];

  return (
    <div className="mx-auto max-w-[1100px] px-4 py-6 md:px-6">
      <PageHeader
        eyebrow="Ledger / Planning"
        title="Budget"
        actions={
          <div className="flex items-center gap-2">
            <button type="button" onClick={() => setMonth((m) => shift(m, -1))} className="rounded-lg border border-line px-3 py-2 text-sm text-ink-dim hover:text-ink" aria-label="Previous month">←</button>
            <span className="min-w-[90px] text-center font-mono text-sm text-ink">{label(month)}</span>
            <button type="button" onClick={() => setMonth((m) => shift(m, 1))} disabled={month >= thisMonth()} className="rounded-lg border border-line px-3 py-2 text-sm text-ink-dim hover:text-ink disabled:opacity-40" aria-label="Next month">→</button>
            {month !== thisMonth() && (
              <button type="button" onClick={() => setMonth(thisMonth())} className="rounded-lg border border-line px-3 py-2 text-sm text-ink-dim hover:text-ink">This month</button>
            )}
          </div>
        }
      />

      {loading && !data ? (
        <Spinner label="Loading budget…" />
      ) : data ? (
        <>
          <div className="mb-5 grid grid-cols-2 gap-3 md:grid-cols-4">
            <StatCard label="Budgeted" value={usd0(data.total_budget)} detail="per month" />
            <StatCard
              label="Spent"
              value={usd0(data.total_spent)}
              tone={data.total_spent > data.total_budget ? 'red' : 'neutral'}
              detail={`${data.total_budget ? Math.round((data.total_spent / data.total_budget) * 100) : 0}% of budget`}
            />
            <StatCard
              label={data.total_left >= 0 ? 'Left' : 'Over'}
              value={usd0(Math.abs(data.total_left))}
              tone={data.total_left >= 0 ? 'green' : 'red'}
              detail={data.is_current ? `${data.days - data.day} days to go` : 'month ended'}
            />
            <StatCard
              label="Over budget"
              value={`${over.length} of ${data.rows.length}`}
              tone={over.length ? 'red' : 'green'}
              detail={data.is_current ? `day ${data.day} of ${data.days}` : 'categories'}
            />
          </div>

          <Card padding={0} className="mb-6 overflow-hidden">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-3">
              <span className="font-mono text-[12px] uppercase tracking-wider text-muted">By category</span>
              <span className="text-xs text-muted">
                {data.is_current && 'The line on each bar is where you’d be at an even pace. '}Click a budget amount to change it.
              </span>
            </div>
            {data.rows.map((r) => (
              <BudgetRow
                key={r.category}
                r={r}
                month={month}
                pace={pace}
                isCurrent={data.is_current}
                open={open.has(r.category)}
                onToggle={() =>
                  setOpen((s) => {
                    const n = new Set(s);
                    if (n.has(r.category)) n.delete(r.category);
                    else n.add(r.category);
                    return n;
                  })
                }
                onSaveAmount={(amount) =>
                  writeBudgets(current().map((b) => (b.category === r.category ? { ...b, amount } : b)), `${r.category}: ${usd0(amount)} a month`)
                }
              />
            ))}
            <div className="flex flex-wrap items-center gap-2 border-t border-line bg-surface-2/30 px-4 py-3">
              <span className="text-xs text-muted">Add a budget:</span>
              <input value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="Category" list="budget-cats" className="w-48 rounded-md border border-line bg-surface px-2 py-1 text-sm text-ink outline-none focus:border-signal" />
              <datalist id="budget-cats">
                {data.categories.map((c) => (
                  <option key={c.category} value={c.category} />
                ))}
              </datalist>
              <input value={newAmount} onChange={(e) => setNewAmount(e.target.value)} placeholder="$ / month" inputMode="decimal" className="w-28 rounded-md border border-line bg-surface px-2 py-1 text-right text-sm text-ink outline-none focus:border-signal" />
              <button
                type="button"
                disabled={!newName.trim() || !Number.isFinite(Number(newAmount.replace(/[$,]/g, '')))}
                onClick={async () => {
                  const rows = current();
                  const at = rows.findIndex((b) => b.category === EVERYTHING_ELSE);
                  rows.splice(at < 0 ? rows.length : at, 0, { category: newName.trim(), amount: Number(newAmount.replace(/[$,]/g, '')) || 0 });
                  await writeBudgets(rows, `Added ${newName.trim()}`);
                  setNewName('');
                  setNewAmount('');
                }}
                className="rounded-md bg-signal px-3 py-1 text-xs font-semibold text-white disabled:opacity-50"
              >
                Add
              </button>
              <span className="ml-auto" />
              <select
                value=""
                onChange={(e) => {
                  const name = e.target.value;
                  if (name && window.confirm(`Remove the ${name} budget? Its spending will count toward ${EVERYTHING_ELSE}.`)) {
                    writeBudgets(current().filter((b) => b.category !== name), `Removed ${name}`);
                  }
                }}
                className="rounded-md border border-line bg-surface px-2 py-1 text-xs text-muted"
                aria-label="Remove a budget"
              >
                <option value="">Remove a budget…</option>
                {budgetNames.filter((n) => n !== EVERYTHING_ELSE).map((n) => (
                  <option key={n} value={n}>{n}</option>
                ))}
              </select>
            </div>
          </Card>

          <Card padding={0} className="overflow-hidden">
            <div className="border-b border-line px-4 py-3">
              <div className="font-mono text-[12px] uppercase tracking-wider text-muted">Where other categories count</div>
              <p className="mt-1 text-xs text-muted">
                Spending in a category with no budget of its own (like Walmart’s “Food” or Amazon items) counts toward the budget you pick here. Anything not picked counts toward {EVERYTHING_ELSE}.
                Order tax &amp; fees are split across each order’s items, and yearly expenses are left out of monthly budgets.
              </p>
            </div>
            <div className="grid gap-x-6 sm:grid-cols-2">
              {data.categories.map((c) => (
                <div key={c.category} className="flex items-center justify-between gap-3 border-b border-line px-4 py-2">
                  <div className="min-w-0">
                    <div className="truncate text-sm text-ink">{c.category}</div>
                    <div className="text-[11px] text-muted">{usd0(c.recent)} in the last 6 months</div>
                  </div>
                  <select
                    value={c.budget}
                    onChange={(e) => remap(c.category, e.target.value)}
                    aria-label={`Budget for ${c.category}`}
                    className={`max-w-[180px] rounded-md border border-line bg-surface px-2 py-1 text-sm ${c.budget === EVERYTHING_ELSE ? 'text-muted' : 'text-ink'}`}
                  >
                    {budgetNames.map((n) => (
                      <option key={n} value={n}>{n}</option>
                    ))}
                  </select>
                </div>
              ))}
            </div>
          </Card>
        </>
      ) : null}
    </div>
  );
};

export default Budget;
