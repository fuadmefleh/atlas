import React, { useCallback, useEffect, useState } from 'react';
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import {
  fetchAccessLog,
  fetchSecurityOverview,
  trustAddress,
  untrustAddress,
  type AccessLogRow,
  type AddressKind,
  type AuthOutcome,
  type SecurityAddress,
  type SecurityOverview,
} from '../api';
import PageHeader from '../components/ui/PageHeader';
import Card from '../components/ui/Card';
import Badge from '../components/ui/Badge';
import Spinner from '../components/ui/Spinner';
import TwoFactorCard from '../components/security/TwoFactorCard';
import { useToast } from '../hooks/useToast';

const PERIODS = [
  { days: 1, label: '24 hours' },
  { days: 7, label: '7 days' },
  { days: 30, label: '30 days' },
  { days: 90, label: '90 days' },
];

type Filter = 'all' | 'failed' | 'ok' | 'unrecognized';
const FILTERS: { id: Filter; label: string }[] = [
  { id: 'all', label: 'Everything' },
  { id: 'failed', label: 'Rejected' },
  { id: 'ok', label: 'Logged in' },
  { id: 'unrecognized', label: 'Unrecognized addresses' },
];

// Fixed series order (dataviz palette); color follows the outcome, never its rank.
const SERIES = [
  { key: 'ok', label: 'Correct key', color: 'var(--series-1)' },
  { key: 'failed', label: 'Wrong key / locked out', color: 'var(--series-2)' },
  { key: 'no_key', label: 'No key', color: 'var(--series-other)' },
] as const;

