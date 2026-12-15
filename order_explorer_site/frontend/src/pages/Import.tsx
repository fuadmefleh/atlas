import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import axios from 'axios';
import {
  uploadOrderFile,
  type ColumnMapping,
  type GenericField,
  type ImportResult,
  type ImportSource,
} from '../api';
import PageHeader from '../components/ui/PageHeader';
import Card from '../components/ui/Card';
import Badge from '../components/ui/Badge';
import Spinner from '../components/ui/Spinner';
import Select from '../components/ui/form/Select';
import Input from '../components/ui/form/Input';
import { useToast } from '../hooks/useToast';

const SOURCES: { id: ImportSource; label: string; accept: string; hint: string }[] = [
  {
    id: 'amazon',
    label: 'Amazon',
    accept: '.csv,.pdf',
    hint: 'The order-history .csv export, or one order’s invoice .pdf.',
  },
  {
    id: 'walmart',
    label: 'Walmart',
    accept: '.xlsx,.html,.htm,.pdf',
    hint: 'The orders .xlsx export, the Orders & Invoices .html page, or one order’s .pdf.',
  },
  {
    id: 'rocketmoney',
    label: 'Rocket Money',
    accept: '.csv',
    hint: 'Transactions → Export (.csv). Re-importing or overlapping exports never adds a transaction twice.',
  },
  {
    id: 'generic',
    label: 'Other store',
    accept: '.csv,.tsv,.txt,.xlsx',
    hint: 'Any .csv or .xlsx with one row per item. You’ll match its columns after uploading.',
  },
];

const FIELD_LABELS: { field: GenericField; label: string; required?: boolean; help?: string }[] = [
  { field: 'date', label: 'Date', required: true },
  { field: 'item', label: 'Item name', required: true },
  { field: 'total', label: 'Line total', help: 'Price × quantity' },
  { field: 'unit_price', label: 'Unit price', help: 'Used if there’s no line total' },
  { field: 'quantity', label: 'Quantity' },
  { field: 'vendor', label: 'Store', help: 'Or type the store name below' },
  { field: 'order_id', label: 'Order / receipt #', help: 'Groups rows into orders; otherwise one order per store per day' },
  { field: 'category', label: 'Category', help: 'Otherwise guessed from the item name' },
];

const money = (n: number) =>
  n.toLocaleString(undefined, { style: 'currency', currency: 'USD' });

const errorText = (err: unknown) => {
  if (axios.isAxiosError(err)) {
    const detail = err.response?.data?.detail;
    if (typeof detail === 'string') return detail;
    if (err.response?.status === 413) return 'That file is too large.';
  }
  return 'Something went wrong reading that file.';
};

const tabClass = (active: boolean) =>
  `h-10 rounded-lg border px-4 text-sm font-semibold transition-colors ${
    active ? 'border-alert-amber bg-alert-amber text-white' : 'border-line bg-transparent text-ink hover:bg-surface-dim'
  }`;

const Stat: React.FC<{ label: string; value: React.ReactNode; tone?: string }> = ({ label, value, tone }) => (
  <div className="rounded-lg bg-surface-dim px-4 py-3">
    <div className="font-mono text-[11px] uppercase tracking-wider text-muted">{label}</div>
    <div className={`mt-1 text-lg font-semibold ${tone ?? 'text-ink'}`}>{value}</div>
  </div>
);

