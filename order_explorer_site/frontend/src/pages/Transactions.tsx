import { Link } from 'react-router-dom';
import React, { useCallback, useEffect, useState } from 'react';
import { fetchTransactions, type Transaction } from '../api';
import PageHeader from '../components/ui/PageHeader';
import Card from '../components/ui/Card';
import Spinner from '../components/ui/Spinner';
import Select from '../components/ui/form/Select';
import TransactionEditor from '../components/ledger/TransactionEditor';

const PAGE = 50;
const usd = (n: number) =>
  `${n < 0 ? '−' : ''}$${Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

const STATUS_TONE: Record<Transaction['status'], string> = {
  spending: 'text-alert-green',
  covered: 'text-signal',
  transfer: 'text-muted',
  ignored: 'text-muted',
};

/** Every Rocket Money transaction, searchable; click one to rename it, add a note or list its items. */
const Transactions: React.FC = () => {
  const [q, setQ] = useState('');
  const [debounced, setDebounced] = useState('');
  const [month, setMonth] = useState('');
  const [status, setStatus] = useState('');
  const [page, setPage] = useState(0);
  const [data, setData] = useState<{ total: number; transactions: Transaction[] } | null>(null);
  const [loading, setLoading] = useState(true);
  const [editing, setEditing] = useState<number | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    const t = setTimeout(() => {
      setDebounced(q);
      setPage(0);
    }, 300);
    return () => clearTimeout(t);
  }, [q]);

  useEffect(() => {
    let live = true;
    setLoading(true);
    fetchTransactions({ q: debounced || undefined, month: month || undefined, status: status || undefined, limit: PAGE, offset: page * PAGE })
      .then((d) => live && setData(d))
      .catch(() => live && setData({ total: 0, transactions: [] }))
      .finally(() => live && setLoading(false));
    return () => {
      live = false;
    };
  }, [debounced, month, status, page, reloadKey]);

  const closeEditor = useCallback(() => setEditing(null), []);
  const pages = data ? Math.ceil(data.total / PAGE) : 0;

  return (
    <div className="mx-auto max-w-[1200px] px-4 py-6 md:px-6">
      <PageHeader
        eyebrow="Ledger / Transactions"
        title="Bank & card transactions"
        actions={
          <div className="flex gap-2">
            <Link to="/transactions/trash" className="rounded-lg border border-line px-3 py-2 text-sm text-ink-dim hover:border-signal hover:text-ink">
              🗑 Trash
            </Link>
            <Link to="/scan" className="rounded-lg border border-line px-3 py-2 text-sm text-ink-dim hover:border-signal hover:text-ink">
              📷 Add from photo
            </Link>
          </div>
        }
      />

      <Card className="mb-5" padding={14}>
        <div className="flex flex-wrap items-center gap-3">
          <input
            type="search"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Search name, description, note, item or amount…"
            className="min-w-[16rem] flex-1 rounded-lg border border-line bg-surface px-3 py-2 text-sm text-ink outline-none focus:border-signal"
          />
          <input
            type="month"
            value={month}
            onChange={(e) => {
              setMonth(e.target.value);
              setPage(0);
            }}
            className="rounded-lg border border-line bg-surface px-3 py-2 font-mono text-sm text-ink"
          />
          <Select
            value={status}
            onChange={(e) => {
              setStatus(e.target.value);
              setPage(0);
            }}
            className="!w-auto"
          >
            <option value="">All transactions</option>
            <option value="spending">Counted as spending</option>
            <option value="covered">Counted via Amazon/Walmart orders</option>
            <option value="transfer">Not spending (income, transfers)</option>
            <option value="ignored">Ignored in Rocket Money</option>
          </Select>
        </div>
      </Card>

      {!data && loading && <Spinner label="Loading transactions…" />}
      {data && (
        <Card padding={0} className={loading ? 'opacity-60' : ''}>
          <div className="flex items-center justify-between border-b border-line px-4 py-3 text-xs text-muted">
            <span>{data.total.toLocaleString()} transaction{data.total === 1 ? '' : 's'}</span>
            <span>Click one to rename it, add a note, list what it bought, or delete it.</span>
          </div>
          {data.transactions.length === 0 ? (
            <p className="px-4 py-8 text-center text-muted">No transactions match.</p>
          ) : (
            <ul className="divide-y divide-line">
              {data.transactions.map((t) => (
                <li key={t.id}>
                  <button
                    type="button"
                    onClick={() => setEditing(t.id)}
                    className="flex w-full flex-wrap items-start gap-x-3 gap-y-1 px-4 py-2.5 text-left transition-colors hover:bg-surface-dim"
                  >
                    <span className="w-24 shrink-0 pt-0.5 font-mono text-xs text-muted">{t.date}</span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm font-semibold text-ink">
                        {t.name}
                        {t.renamed && <span className="ml-2 text-xs font-normal text-muted">({t.rm_name})</span>}
                      </span>
                      <span className="block truncate text-xs text-muted">
                        {t.category}
                        {t.yearly && ' · Yearly'}
                        {t.items.length > 0 && ` · ${t.items.length} item${t.items.length === 1 ? '' : 's'}: ${t.items.map((i) => i.name).join(', ')}`}
                      </span>
                      {t.note && <span className="mt-0.5 block truncate text-xs italic text-ink-dim">“{t.note}”</span>}
                    </span>
                    <span className={`hidden w-40 shrink-0 pt-0.5 text-right text-xs sm:block ${STATUS_TONE[t.status]}`}>{t.status_label}</span>
                    <span className={`w-24 shrink-0 text-right font-mono text-sm font-semibold ${t.amount < 0 ? 'text-alert-green' : 'text-ink'}`}>
                      {usd(t.amount)}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
          {pages > 1 && (
            <div className="flex items-center justify-between border-t border-line px-4 py-3 text-sm">
              <button type="button" disabled={page === 0} onClick={() => setPage((p) => p - 1)} className="text-signal disabled:text-muted">
                ‹ Newer
              </button>
              <span className="text-xs text-muted">
                Page {page + 1} of {pages}
              </span>
              <button type="button" disabled={page >= pages - 1} onClick={() => setPage((p) => p + 1)} className="text-signal disabled:text-muted">
                Older ›
              </button>
            </div>
          )}
        </Card>
      )}

      <TransactionEditor txnId={editing} onClose={closeEditor} onSaved={() => setReloadKey((k) => k + 1)} />
    </div>
  );
};

export default Transactions;
