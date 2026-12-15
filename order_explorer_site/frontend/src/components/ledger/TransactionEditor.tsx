import React, { useEffect, useMemo, useState } from 'react';
import axios from 'axios';
import {
  deleteTransaction,
  fetchAllCategories,
  fetchTransaction,
  saveTransactionItems,
  updateTransaction,
  type Transaction,
  type TransactionItem,
  receiptUrl,
} from '../../api';
import Spinner from '../ui/Spinner';
import { useToast } from '../../hooks/useToast';

const usd = (n: number) =>
  `${n < 0 ? '−' : ''}$${Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

// Editable rows keep amounts as text so a half-typed "12." isn't fought over.
interface Row {
  key: number;
  name: string;
  qty: string;
  amount: string;
  category: string;
  note: string;
}

let nextKey = 1;
const toRow = (i: TransactionItem): Row => ({
  key: nextKey++,
  name: i.name,
  qty: String(i.qty ?? 1),
  amount: i.amount.toFixed(2),
  category: i.category ?? '',
  note: i.note ?? '',
});
const num = (s: string) => {
  const v = Number(s.replace(/[$,\s]/g, ''));
  return Number.isFinite(v) ? v : NaN;
};

const errorText = (e: unknown) =>
  (axios.isAxiosError(e) && (e.response?.data as { detail?: string })?.detail) || (e instanceof Error ? e.message : String(e));

/**
 * Edit one Rocket Money transaction: your own name for it, a note, and the
 * items it bought (each with its own category and an editable name).
 */
const TransactionEditor: React.FC<{ txnId: number | null; onClose: () => void; onSaved?: () => void }> = ({
  txnId,
  onClose,
  onSaved,
}) => {
  const { showToast } = useToast();
  const [txn, setTxn] = useState<Transaction | null>(null);
  const [name, setName] = useState('');
  const [note, setNote] = useState('');
  const [rows, setRows] = useState<Row[]>([]);
  const [categories, setCategories] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (txnId === null) return;
    setTxn(null);
    setError(null);
    fetchTransaction(txnId)
      .then((t) => {
        setTxn(t);
        setName(t.renamed ? t.name : '');
        setNote(t.note ?? '');
        setRows(t.items.map(toRow));
      })
      .catch((e) => setError(errorText(e)));
    fetchAllCategories().then(setCategories).catch(() => {});
  }, [txnId]);

  useEffect(() => {
    if (txnId === null) return;
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [txnId, onClose]);

  const itemsTotal = useMemo(() => rows.reduce((s, r) => s + (Number.isNaN(num(r.amount)) ? 0 : num(r.amount)), 0), [rows]);
  const left = txn ? Math.round((txn.amount - itemsTotal) * 100) / 100 : 0;
  const rowProblem = rows.find((r) => !r.name.trim() || Number.isNaN(num(r.amount)) || !(num(r.qty) > 0));

  const setRow = (key: number, patch: Partial<Row>) => setRows((rs) => rs.map((r) => (r.key === key ? { ...r, ...patch } : r)));
  const addRow = () =>
    setRows((rs) => [
      ...rs,
      { key: nextKey++, name: '', qty: '1', amount: rs.length === 0 && txn ? txn.amount.toFixed(2) : left > 0 ? left.toFixed(2) : '', category: txn?.category ?? '', note: '' },
    ]);

  const save = async () => {
    if (!txn) return;
    if (rowProblem) {
      setError(`Each item needs a name, an amount and a quantity above 0${rowProblem.name ? ` (check “${rowProblem.name}”)` : ''}.`);
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const wantName = name.trim();
      const nameChanged = wantName !== (txn.renamed ? txn.name : '');
      const noteChanged = note.trim() !== (txn.note ?? '');
      if (nameChanged || noteChanged) {
        await updateTransaction(txn.id, {
          ...(nameChanged ? { name: wantName } : {}),
          ...(noteChanged ? { note: note.trim() } : {}),
        });
      }
      const items: TransactionItem[] = rows.map((r) => ({
        name: r.name.trim(),
        qty: num(r.qty),
        amount: Math.round(num(r.amount) * 100) / 100,
        category: r.category.trim() || null,
        note: r.note.trim() || null,
      }));
      const before = JSON.stringify(txn.items.map((i) => [i.name, i.qty, i.amount, i.category ?? null, i.note ?? null]));
      const after = JSON.stringify(items.map((i) => [i.name, i.qty, i.amount, i.category, i.note]));
      if (before !== after) await saveTransactionItems(txn.id, items);
      showToast('Transaction saved', 'green');
      onSaved?.();
      onClose();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setSaving(false);
    }
  };

  const remove = async () => {
    if (!txn) return;
    const msg = txn.from_photo
      ? `Move ${txn.name} (${usd(txn.amount)}) to the trash?\n\nYou can restore it from the trash for 30 days.`
      : `Move ${txn.name} (${usd(txn.amount)}, ${txn.date}) to the trash?\n\nYou can restore it from the trash for 30 days. It came from your bank via Rocket Money; re-importing won't bring it back unless you restore it.`;
    if (!window.confirm(msg)) return;
    setSaving(true);
    try {
      await deleteTransaction(txn.id);
      showToast('Moved to trash · restore it from Transactions → Trash', 'green');
      onSaved?.();
      onClose();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setSaving(false);
    }
  };

  if (txnId === null) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto p-4 sm:items-center">
      <div className="fixed inset-0 bg-ink/40" onClick={onClose} />
      <div role="dialog" aria-modal="true" aria-label="Edit transaction" className="relative z-10 my-8 w-full max-w-2xl rounded-2xl border border-line bg-surface p-5 shadow-xl">
        {!txn ? (
          error ? <p className="text-alert-red">{error}</p> : <Spinner label="Loading…" />
        ) : (
          <>
            <div className="mb-4 flex items-start justify-between gap-3">
              <div className="min-w-0">
                <div className="font-mono text-[11px] uppercase tracking-wider text-muted">
                  {txn.date} · {txn.account ?? txn.institution ?? 'Rocket Money'}
                </div>
                <h2 className="mt-1 truncate font-display text-lg font-semibold text-ink">{name.trim() || txn.rm_name}</h2>
                <div className="mt-0.5 truncate text-xs text-muted" title={txn.description ?? ''}>{txn.description}</div>
                {txn.receipt && (
                  <button
                    type="button"
                    onClick={async () => {
                      const w = window.open('', '_blank');
                      try {
                        const url = await receiptUrl(txn.receipt!);
                        if (w) w.location.href = url;
                      } catch {
                        w?.close();
                        showToast('Couldn’t load the receipt photo', 'red');
                      }
                    }}
                    className="mt-1 text-xs text-signal hover:underline"
                  >
                    📷 View receipt photo
                  </button>
                )}
              </div>
              <div className="text-right">
                <div className="font-mono text-xl font-bold text-alert-amber">{usd(txn.amount)}</div>
                <div className="text-xs text-muted">{txn.category} · {txn.status_label}{txn.yearly ? ' · Yearly' : ''}</div>
              </div>
            </div>

            <label className="mb-3 block">
              <span className="mb-1 block font-mono text-[11px] uppercase tracking-wider text-muted">Name</span>
              <div className="flex gap-2">
                <input
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder={txn.rm_name}
                  className="w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm text-ink outline-none focus:border-signal"
                />
                {name && (
                  <button type="button" onClick={() => setName('')} className="whitespace-nowrap text-xs text-muted hover:text-ink" title="Use Rocket Money's name">
                    Reset
                  </button>
                )}
              </div>
              <span className="mt-1 block text-xs text-muted">Leave empty to use Rocket Money’s name (“{txn.rm_name}”). Re-imports won’t change your name.</span>
            </label>

            <label className="mb-4 block">
              <span className="mb-1 block font-mono text-[11px] uppercase tracking-wider text-muted">Note</span>
              <textarea
                value={note}
                onChange={(e) => setNote(e.target.value)}
                rows={2}
                placeholder="Anything worth remembering about this charge"
                className="w-full rounded-lg border border-line bg-surface px-3 py-2 text-sm text-ink outline-none focus:border-signal"
              />
              {txn.rm_note && <span className="mt-1 block text-xs text-muted">Rocket Money note: {txn.rm_note}</span>}
            </label>

            <div className="mb-1.5 flex items-center justify-between">
              <span className="font-mono text-[11px] uppercase tracking-wider text-muted">Items</span>
              <button type="button" onClick={addRow} className="text-sm font-semibold text-signal hover:underline">
                + Add item
              </button>
            </div>
            {rows.length === 0 ? (
              <p className="mb-4 rounded-lg bg-surface-dim px-3 py-3 text-sm text-muted">
                No items. Add what this charge bought and each item can have its own category; whatever’s left of the charge counts as tax &amp; fees.
              </p>
            ) : (
              <div className="mb-2 overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="text-left font-mono text-[10px] uppercase tracking-wider text-muted">
                      <th className="py-1 pr-2">Item</th>
                      <th className="w-16 py-1 pr-2">Qty</th>
                      <th className="w-28 py-1 pr-2">Amount</th>
                      <th className="w-40 py-1 pr-2">Category</th>
                      <th className="w-6" />
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((r) => (
                      <tr key={r.key}>
                        <td className="py-1 pr-2">
                          <input
                            value={r.name}
                            onChange={(e) => setRow(r.key, { name: e.target.value })}
                            placeholder="Item name"
                            className="w-full rounded-md border border-line bg-surface px-2 py-1.5 text-sm text-ink outline-none focus:border-signal"
                          />
                          <input
                            value={r.note}
                            onChange={(e) => setRow(r.key, { note: e.target.value })}
                            placeholder="Note (optional)"
                            aria-label={`Note for ${r.name || 'item'}`}
                            className="mt-1 w-full rounded-md border border-line bg-surface px-2 py-1 text-xs italic text-ink-dim outline-none focus:border-signal"
                          />
                        </td>
                        <td className="py-1 pr-2">
                          <input
                            value={r.qty}
                            onChange={(e) => setRow(r.key, { qty: e.target.value })}
                            inputMode="decimal"
                            className={`w-full rounded-md border bg-surface px-2 py-1.5 text-right text-sm text-ink outline-none focus:border-signal ${num(r.qty) > 0 ? 'border-line' : 'border-alert-red'}`}
                          />
                        </td>
                        <td className="py-1 pr-2">
                          <input
                            value={r.amount}
                            onChange={(e) => setRow(r.key, { amount: e.target.value })}
                            inputMode="decimal"
                            placeholder="0.00"
                            className={`w-full rounded-md border bg-surface px-2 py-1.5 text-right font-mono text-sm text-ink outline-none focus:border-signal ${r.amount === '' || !Number.isNaN(num(r.amount)) ? 'border-line' : 'border-alert-red'}`}
                          />
                        </td>
                        <td className="py-1 pr-2">
                          <input
                            value={r.category}
                            onChange={(e) => setRow(r.key, { category: e.target.value })}
                            list="txn-editor-categories"
                            placeholder={txn.category}
                            className="w-full rounded-md border border-line bg-surface px-2 py-1.5 text-sm text-ink outline-none focus:border-signal"
                          />
                        </td>
                        <td className="py-1 text-right">
                          <button type="button" onClick={() => setRows((rs) => rs.filter((x) => x.key !== r.key))} className="text-muted hover:text-alert-red" aria-label={`Remove ${r.name || 'item'}`}>
                            ×
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <datalist id="txn-editor-categories">
                  {categories.map((c) => (
                    <option key={c} value={c} />
                  ))}
                </datalist>
              </div>
            )}
            {rows.length > 0 && (
              <p className="mb-4 text-xs text-muted">
                Items {usd(itemsTotal)} of {usd(txn.amount)} ·{' '}
                {Math.abs(left) < 0.005 ? (
                  <span className="text-alert-green">adds up exactly</span>
                ) : left > 0 ? (
                  <span>{usd(left)} left counts as tax &amp; fees</span>
                ) : (
                  <span className="text-alert-amber">{usd(-left)} more than the charge: shown as a discount so the total still matches</span>
                )}
              </p>
            )}

            {error && <p className="mb-3 text-sm text-alert-red">{error}</p>}
            <div className="flex items-center justify-end gap-2">
              <button type="button" onClick={remove} disabled={saving} className="mr-auto h-10 rounded-lg px-3 text-sm font-semibold text-alert-red hover:bg-alert-red/10 disabled:opacity-55">
                Delete
              </button>
              <button type="button" onClick={onClose} className="h-10 rounded-lg border border-line px-4 text-sm font-semibold text-ink">
                Cancel
              </button>
              <button type="button" onClick={save} disabled={saving} className="h-10 rounded-lg bg-alert-amber px-4 text-sm font-bold text-white disabled:opacity-55">
                {saving ? 'Saving…' : 'Save'}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );
};

export default TransactionEditor;
