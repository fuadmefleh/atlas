import { Link } from 'react-router-dom';
import React, { useCallback, useEffect, useState } from 'react';
import axios from 'axios';
import { emptyTrash, fetchTrash, purgeTransaction, restoreTransaction, type TrashedTransaction } from '../api';
import PageHeader from '../components/ui/PageHeader';
import Card from '../components/ui/Card';
import Spinner from '../components/ui/Spinner';
import { useToast } from '../hooks/useToast';

const usd = (n: number) =>
  `${n < 0 ? '−' : ''}$${Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const errorText = (e: unknown) =>
  (axios.isAxiosError(e) && (e.response?.data as { detail?: string })?.detail) || (e instanceof Error ? e.message : String(e));
const when = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });

/** Recently deleted transactions: restore them, or remove them for good. Each is purged 30 days after deletion. */
const Trash: React.FC = () => {
  const { showToast } = useToast();
  const [data, setData] = useState<{ days: number; transactions: TrashedTransaction[] } | null>(null);
  const [busy, setBusy] = useState<number | 'all' | null>(null);

  const load = useCallback(() => {
    fetchTrash()
      .then(setData)
      .catch((e) => {
        showToast(`Couldn’t load the trash: ${errorText(e)}`, 'red');
        setData({ days: 30, transactions: [] });
      });
  }, [showToast]);
  useEffect(load, [load]);

  const act = async (id: number | 'all', fn: () => Promise<unknown>, done: string) => {
    setBusy(id);
    try {
      await fn();
      showToast(done, 'green');
      load();
    } catch (e) {
      showToast(errorText(e), 'red');
    } finally {
      setBusy(null);
    }
  };

  const items = data?.transactions ?? [];

  return (
    <div className="mx-auto max-w-[1200px] px-4 py-6 md:px-6">
      <PageHeader
        eyebrow="Ledger / Transactions"
        title="Recently deleted"
        actions={
          <div className="flex gap-2">
            {items.length > 0 && (
              <button
                type="button"
                disabled={busy !== null}
                onClick={() => {
                  if (!window.confirm(`Permanently delete all ${items.length} transaction${items.length === 1 ? '' : 's'} in the trash? This can’t be undone.`)) return;
                  act('all', emptyTrash, 'Trash emptied');
                }}
                className="rounded-lg border border-line px-3 py-2 text-sm text-alert-red hover:border-alert-red disabled:opacity-50"
              >
                Empty trash
              </button>
            )}
            <Link to="/transactions" className="rounded-lg border border-line px-3 py-2 text-sm text-ink-dim hover:border-signal hover:text-ink">
              ‹ Transactions
            </Link>
          </div>
        }
      />
      <p className="-mt-2 mb-5 max-w-3xl text-sm text-ink-dim">
        Deleted transactions stay here for {data?.days ?? 30} days, then they’re removed for good. Restoring one puts it back
        exactly as it was: name, note, items, and yearly setting. Deleted bank transactions aren’t re-added by a Rocket Money
        import, even after they leave the trash, unless you restore them.
      </p>

      {!data && <Spinner label="Loading trash…" />}
      {data && (
        <Card padding={0}>
          {items.length === 0 ? (
            <p className="px-4 py-10 text-center text-muted">The trash is empty.</p>
          ) : (
            <ul className="divide-y divide-line">
              {items.map((t) => (
                <li key={t.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2.5">
                  <span className="w-24 shrink-0 font-mono text-xs text-muted">{t.date}</span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-semibold text-ink">{t.name}</span>
                    <span className="block truncate text-xs text-muted">
                      {t.category || 'Uncategorized'}
                      {t.from_photo ? ' · added by you' : ' · from your bank'}
                      {t.item_count > 0 && ` · ${t.item_count} item${t.item_count === 1 ? '' : 's'}`}
                      {` · deleted ${when(t.deleted)}`}
                    </span>
                  </span>
                  <span className={`w-36 shrink-0 text-right text-xs ${t.days_left <= 3 ? 'text-alert-amber' : 'text-muted'}`}>
                    {t.days_left === 0 ? 'Removed within a day' : `${t.days_left} day${t.days_left === 1 ? '' : 's'} left`}
                  </span>
                  <span className={`w-24 shrink-0 text-right font-mono text-sm font-semibold ${t.amount < 0 ? 'text-alert-green' : 'text-ink'}`}>
                    {usd(t.amount)}
                  </span>
                  <span className="flex shrink-0 gap-1">
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={() => act(t.id, () => restoreTransaction(t.id), `Restored ${t.name}`)}
                      className="rounded-md px-2 py-1 text-xs font-semibold text-signal hover:bg-signal/10 disabled:opacity-50"
                    >
                      Restore
                    </button>
                    <button
                      type="button"
                      disabled={busy !== null}
                      onClick={() => {
                        if (!window.confirm(`Permanently delete ${t.name} (${usd(t.amount)})? This can’t be undone.`)) return;
                        act(t.id, () => purgeTransaction(t.id), 'Deleted for good');
                      }}
                      className="rounded-md px-2 py-1 text-xs text-muted hover:bg-alert-red/10 hover:text-alert-red disabled:opacity-50"
                    >
                      Delete forever
                    </button>
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Card>
      )}
    </div>
  );
};

export default Trash;