const fmtTime = (ts: string) => {
  const d = new Date(ts);
  return d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
};
const fmtDay = (day: string) =>
  new Date(`${day}T00:00:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });

const shortAgent = (ua: string | null) => {
  if (!ua) return '—';
  const m = ua.match(/(Edg|Chrome|Firefox|Safari|curl|python-requests|Go-http-client|okhttp)[/ ]?[\d.]*/);
  const os = ua.match(/(Windows|Android|iPhone|iPad|Mac OS X|Linux)/);
  return [m?.[1], os?.[1]].filter(Boolean).join(' · ') || ua.slice(0, 40);
};

const KindBadge: React.FC<{ kind: AddressKind; label?: string; loggedIn?: boolean }> = ({ kind, label, loggedIn }) => {
  if (kind === 'trusted') return <Badge tone="teal">{label || 'Yours'}</Badge>;
  if (kind === 'local') return <Badge>Home network</Badge>;
  return <Badge tone={loggedIn ? 'danger' : 'gold'}>Unrecognized</Badge>;
};

const AuthBadge: React.FC<{ auth: AuthOutcome; status: number }> = ({ auth, status }) => {
  if (auth === 'ok') return <Badge tone="teal">key ok</Badge>;
  if (auth === 'bad_key') return <Badge tone="danger">wrong key</Badge>;
  if (auth === 'locked') return <Badge tone="danger">locked out</Badge>;
  if (auth === 'no_key') return <Badge tone="gold">no key</Badge>;
  return <Badge>{status === 404 ? 'not found' : 'public'}</Badge>;
};

// ---------------------------------------------------------------------------

const StatusBanner: React.FC<{ data: SecurityOverview; period: string; onShow: (f: Filter) => void }> = ({
  data,
  period,
  onShow,
}) => {
  const { unrecognized_logins, guessing_addresses } = data.alerts;
  if (unrecognized_logins > 0) {
    return (
      <div className="mb-5 rounded-xl border border-alert-red/40 bg-alert-red/10 p-4">
        <div className="font-display text-base font-semibold text-alert-red">
          {unrecognized_logins} unrecognized {unrecognized_logins === 1 ? 'address' : 'addresses'} used the correct key
        </div>
        <p className="mt-1 text-sm text-ink-dim">
          Each one below got in with your API key. If it was you (phone on mobile data, work, travel), mark it as
          yours. If you don't recognize it, assume the key has leaked: change <code>CHATTY_WEB_API_KEY</code> in{' '}
          <code>.env</code> and restart both servers. That locks everyone else out right away.
        </p>
        <button
          className="mt-2 border-0 bg-transparent p-0 text-sm font-medium text-signal hover:underline"
          onClick={() => onShow('unrecognized')}
        >
          Show their requests
        </button>
      </div>
    );
  }
  if (guessing_addresses > 0) {
    return (
      <div className="mb-5 rounded-xl border border-alert-amber/40 bg-alert-amber/10 p-4">
        <div className="font-display text-base font-semibold text-alert-amber">
          No break-in, but {guessing_addresses} {guessing_addresses === 1 ? 'address' : 'addresses'} tried a wrong key
        </div>
        <p className="mt-1 text-sm text-ink-dim">
          Wrong keys are rejected, and an address is locked out for 5 minutes after 5 misses in a minute. Nothing
          unrecognized got in during the last {period}.
        </p>
        <button
          className="mt-2 border-0 bg-transparent p-0 text-sm font-medium text-signal hover:underline"
          onClick={() => onShow('failed')}
        >
          Show rejected requests
        </button>
      </div>
    );
  }
  return (
    <div className="mb-5 rounded-xl border border-alert-green/40 bg-alert-green/10 p-4">
      <div className="font-display text-base font-semibold text-alert-green">No sign of a break-in</div>
      <p className="mt-1 text-sm text-ink-dim">
        In the last {period}, every login came from your home network or an address you've marked as yours, and
        nobody tried a wrong key.
      </p>
    </div>
  );
};

const Kpi: React.FC<{ label: string; value: number; hint?: string; alert?: boolean }> = ({ label, value, hint, alert }) => (
  <Card padding={16}>
    <div className="font-mono text-[11px] uppercase tracking-wider text-muted">{label}</div>
    <div className={`mt-1 font-display text-2xl font-semibold ${alert ? 'text-alert-red' : 'text-ink'}`}>
      {value.toLocaleString()}
    </div>
    {hint && <div className="mt-0.5 text-xs text-muted">{hint}</div>}
  </Card>
);

interface TipPayload {
  payload: { day: string; ok: number; failed: number; no_key: number; requests: number };
}

const DailyTooltip: React.FC<{ active?: boolean; payload?: TipPayload[] }> = ({ active, payload }) => {
  if (!active || !payload?.length) return null;
  const d = payload[0].payload;
  return (
    <div className="rounded-lg border border-line bg-surface px-3 py-2 text-xs shadow-lg">
      <div className="mb-1 font-semibold text-ink">{fmtDay(d.day)}</div>
      {SERIES.map((s) => (
        <div key={s.key} className="flex items-center gap-2 text-ink-dim">
          <span className="inline-block h-2 w-2 rounded-sm" style={{ background: s.color }} />
          <span className="flex-1">{s.label}</span>
          <span className="font-mono text-ink">{d[s.key].toLocaleString()}</span>
        </div>
      ))}
      <div className="mt-1 border-t border-line pt-1 text-muted">
        {d.requests.toLocaleString()} requests in all
      </div>
    </div>
  );
};

const DailyChart: React.FC<{ data: SecurityOverview['daily'] }> = ({ data }) => (
  <Card>
    <h2 className="mb-1 text-base">Key checks by day</h2>
    <div className="mb-3 flex flex-wrap gap-4 text-xs text-ink-dim">
      {SERIES.map((s) => (
        <span key={s.key} className="flex items-center gap-1.5">
          <span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: s.color }} />
          {s.label}
        </span>
      ))}
    </div>
    {data.length === 0 ? (
      <div className="py-10 text-center text-sm text-muted">Nothing logged in this period yet.</div>
    ) : (
      <div className="h-56">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={data} margin={{ top: 4, right: 4, bottom: 0, left: -12 }} barCategoryGap="25%" maxBarSize={56}>
            <CartesianGrid vertical={false} stroke="var(--line)" />
            <XAxis
              dataKey="day"
              tickFormatter={fmtDay}
              tick={{ fill: 'var(--muted)', fontSize: 11 }}
              axisLine={false}
              tickLine={false}
            />
            <YAxis tick={{ fill: 'var(--muted)', fontSize: 11 }} axisLine={false} tickLine={false} allowDecimals={false} />
            <Tooltip content={<DailyTooltip />} cursor={{ fill: 'var(--surface-dim)' }} />
            {SERIES.map((s, i) => (
              <Bar
                key={s.key}
                dataKey={s.key}
                stackId="a"
                fill={s.color}
                stroke="var(--surface)"
                strokeWidth={1}
                radius={i === SERIES.length - 1 ? [4, 4, 0, 0] : 0}
                isAnimationActive={false}
              />
            ))}
          </BarChart>
        </ResponsiveContainer>
      </div>
    )}
  </Card>
);

const AddressTable: React.FC<{
  ips: SecurityAddress[];
  onTrust: (ip: string) => void;
  onUntrust: (ip: string) => void;
  onFilterIp: (ip: string) => void;
}> = ({ ips, onTrust, onUntrust, onFilterIp }) => (
  <Card padding={0}>
    <div className="px-5 pb-2 pt-4">
      <h2 className="text-base">Addresses</h2>
      <p className="text-xs text-muted">Everyone who reached the API in this period, most recent first.</p>
    </div>
    <div className="overflow-x-auto">
      <table className="w-full min-w-[720px] text-sm">
        <thead>
          <tr className="border-b border-line text-left font-mono text-[11px] uppercase tracking-wider text-muted">
            <th className="px-5 py-2 font-medium">Address</th>
            <th className="px-3 py-2 font-medium">Who</th>
            <th className="px-3 py-2 text-right font-medium">Logged in</th>
            <th className="px-3 py-2 text-right font-medium">Rejected</th>
            <th className="px-3 py-2 font-medium">Device</th>
            <th className="px-3 py-2 font-medium">Last seen</th>
            <th className="px-5 py-2" />
          </tr>
        </thead>
        <tbody>
          {ips.map((a) => {
            const rejected = a.bad_key + a.locked + a.no_key;
            return (
              <tr key={a.ip} className="border-b border-line last:border-0">
                <td className="px-5 py-2.5">
                  <button
                    className="border-0 bg-transparent p-0 font-mono text-[13px] text-signal hover:underline"
                    title="Show this address's requests"
                    onClick={() => onFilterIp(a.ip)}
                  >
                    {a.ip}
                  </button>
                </td>
                <td className="px-3 py-2.5">
                  <KindBadge kind={a.kind} label={a.label} loggedIn={a.ok > 0} />
                </td>
                <td className={`px-3 py-2.5 text-right font-mono ${a.kind === 'unrecognized' && a.ok ? 'font-semibold text-alert-red' : ''}`}>
                  {a.ok.toLocaleString()}
                </td>
                <td className="px-3 py-2.5 text-right font-mono">
                  {rejected ? rejected.toLocaleString() : '—'}
                  {a.locked > 0 && <span className="ml-1 text-xs text-alert-red">locked</span>}
                </td>
                <td className="max-w-[180px] truncate px-3 py-2.5 text-ink-dim" title={a.user_agent ?? ''}>
                  {shortAgent(a.user_agent)}
                </td>
                <td className="whitespace-nowrap px-3 py-2.5 text-ink-dim">{fmtTime(a.last_seen)}</td>
                <td className="whitespace-nowrap px-5 py-2.5 text-right">
                  {a.kind === 'trusted' ? (
                    <button
                      className="border-0 bg-transparent p-0 text-xs text-muted hover:text-alert-red"
                      onClick={() => onUntrust(a.ip)}
                    >
                      Forget
                    </button>
                  ) : a.kind === 'unrecognized' ? (
                    <button className="px-2.5 py-1 text-xs" onClick={() => onTrust(a.ip)}>
                      This is me
                    </button>
                  ) : null}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  </Card>
);

const RequestLog: React.FC<{
  filter: Filter;
  ip: string | null;
  setFilter: (f: Filter) => void;
  clearIp: () => void;
  refreshKey: number;
}> = ({ filter, ip, setFilter, clearIp, refreshKey }) => {
  const [rows, setRows] = useState<AccessLogRow[] | null>(null);
  const [more, setMore] = useState(false);
  const PAGE = 100;

  useEffect(() => {
    let cancelled = false;
    setRows(null);
    fetchAccessLog({ limit: PAGE, ip: ip ?? undefined, only: filter === 'all' ? undefined : filter })
      .then((r) => {
        if (cancelled) return;
        setRows(r);
        setMore(r.length === PAGE);
      })
      .catch(() => !cancelled && setRows([]));
    return () => {
      cancelled = true;
    };
  }, [filter, ip, refreshKey]);

  const loadMore = async () => {
    if (!rows?.length) return;
    const next = await fetchAccessLog({
      limit: PAGE,
      ip: ip ?? undefined,
      only: filter === 'all' ? undefined : filter,
      before_id: rows[rows.length - 1].id,
    });
    setRows([...rows, ...next]);
    setMore(next.length === PAGE);
  };

  return (
    <Card padding={0}>
      <div className="flex flex-wrap items-center gap-2 px-5 pb-3 pt-4">
        <h2 className="mr-2 text-base">Request log</h2>
        {FILTERS.map((f) => (
          <button
            key={f.id}
            onClick={() => setFilter(f.id)}
            className={`px-3 py-1 text-xs ${filter === f.id ? 'border-signal bg-signal-dim text-signal' : ''}`}
          >
            {f.label}
          </button>
        ))}
        {ip && (
          <span className="ml-1 inline-flex items-center gap-1 rounded-full bg-surface-dim px-2.5 py-0.5 font-mono text-xs">
            {ip}
            <button
              className="border-0 bg-transparent p-0 px-0.5 text-muted hover:text-ink"
              aria-label="Clear address filter"
              onClick={clearIp}
            >
              ×
            </button>
          </span>
        )}
      </div>
      {rows === null ? (
        <div className="flex justify-center py-10">
          <Spinner />
        </div>
      ) : rows.length === 0 ? (
        <div className="px-5 pb-8 pt-4 text-center text-sm text-muted">No requests match.</div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[760px] text-sm">
            <thead>
              <tr className="border-b border-line text-left font-mono text-[11px] uppercase tracking-wider text-muted">
                <th className="px-5 py-2 font-medium">When</th>
                <th className="px-3 py-2 font-medium">Address</th>
                <th className="px-3 py-2 font-medium">Request</th>
                <th className="px-3 py-2 font-medium">Status</th>
                <th className="px-5 py-2 font-medium">Key</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id} className="border-b border-line last:border-0">
                  <td className="whitespace-nowrap px-5 py-2 text-ink-dim">{fmtTime(r.ts)}</td>
                  <td className="whitespace-nowrap px-3 py-2">
                    <span className={`font-mono text-[13px] ${r.kind === 'unrecognized' ? 'text-alert-red' : ''}`}>
                      {r.ip}
                    </span>
                  </td>
                  <td className="max-w-[420px] truncate px-3 py-2 font-mono text-[12px]" title={`${r.user_agent}`}>
                    <span className="text-muted">{r.method} </span>
                    <span className="text-muted">{r.app === 'ledger' ? '/api/explorer' : ''}</span>
                    {r.path}
                  </td>
                  <td className="px-3 py-2 font-mono text-[12px] text-ink-dim">{r.status}</td>
                  <td className="px-5 py-2">
                    <AuthBadge auth={r.auth} status={r.status} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {more && (
            <div className="flex justify-center py-3">
              <button className="px-4 py-1.5 text-sm" onClick={loadMore}>
                Load older
              </button>
            </div>
          )}
        </div>
      )}
    </Card>
  );
};

// ---------------------------------------------------------------------------

const Security: React.FC = () => {
  const [days, setDays] = useState(7);
  const [data, setData] = useState<SecurityOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<Filter>('all');
  const [ipFilter, setIpFilter] = useState<string | null>(null);
  const [refreshKey, setRefreshKey] = useState(0);
  const { showToast } = useToast();

  const load = useCallback(() => {
    fetchSecurityOverview(days)
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch(() => setError("Couldn't load the access log."));
  }, [days]);

  useEffect(() => {
    load();
    const t = window.setInterval(load, 30000);
    return () => window.clearInterval(t);
  }, [load]);

  const refresh = () => {
    load();
    setRefreshKey((k) => k + 1);
  };

  const trust = async (ip: string) => {
    const label = window.prompt(`Name this address so you'll recognize it later (e.g. "Phone", "Work"):`, '');
    if (label === null) return;
    try {
      await trustAddress(ip, label || 'Mine');
      showToast(`${ip} marked as yours`, 'green');
      refresh();
    } catch {
      showToast("Couldn't save that address", 'red');
    }
  };

  const untrust = async (ip: string) => {
    if (!window.confirm(`Stop treating ${ip} as yours? Logins from it will be flagged again.`)) return;
    await untrustAddress(ip);
    refresh();
  };

  const showFiltered = (f: Filter) => {
    setFilter(f);
    setIpFilter(null);
    document.getElementById('request-log')?.scrollIntoView({ behavior: 'smooth' });
  };

  const period = PERIODS.find((p) => p.days === days)?.label ?? `${days} days`;

  return (
    <div className="mx-auto max-w-6xl">
      <PageHeader eyebrow="Admin / Security" title="Who's been knocking" />

      <div className="mb-5 flex flex-wrap items-center gap-2">
        {PERIODS.map((p) => (
          <button
            key={p.days}
            onClick={() => setDays(p.days)}
            className={`px-3 py-1.5 text-sm ${days === p.days ? 'border-signal bg-signal-dim text-signal' : ''}`}
          >
            {p.label}
          </button>
        ))}
        {data?.viewer_ip && (
          <span className="ml-auto text-xs text-muted">
            You're on <span className="font-mono text-ink-dim">{data.viewer_ip}</span>
            {data.viewer_kind === 'unrecognized' && (
              <button className="ml-2 px-2.5 py-1 text-xs" onClick={() => trust(data.viewer_ip)}>
                This is me
              </button>
            )}
            {data.viewer_kind === 'local' && ' (home network)'}
          </span>
        )}
      </div>

      <div className="mb-5">
        <TwoFactorCard />
      </div>

      {error && <div className="mb-4 text-sm text-alert-red">{error}</div>}
      {!data ? (
        <div className="flex justify-center py-20">
          <Spinner />
        </div>
      ) : (
        <>
          <StatusBanner data={data} period={period} onShow={showFiltered} />

          <div className="mb-5 grid grid-cols-2 gap-3 md:grid-cols-3 lg:grid-cols-6">
            <Kpi label="Requests" value={data.totals.requests} />
            <Kpi label="Addresses" value={data.totals.addresses} />
            <Kpi label="Correct key" value={data.totals.ok} hint="requests that got in" />
            <Kpi label="Wrong key" value={data.totals.bad_key} alert={data.totals.bad_key > 0} />
            <Kpi label="Lockouts" value={data.totals.locked} alert={data.totals.locked > 0} hint="blocked requests" />
            <Kpi label="No key" value={data.totals.no_key} hint="bots and scanners" />
          </div>

          <div className="mb-5">
            <DailyChart data={data.daily} />
          </div>

          <div className="mb-5">
            <AddressTable
              ips={data.ips}
              onTrust={trust}
              onUntrust={untrust}
              onFilterIp={(ip) => {
                setIpFilter(ip);
                setFilter('all');
                document.getElementById('request-log')?.scrollIntoView({ behavior: 'smooth' });
              }}
            />
          </div>

          <div id="request-log" className="mb-5">
            <RequestLog
              filter={filter}
              ip={ipFilter}
              setFilter={setFilter}
              clearIp={() => setIpFilter(null)}
              refreshKey={refreshKey}
            />
          </div>

          <p className="text-xs text-muted">
            Covers every call to the dashboard's APIs (everything that needs your key), since{' '}
            {data.logging_since ? fmtTime(data.logging_since) : 'now'}. Kept for 90 days. Key values are never
            stored.
          </p>
        </>
      )}
    </div>
  );
};

export default Security;
