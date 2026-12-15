import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import axios from 'axios';
import { commitScan, pollScan, startScan, type ScanCommitTxn, type ScanResult } from '../api';
import PageHeader from '../components/ui/PageHeader';
import Card from '../components/ui/Card';
import { useToast } from '../hooks/useToast';

const usd = (n: number) => `${n < 0 ? '−' : ''}$${Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const errorText = (e: unknown) =>
  (axios.isAxiosError(e) && (e.response?.data as { detail?: string })?.detail) || (e instanceof Error ? e.message : String(e));
const num = (s: string) => {
  const v = Number(String(s).replace(/[$,\s]/g, ''));
  return Number.isFinite(v) ? v : NaN;
};

/** Shrink big phone photos before upload (also turns iPhone HEIC into JPEG where the browser can decode it). */
async function shrink(file: File): Promise<Blob> {
  try {
    const bmp = await createImageBitmap(file, { imageOrientation: 'from-image' });
    const scale = Math.min(1, 2400 / Math.max(bmp.width, bmp.height));
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(bmp.width * scale);
    canvas.height = Math.round(bmp.height * scale);
    canvas.getContext('2d')!.drawImage(bmp, 0, 0, canvas.width, canvas.height);
    return await new Promise<Blob>((res, rej) => canvas.toBlob((b) => (b ? res(b) : rej(new Error('encode'))), 'image/jpeg', 0.9));
  } catch {
    return file; // let the server try
  }
}

interface ItemRow {
  key: number;
  name: string;
  qty: string;
  amount: string;
  category: string;
}
interface Draft {
  key: number;
  action: string; // 'new' | 'skip' | `attach:${id}`
  date: string;
  dateRead: boolean;
  merchant: string;
  amount: string;
  category: string;
  note: string;
  items: ItemRow[];
  matches: ScanResult['transactions'][number]['matches'];
}
let nextKey = 1;

const inputCls = 'rounded-md border border-line bg-surface px-2 py-1.5 text-sm text-ink outline-none focus:border-signal';

const ScanReceipt: React.FC = () => {
  const { showToast } = useToast();
  const fileRef = useRef<HTMLInputElement>(null);
  const [preview, setPreview] = useState<string | null>(null);
  const [phase, setPhase] = useState<'idle' | 'reading' | 'review' | 'saved'>('idle');
  const [seconds, setSeconds] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ScanResult | null>(null);
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState<{ added: number; attached: number } | null>(null);
  const [dragging, setDragging] = useState(false);

  useEffect(() => () => {
    if (preview) URL.revokeObjectURL(preview);
  }, [preview]);

  const read = async (file: File) => {
    setError(null);
    setResult(null);
    setDrafts([]);
    setSaved(null);
    setPreview(URL.createObjectURL(file));
    setPhase('reading');
    setSeconds(0);
    try {
      const blob = await shrink(file);
      const job = await startScan(blob, file.name.replace(/\.[^.]+$/, '') + '.jpg');
      for (;;) {
        await new Promise((r) => setTimeout(r, 1500));
        const s = await pollScan(job);
        setSeconds(s.seconds);
        if (s.status === 'error') throw new Error(s.error || 'Reading failed');
        if (s.status === 'done' && s.result) {
          setResult(s.result);
          setDrafts(
            s.result.transactions.map((t) => {
              const best = t.matches[0];
              // A charge you already have: a receipt adds its items to it; a statement row is just a duplicate.
              const action = best ? (t.items.length || t.note ? `attach:${best.id}` : 'skip') : 'new';
              return {
                key: nextKey++,
                action,
                date: t.date,
                dateRead: t.date_read,
                merchant: t.merchant,
                amount: t.amount.toFixed(2),
                category: t.category ?? '',
                note: t.note,
                matches: t.matches,
                items: t.items.map((i) => ({ key: nextKey++, name: i.name, qty: String(i.qty), amount: i.amount.toFixed(2), category: i.category ?? '' })),
              };
            }),
          );
          setPhase('review');
          return;
        }
      }
    } catch (e) {
      setError(errorText(e));
      setPhase('idle');
    }
  };

  // Paste a screenshot/image from the clipboard (Ctrl/Cmd+V) while waiting for one.
  useEffect(() => {
    if (phase !== 'idle') return;
    const onPaste = (e: ClipboardEvent) => {
      const t = e.target as HTMLElement | null;
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
      const item = Array.from(e.clipboardData?.items ?? []).find((i) => i.kind === 'file' && i.type.startsWith('image/'));
      const blob = item?.getAsFile();
      if (!blob) return;
      e.preventDefault();
      const ext = (blob.type.split('/')[1] || 'png').replace('jpeg', 'jpg');
      read(new File([blob], `pasted-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')}.${ext}`, { type: blob.type }));
    };
    window.addEventListener('paste', onPaste);
    return () => window.removeEventListener('paste', onPaste);
  }, [phase]);

  const setDraft = (key: number, patch: Partial<Draft>) => setDrafts((ds) => ds.map((d) => (d.key === key ? { ...d, ...patch } : d)));
  const setItem = (dk: number, ik: number, patch: Partial<ItemRow>) =>
    setDrafts((ds) => ds.map((d) => (d.key === dk ? { ...d, items: d.items.map((i) => (i.key === ik ? { ...i, ...patch } : i)) } : d)));

  const toSave = drafts.filter((d) => d.action !== 'skip');
  const problems = useMemo(
    () =>
      drafts
        .filter((d) => d.action === 'new')
        .filter((d) => !d.merchant.trim() || !/^\d{4}-\d{2}-\d{2}$/.test(d.date) || Number.isNaN(num(d.amount)))
        .map((d) => d.merchant || 'a transaction'),
    [drafts],
  );

  const save = async () => {
    if (!result) return;
    setSaving(true);
    try {
      const txns: ScanCommitTxn[] = drafts.map((d) => {
        const items = d.items
          .filter((i) => i.name.trim() && !Number.isNaN(num(i.amount)))
          .map((i) => ({ name: i.name.trim(), qty: num(i.qty) > 0 ? num(i.qty) : 1, amount: Math.round(num(i.amount) * 100) / 100, category: i.category.trim() || null }));
        if (d.action === 'skip') return { action: 'skip' };
        if (d.action.startsWith('attach:')) return { action: 'attach', txn_id: Number(d.action.slice(7)), note: d.note.trim(), items };
        return { action: 'new', date: d.date, merchant: d.merchant.trim(), amount: Math.round(num(d.amount) * 100) / 100, category: d.category.trim() || null, note: d.note.trim(), items };
      });
      const r = await commitScan(result.receipt, txns);
      setSaved({ added: r.added.length, attached: r.attached.length });
      setPhase('saved');
      showToast(`Saved: ${r.added.length} added, ${r.attached.length} updated`, 'green');
    } catch (e) {
      showToast(`Couldn’t save: ${errorText(e)}`, 'red');
    } finally {
      setSaving(false);
    }
  };

  const reset = () => {
    setPhase('idle');
    setResult(null);
    setDrafts([]);
    setSaved(null);
    setPreview(null);
    if (fileRef.current) fileRef.current.value = '';
  };

  return (
    <div className="mx-auto max-w-[1200px] px-4 py-6 md:px-6">
      <PageHeader eyebrow="Ledger / Records" title="Add from a photo" />
      <p className="-mt-2 mb-5 max-w-3xl text-sm text-ink-dim">
        Upload a receipt, or a screenshot of a bank or card statement. The AI on your GPU box reads it, and you check what it found before anything is saved.
        If you already have a matching charge (same amount, within 5 days), the receipt’s items and photo are added to it instead of creating a duplicate.
      </p>

      <input
        ref={fileRef}
        type="file"
        accept="image/*"
        className="hidden"
        onChange={(e) => {
          const f = e.target.files?.[0];
          if (f) read(f);
        }}
      />

      {phase === 'idle' && (
        <div
          onDragOver={(e) => {
            e.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDragging(false);
            const f = e.dataTransfer.files?.[0];
            if (f) read(f);
          }}
          onClick={() => fileRef.current?.click()}
          className={`flex cursor-pointer flex-col items-center justify-center gap-2 rounded-2xl border-2 border-dashed px-6 py-16 text-center transition-colors ${dragging ? 'border-signal bg-signal/5' : 'border-line hover:border-signal'}`}
        >
          <div className="text-4xl">🧾</div>
          <div className="font-semibold text-ink">Choose a photo, drop it here, or paste it</div>
          <div className="text-xs text-muted">Copy a screenshot and press <kbd className="rounded border border-line px-1 font-mono">Ctrl</kbd>/<kbd className="rounded border border-line px-1 font-mono">⌘</kbd>+<kbd className="rounded border border-line px-1 font-mono">V</kbd> anywhere on this page</div>
          <div className="text-sm text-muted">Receipts, invoices, or statement screenshots · JPG, PNG, HEIC</div>
          {error && <div className="mt-3 max-w-xl rounded-lg bg-alert-red/10 px-3 py-2 text-sm text-alert-red">{error}</div>}
        </div>
      )}

      {phase !== 'idle' && (
        <div className="grid gap-5 lg:grid-cols-[minmax(0,360px)_1fr]">
          <div>
            {preview && <img src={preview} alt="Uploaded" className="max-h-[75vh] w-full rounded-xl border border-line object-contain" />}
            <button type="button" onClick={reset} disabled={phase === 'reading' || saving} className="mt-3 rounded-lg border border-line px-3 py-2 text-sm text-ink-dim hover:text-ink disabled:opacity-50">
              {phase === 'saved' ? 'Add another photo' : 'Start over'}
            </button>
          </div>

          <div>
            {phase === 'reading' && (
              <Card>
                <div className="flex items-center gap-3">
                  <div className="h-5 w-5 animate-spin rounded-full border-2 border-signal border-t-transparent" />
                  <div>
                    <div className="font-semibold text-ink">Reading the image… {seconds > 0 && <span className="font-mono text-sm text-muted">{seconds}s</span>}</div>
                    <div className="text-sm text-muted">Usually 5–30 seconds; long statements take longer.</div>
                  </div>
                </div>
              </Card>
            )}

            {phase === 'saved' && saved && (
              <Card>
                <div className="text-lg font-semibold text-ink">Saved ✓</div>
                <p className="mt-1 text-sm text-ink-dim">
                  {saved.added} new transaction{saved.added === 1 ? '' : 's'} added, {saved.attached} existing one{saved.attached === 1 ? '' : 's'} updated with the receipt.
                  A later Rocket Money import fills in the new ones instead of adding them twice.
                </p>
                <Link to="/transactions" className="mt-3 inline-block text-sm text-signal hover:underline">
                  See them in Transactions →
                </Link>
              </Card>
            )}

            {phase === 'review' && result && (
              <>
                {drafts.length === 0 ? (
                  <Card>
                    <div className="font-semibold text-ink">No transactions found in that image.</div>
                    <p className="mt-1 text-sm text-muted">Try a sharper photo with the whole receipt in frame.</p>
                  </Card>
                ) : (
                  <div className="flex flex-col gap-4">
                    <div className="text-sm text-muted">
                      Found {drafts.length} transaction{drafts.length === 1 ? '' : 's'} on this {result.kind === 'statement' ? 'statement' : result.kind === 'receipt' ? 'receipt' : 'image'}. Check them, then save.
                    </div>
                    {drafts.map((d) => {
                      const amt = num(d.amount);
                      const itemsTotal = d.items.reduce((s, i) => s + (Number.isNaN(num(i.amount)) ? 0 : num(i.amount)), 0);
                      const attachTo = d.action.startsWith('attach:') ? d.matches.find((m) => `attach:${m.id}` === d.action) : null;
                      return (
                        <Card key={d.key} className={d.action === 'skip' ? 'opacity-60' : ''}>
                          <div className="mb-3 flex flex-wrap items-center gap-2">
                            <select value={d.action} onChange={(e) => setDraft(d.key, { action: e.target.value })} className={`${inputCls} font-semibold`} aria-label="What to do with this transaction">
                              <option value="new">Add as a new transaction</option>
                              {d.matches.map((m) => (
                                <option key={m.id} value={`attach:${m.id}`}>
                                  Add to {m.name} · {m.date} · {usd(m.amount)}
                                  {m.from_photo ? ' (added from a photo)' : ''}
                                </option>
                              ))}
                              <option value="skip">Skip</option>
                            </select>
                            {d.matches.length > 0 && d.action === 'new' && (
                              <span className="rounded bg-alert-amber/15 px-2 py-1 text-xs text-alert-amber">
                                You already have {d.matches.length === 1 ? 'a charge' : `${d.matches.length} charges`} for {usd(d.matches[0].amount)} around then. Adding a new one may count it twice.
                              </span>
                            )}
                          </div>

                          {attachTo ? (
                            <p className="mb-3 text-sm text-ink-dim">
                              The items{d.note ? ', note' : ''} and photo go on your existing <b>{attachTo.name}</b> charge ({attachTo.date}, {attachTo.account}).
                              {attachTo.items > 0 && <span className="text-alert-amber"> Its {attachTo.items} current item{attachTo.items === 1 ? '' : 's'} will be replaced.</span>}
                            </p>
                          ) : (
                            d.action === 'new' && (
                              <div className="mb-3 grid grid-cols-2 gap-2 md:grid-cols-[140px_1fr_120px_180px]">
                                <label className="flex flex-col gap-1 text-[11px] text-muted">
                                  Date{!d.dateRead && <span className="text-alert-amber"> (not on the image)</span>}
                                  <input type="date" value={d.date} onChange={(e) => setDraft(d.key, { date: e.target.value })} className={inputCls} />
                                </label>
                                <label className="flex flex-col gap-1 text-[11px] text-muted">
                                  Merchant
                                  <input value={d.merchant} onChange={(e) => setDraft(d.key, { merchant: e.target.value })} className={inputCls} />
                                </label>
                                <label className="flex flex-col gap-1 text-[11px] text-muted">
                                  Amount
                                  <input value={d.amount} inputMode="decimal" onChange={(e) => setDraft(d.key, { amount: e.target.value })} className={`${inputCls} text-right font-mono`} />
                                </label>
                                <label className="flex flex-col gap-1 text-[11px] text-muted">
                                  Category
                                  <input value={d.category} list="scan-cats" onChange={(e) => setDraft(d.key, { category: e.target.value })} className={inputCls} />
                                </label>
                              </div>
                            )
                          )}

                          {d.action !== 'skip' && (
                            <>
                              <input
                                value={d.note}
                                onChange={(e) => setDraft(d.key, { note: e.target.value })}
                                placeholder="Note (optional)"
                                className={`${inputCls} mb-3 w-full text-xs italic`}
                              />
                              {d.items.length > 0 && (
                                <div className="overflow-x-auto">
                                  <table className="w-full text-sm">
                                    <thead>
                                      <tr className="text-left font-mono text-[10px] uppercase tracking-wider text-muted">
                                        <th className="py-1 pr-2">Item</th>
                                        <th className="w-16 py-1 pr-2">Qty</th>
                                        <th className="w-24 py-1 pr-2">Amount</th>
                                        <th className="w-40 py-1 pr-2">Category</th>
                                        <th className="w-6" />
                                      </tr>
                                    </thead>
                                    <tbody>
                                      {d.items.map((i) => (
                                        <tr key={i.key}>
                                          <td className="py-0.5 pr-2"><input value={i.name} onChange={(e) => setItem(d.key, i.key, { name: e.target.value })} className={`${inputCls} w-full py-1`} /></td>
                                          <td className="py-0.5 pr-2"><input value={i.qty} onChange={(e) => setItem(d.key, i.key, { qty: e.target.value })} className={`${inputCls} w-full py-1 text-right`} /></td>
                                          <td className="py-0.5 pr-2"><input value={i.amount} onChange={(e) => setItem(d.key, i.key, { amount: e.target.value })} className={`${inputCls} w-full py-1 text-right font-mono`} /></td>
                                          <td className="py-0.5 pr-2"><input value={i.category} list="scan-cats" placeholder={d.category} onChange={(e) => setItem(d.key, i.key, { category: e.target.value })} className={`${inputCls} w-full py-1`} /></td>
                                          <td className="py-0.5 text-right">
                                            <button type="button" onClick={() => setDraft(d.key, { items: d.items.filter((x) => x.key !== i.key) })} className="text-muted hover:text-alert-red" aria-label={`Remove ${i.name}`}>×</button>
                                          </td>
                                        </tr>
                                      ))}
                                    </tbody>
                                  </table>
                                </div>
                              )}
                              <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-xs text-muted">
                                <button
                                  type="button"
                                  onClick={() => setDraft(d.key, { items: [...d.items, { key: nextKey++, name: '', qty: '1', amount: '', category: '' }] })}
                                  className="text-signal hover:underline"
                                >
                                  + Add item
                                </button>
                                {d.items.length > 0 && !Number.isNaN(amt) && (
                                  <span>
                                    Items {usd(itemsTotal)} of {usd(attachTo ? attachTo.amount : amt)}
                                    {Math.abs((attachTo ? attachTo.amount : amt) - itemsTotal) >= 0.01 &&
                                      ` · ${usd((attachTo ? attachTo.amount : amt) - itemsTotal)} counted as tax & fees`}
                                  </span>
                                )}
                              </div>
                            </>
                          )}
                        </Card>
                      );
                    })}
                    <datalist id="scan-cats">
                      {result.categories.map((c) => (
                        <option key={c} value={c} />
                      ))}
                    </datalist>
                    <div className="sticky bottom-20 flex flex-wrap items-center justify-end gap-3 rounded-xl border border-line bg-surface/95 px-4 py-3 backdrop-blur md:bottom-4">
                      {problems.length > 0 && <span className="text-xs text-alert-red">Check the date, merchant and amount of {problems.join(', ')}.</span>}
                      <span className="text-sm text-muted">
                        {toSave.length} to save · {drafts.length - toSave.length} skipped
                      </span>
                      <button type="button" disabled={saving || toSave.length === 0 || problems.length > 0} onClick={save} className="rounded-lg bg-signal px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">
                        {saving ? 'Saving…' : 'Save'}
                      </button>
                    </div>
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
};

export default ScanReceipt;