const Import: React.FC = () => {
  const { showToast } = useToast();
  const [source, setSource] = useState<ImportSource>('amazon');
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<ImportResult | null>(null);
  const [done, setDone] = useState<ImportResult | null>(null);
  const [mapping, setMapping] = useState<ColumnMapping | null>(null);
  const [vendor, setVendor] = useState('');
  const [busy, setBusy] = useState<'preview' | 'commit' | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [openOrder, setOpenOrder] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const requestId = useRef(0);

  const sourceInfo = SOURCES.find((s) => s.id === source)!;

  const reset = () => {
    setFile(null);
    setPreview(null);
    setMapping(null);
    setVendor('');
    setError(null);
    setOpenOrder(null);
    if (inputRef.current) inputRef.current.value = '';
  };

  const runPreview = useCallback(
    async (f: File, src: ImportSource, map: ColumnMapping | null, store: string) => {
      const id = ++requestId.current;
      setBusy('preview');
      setError(null);
      try {
        const result = await uploadOrderFile('preview', src, f, { mapping: map, vendor: store });
        if (id !== requestId.current) return;
        setPreview(result);
        if (src === 'generic' && !map && result.mapping) setMapping(result.mapping);
      } catch (err) {
        if (id !== requestId.current) return;
        setPreview(null);
        setError(errorText(err));
      } finally {
        if (id === requestId.current) setBusy(null);
      }
    },
    [],
  );

  // Re-preview when the user changes the column mapping or store name (debounced for typing).
  useEffect(() => {
    if (source !== 'generic' || !file || !mapping) return;
    const t = setTimeout(() => runPreview(file, source, mapping, vendor), 350);
    return () => clearTimeout(t);
  }, [mapping, vendor]); // eslint-disable-line react-hooks/exhaustive-deps

  const chooseFile = (f: File | undefined | null) => {
    if (!f) return;
    setDone(null);
    setFile(f);
    setMapping(null);
    setOpenOrder(null);
    runPreview(f, source, null, vendor);
  };

  const switchSource = (s: ImportSource) => {
    if (s === source) return;
    requestId.current++;
    setBusy(null);
    setSource(s);
    setDone(null);
    reset();
  };

  const commit = async () => {
    if (!file || !preview) return;
    setBusy('commit');
    setError(null);
    try {
      const result = await uploadOrderFile('commit', source, file, { mapping, vendor });
      setDone(result);
      showToast(`Imported ${result.orders_found} order${result.orders_found === 1 ? '' : 's'}`, 'green');
      reset();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(null);
    }
  };

  const columns = preview?.columns ?? [];
  const rm = preview?.source === 'rocketmoney' ? preview.rocketmoney : undefined;
  const canCommit =
    !!preview && preview.orders_found > 0 && !preview.mapping_error && busy === null && (!rm || preview.new_orders > 0 || rm.updated > 0);

  return (
    <div className="mx-auto max-w-5xl">
      <PageHeader eyebrow="Ledger · Import" title="Import orders" />

      <div className="mb-5 flex flex-wrap gap-2">
        {SOURCES.map((s) => (
          <button key={s.id} type="button" className={tabClass(source === s.id)} onClick={() => switchSource(s.id)}>
            {s.label}
          </button>
        ))}
      </div>

      {done && (
        <Card className="mb-5 border-l-[3px] border-l-alert-green">
          <p className="text-sm text-ink">
            <span className="font-semibold">Imported {done.file_name}:</span>{' '}
            {done.new_orders} new order{done.new_orders === 1 ? '' : 's'}
            {done.existing_orders > 0 && `, ${done.existing_orders} updated`} ({done.items_found} items,{' '}
            {money(done.total_amount)}).{' '}
            <Link to="/orders" className="font-semibold text-signal underline">
              View orders
            </Link>
          </p>
        </Card>
      )}

      <Card className="mb-5">
        <div
          role="button"
          tabIndex={0}
          onClick={() => inputRef.current?.click()}
          onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && inputRef.current?.click()}
          onDragOver={(e) => {
            e.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDragging(false);
            chooseFile(e.dataTransfer.files?.[0]);
          }}
          className={`flex cursor-pointer flex-col items-center justify-center rounded-lg border-2 border-dashed px-6 py-10 text-center transition-colors ${
            dragging ? 'border-alert-amber bg-alert-amber/10' : 'border-line hover:bg-surface-dim'
          }`}
        >
          <input
            ref={inputRef}
            type="file"
            accept={sourceInfo.accept}
            className="hidden"
            onChange={(e) => chooseFile(e.target.files?.[0])}
          />
          {file ? (
            <>
              <div className="font-semibold text-ink">{file.name}</div>
              <div className="mt-1 text-xs text-muted">
                {(file.size / 1024).toFixed(0)} KB · click or drop to choose a different file
              </div>
            </>
          ) : (
            <>
              <div className="font-semibold text-ink">Drop a {sourceInfo.label} file here, or click to choose</div>
              <div className="mt-1 text-sm text-muted">{sourceInfo.hint}</div>
            </>
          )}
        </div>
      </Card>

      {error && (
        <Card className="mb-5 border-l-[3px] border-l-alert-red">
          <p className="text-sm text-alert-red">{error}</p>
        </Card>
      )}

      {source === 'generic' && preview && mapping && (
        <Card className="mb-5">
          <h2 className="mb-1 text-base font-semibold">Match the columns</h2>
          <p className="mb-4 text-sm text-muted">
            We guessed from the headers in {preview.file_name} ({preview.row_count} rows). Fix anything that’s off.
          </p>
          <div className="grid gap-3 sm:grid-cols-2">
            {FIELD_LABELS.map(({ field, label, required, help }) => (
              <label key={field} className="block">
                <span className="mb-1 block text-sm font-medium text-ink">
                  {label}
                  {required && <span className="text-alert-red"> *</span>}
                  {help && <span className="ml-1.5 text-xs font-normal text-muted">{help}</span>}
                </span>
                <Select
                  value={mapping[field] ?? ''}
                  onChange={(e) => setMapping({ ...mapping, [field]: e.target.value || null })}
                >
                  <option value="">— none —</option>
                  {columns.map((c) => (
                    <option key={c} value={c}>
                      {c}
                    </option>
                  ))}
                </Select>
              </label>
            ))}
            <label className="block sm:col-span-2">
              <span className="mb-1 block text-sm font-medium text-ink">
                Store name
                <span className="ml-1.5 text-xs font-normal text-muted">
                  {mapping.vendor ? 'Used for rows with a blank store column' : 'Required when there’s no store column'}
                </span>
              </span>
              <Input value={vendor} placeholder="e.g. Target" onChange={(e) => setVendor(e.target.value)} />
            </label>
          </div>
          {preview.mapping_error && <p className="mt-4 text-sm font-medium text-alert-amber">{preview.mapping_error}</p>}

          {preview.sample_rows && preview.sample_rows.length > 0 && (
            <div className="mt-5 overflow-x-auto">
              <div className="mb-1.5 font-mono text-[11px] uppercase tracking-wider text-muted">First rows of the file</div>
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className="border-b border-line text-muted">
                    {columns.map((c) => (
                      <th key={c} className="whitespace-nowrap px-2 py-1.5 font-semibold">
                        {c}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {preview.sample_rows.map((r, i) => (
                    <tr key={i} className="border-b border-line/60">
                      {columns.map((c) => (
                        <td key={c} className="max-w-[16rem] truncate whitespace-nowrap px-2 py-1.5 text-ink-dim">
                          {r[c]}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      )}

      {busy === 'preview' && !preview && (
        <div className="flex items-center gap-2 py-6 text-sm text-muted">
          <Spinner /> Reading file…
        </div>
      )}

      {preview && !preview.mapping_error && (
        <Card>
          <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-base font-semibold">Preview</h2>
              <p className="text-sm text-muted">Nothing is saved until you import.</p>
            </div>
            <div className="flex items-center gap-2">
              {busy && <Spinner />}
              <button
                type="button"
                className="h-10 rounded-lg border border-line px-4 text-sm font-semibold text-ink"
                onClick={reset}
                disabled={busy === 'commit'}
              >
                Cancel
              </button>
              <button
                type="button"
                className="h-10 rounded-lg bg-alert-amber px-4 text-sm font-bold text-white disabled:opacity-55"
                onClick={commit}
                disabled={!canCommit}
              >
                {busy === 'commit'
                  ? 'Importing…'
                  : rm
                    ? preview.new_orders > 0
                      ? `Import ${preview.new_orders} new transaction${preview.new_orders === 1 ? '' : 's'}`
                      : rm.updated > 0
                        ? `Update ${rm.updated} transaction${rm.updated === 1 ? '' : 's'}`
                        : 'Nothing new to import'
                    : `Import ${preview.orders_found} order${preview.orders_found === 1 ? '' : 's'}`}
              </button>
            </div>
          </div>

          {rm ? (
            <>
              <div className="mb-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
                <Stat label="New transactions" value={preview.new_orders} tone="text-alert-green" />
                <Stat
                  label="Already imported"
                  value={
                    <>
                      {preview.existing_orders}
                      {rm.updated > 0 && <span className="ml-1.5 text-xs font-normal text-muted">{rm.updated} changed</span>}
                    </>
                  }
                />
                <Stat label="New spending" value={rm.new_spending} />
                <Stat label="New spending total" value={money(preview.total_amount)} />
              </div>
              {preview.new_orders > 0 && (
                <div className="mb-4 rounded-lg bg-surface-dim px-4 py-3 text-sm text-ink-dim">
                  Of the {preview.new_orders} new transactions, <b className="text-ink">{rm.new_spending}</b> count as spending.
                  Not counted: <b className="text-ink">{rm.new_transfers}</b> income, transfers &amp; card payments
                  {rm.new_ignored > 0 && <>, <b className="text-ink">{rm.new_ignored}</b> marked ignored in Rocket Money</>}
                  , and <b className="text-ink">{rm.new_covered}</b> Amazon/Walmart charges from months whose orders are already
                  imported (those orders already count them). In months with no imported orders, Amazon/Walmart charges fill the gap.
                </div>
              )}
              {preview.date_range && (
                <p className="mb-4 text-sm text-muted">
                  Transactions from {preview.date_range[0]} to {preview.date_range[1]}.
                  {preview.existing_orders > 0 && ' Already-imported ones are refreshed from the file but keep any category you changed here.'}
                </p>
              )}
            </>
          ) : (
          <>
          <div className="mb-5 grid grid-cols-2 gap-3 sm:grid-cols-4">
            <Stat label="New orders" value={preview.new_orders} tone="text-alert-green" />
            <Stat
              label="Already on site"
              value={
                <>
                  {preview.existing_orders}
                  {preview.existing_orders > 0 && <span className="ml-1.5 text-xs font-normal text-muted">will update</span>}
                </>
              }
            />
            <Stat label="Items" value={preview.items_found} />
            <Stat label="Total" value={money(preview.total_amount)} />
          </div>
          {preview.date_range && (
            <p className="mb-4 text-sm text-muted">
              Orders from {preview.date_range[0]} to {preview.date_range[1]}.
              {preview.existing_orders > 0 && ' Re-imported orders keep any categories you’ve already set.'}
            </p>
          )}
          </>
          )}

          {preview.error_count > 0 && (
            <details className="mb-4 rounded-lg bg-alert-amber/10 px-4 py-3 text-sm">
              <summary className="cursor-pointer font-semibold text-alert-amber">
                {preview.error_count} not imported
              </summary>
              <ul className="mt-2 space-y-1 text-ink-dim">
                {preview.errors.map((e, i) => (
                  <li key={i}>
                    {e.row !== undefined ? `Row ${e.row}: ` : e.order_id ? `Order ${e.order_id}: ` : ''}
                    {e.error}
                  </li>
                ))}
              </ul>
            </details>
          )}

          {preview.orders_found === 0 ? (
            <p className="text-sm text-muted">No orders found in this file.</p>
          ) : rm && preview.new_orders === 0 ? (
            <p className="text-sm text-muted">
              Every transaction in this file is already imported{rm.updated > 0 ? `; ${rm.updated} changed in Rocket Money and can be refreshed` : ' — nothing to do'}.
            </p>
          ) : (
            <div className="divide-y divide-line">
              {preview.sample.map((o) => {
                const key = `${o.vendor}:${o.order_id}`;
                const open = openOrder === key;
                return (
                  <div key={key}>
                    <button
                      type="button"
                      className="flex w-full flex-wrap items-center gap-x-3 gap-y-1 py-2.5 text-left text-sm"
                      onClick={() => setOpenOrder(open ? null : key)}
                    >
                      <span className="w-24 shrink-0 font-mono text-xs text-muted">{o.date ?? '—'}</span>
                      <span className="min-w-0 flex-1 truncate text-ink">
                        {o.vendor} <span className="text-muted">· {o.item_count} item{o.item_count === 1 ? '' : 's'}</span>
                      </span>
                      {o.exists ? <Badge>update</Badge> : <Badge tone="teal">new</Badge>}
                      <span className="w-24 shrink-0 text-right font-semibold">{money(o.total)}</span>
                    </button>
                    {open && (
                      <ul className="mb-3 ml-2 space-y-1 border-l-2 border-line pl-4 text-sm sm:ml-24">
                        {o.items.map((it, i) => (
                          <li key={i} className="flex gap-3 text-ink-dim">
                            <span className="min-w-0 flex-1 truncate">
                              {it.quantity > 1 && <span className="text-muted">{it.quantity} × </span>}
                              {it.name}
                            </span>
                            <span className="shrink-0">{money(it.total_price ?? 0)}</span>
                          </li>
                        ))}
                        {o.item_count > o.items.length && (
                          <li className="text-muted">+{o.item_count - o.items.length} more</li>
                        )}
                        <li className="pt-1 font-mono text-[11px] text-muted">Order {o.order_id}</li>
                      </ul>
                    )}
                  </div>
                );
              })}
              {(rm ? preview.new_orders : preview.orders_found) > preview.sample.length && (
                <p className="pt-3 text-sm text-muted">
                  {rm
                    ? `Showing the newest ${preview.sample.length} of ${preview.new_orders} new transactions.`
                    : `Showing ${preview.sample.length} of ${preview.orders_found} orders.`}
                </p>
              )}
            </div>
          )}
        </Card>
      )}
    </div>
  );
};

export default Import;
