import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  fetchDeviceDns,
  fetchNetwork,
  forgetNetworkDevice,
  sweepNetwork,
  updateNetworkDevice,
  type DeviceDns,
  type NetworkDevice,
  type NetworkOverview,
} from '../chattyApi';
import PageHeader from '../components/ui/PageHeader';
import Card from '../components/ui/Card';
import Badge from '../components/ui/Badge';
import Spinner from '../components/ui/Spinner';
import { useToast } from '../hooks/useToast';

type Filter = 'all' | 'online' | 'new';

const fmt = (s: number | null) =>
  s ? new Date(s * 1000).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : '—';

const ago = (s: number | null) => {
  if (!s) return 'never';
  const m = Math.round((Date.now() / 1000 - s) / 60);
  if (m < 1) return 'just now';
  if (m < 60) return `${m} min ago`;
  const h = Math.round(m / 60);
  return h < 48 ? `${h} h ago` : `${Math.round(h / 24)} days ago`;
};

const shortVendor = (v: string) =>
  v.replace(/,?\s*(Inc\.?|Ltd\.?|LLC|Co\.?,?|Corporation|Limited|Technologies|Technology|GmbH.*|PTE\.?|CO\.?)\b/gi, '')
    .replace(/\s+/g, ' ')
    .replace(/[\s.,&]+$/, '')
    .trim() || v;

const ipNum = (ip: string) => ip.split('.').reduce((n, part) => n * 256 + Number(part), 0);

const name = (d: NetworkDevice) => d.label || (d.private_mac ? 'Phone or laptop (private MAC)' : shortVendor(d.vendor) || 'Unknown device');

const Kpi: React.FC<{ label: string; value: React.ReactNode; hint?: string; alert?: boolean }> = ({ label, value, hint, alert }) => (
  <Card padding="14px 16px">
    <div className="font-mono text-[11px] uppercase tracking-wider text-muted">{label}</div>
    <div className={`mt-1 font-display text-2xl font-bold ${alert ? 'text-alert-red' : 'text-ink'}`}>{value}</div>
    {hint && <div className="text-xs text-muted">{hint}</div>}
  </Card>
);

const DnsSetup: React.FC<{ ip: string }> = ({ ip }) => (
  <Card className="mb-5 border-alert-amber">
    <h2 className="mb-1 text-base">One step left: send the house's DNS through Atlas</h2>
    <p className="text-sm text-ink-dim">
      AdGuard Home is running on this server, but no other device is using it yet. Your main router,{' '}
      <span className="font-mono">192.168.18.1</span> (the Nokia gateway), hands out addresses. In its admin page,
      find the <strong>LAN / DHCP server</strong> settings and set the <strong>primary DNS</strong> to{' '}
      <span className="font-mono text-ink">{ip}</span>. Leave the secondary DNS empty (a public fallback would let devices
      skip the filter). Devices switch over as they reconnect or renew their address; restarting Wi-Fi on a phone
      speeds it up. Your TP-Link is in access-point mode, so it needs no change.
    </p>
  </Card>
);

const DeviceDetail: React.FC<{ device: NetworkDevice; onChanged: () => void }> = ({ device, onChanged }) => {
  const [dns, setDns] = useState<DeviceDns | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const { showToast } = useToast();

  useEffect(() => {
    fetchDeviceDns(device.mac)
      .then(setDns)
      .catch(() => setErr("Couldn't load this device's DNS activity."));
  }, [device.mac]);

  const forget = async () => {
    if (!window.confirm(`Forget ${name(device)}? If it shows up again it will be reported as new.`)) return;
    await forgetNetworkDevice(device.mac);
    showToast('Device forgotten', 'green');
    onChanged();
  };

  return (
    <div className="grid gap-5 bg-bg px-5 py-4 md:grid-cols-3">
      <div className="text-sm">
        <div className="mb-1 font-mono text-[11px] uppercase tracking-wider text-muted">Device</div>
        <div className="text-ink-dim">{device.vendor || 'Unknown maker'}</div>
        <div className="font-mono text-xs text-muted">{device.mac}</div>
        <div className="mt-2 text-xs text-muted">First seen {fmt(device.first_seen)}</div>
        <div className="text-xs text-muted">Last seen {fmt(device.last_seen)}</div>
        {device.private_mac && (
          <p className="mt-2 text-xs text-muted">
            Private (randomized) address: phones and laptops use these for privacy, so the maker is hidden.
          </p>
        )}
        <button className="mt-3 px-2.5 py-1 text-xs" onClick={forget}>
          Forget device
        </button>
      </div>
      <div className="md:col-span-2">
        {err && <p className="text-sm text-alert-red">{err}</p>}
        {!dns && !err && <Spinner />}
        {dns && dns.lookups === 0 && (
          <p className="text-sm text-muted">No DNS lookups from this device yet (it isn't using AdGuard, or it's idle).</p>
        )}
        {dns && dns.lookups > 0 && (
          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <div className="mb-1 font-mono text-[11px] uppercase tracking-wider text-muted">
                Most looked-up ({dns.lookups} recent lookups since {fmt(dns.since)})
              </div>
              <ul className="space-y-0.5 text-sm">
                {dns.top_domains.map(([d, n]) => (
                  <li key={d} className="flex justify-between gap-3">
                    <span className="truncate font-mono text-xs text-ink-dim">{d}</span>
                    <span className="font-mono text-xs text-muted">{n}</span>
                  </li>
                ))}
              </ul>
            </div>
            <div>
              <div className="mb-1 font-mono text-[11px] uppercase tracking-wider text-muted">Blocked</div>
              {dns.blocked_domains.length === 0 ? (
                <p className="text-sm text-muted">Nothing blocked.</p>
              ) : (
                <ul className="space-y-0.5 text-sm">
                  {dns.blocked_domains.map(([d, n]) => (
                    <li key={d} className="flex justify-between gap-3">
                      <span className="truncate font-mono text-xs text-alert-red">{d}</span>
                      <span className="font-mono text-xs text-muted">{n}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
};

const Network: React.FC = () => {
  const [data, setData] = useState<NetworkOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<Filter>('all');
  const [open, setOpen] = useState<string | null>(null);
  const [sweeping, setSweeping] = useState(false);
  const { showToast } = useToast();

  const load = useCallback(() => {
    fetchNetwork()
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch(() => setError("Couldn't load the network overview."));
  }, []);

  useEffect(() => {
    load();
    const t = window.setInterval(load, 60000);
    return () => window.clearInterval(t);
  }, [load]);

  const devices = useMemo(() => {
    // New devices first, then by address so the list reads like the subnet.
    const all = [...(data?.devices ?? [])].sort((a, b) => Number(a.known) - Number(b.known) || ipNum(a.ip) - ipNum(b.ip));
    if (filter === 'online') return all.filter((d) => d.online);
    if (filter === 'new') return all.filter((d) => !d.known);
    return all;
  }, [data, filter]);

  const rename = async (d: NetworkDevice) => {
    const label = window.prompt(`Name this device (e.g. "Living room TV", "Sam's phone"):`, d.label);
    if (label === null) return;
    await updateNetworkDevice(d.mac, { label, known: true });
    load();
  };

  const markKnown = async (d: NetworkDevice) => {
    await updateNetworkDevice(d.mac, { known: true });
    showToast(`${name(d)} marked as known`, 'green');
    load();
  };

  const sweep = async () => {
    setSweeping(true);
    try {
      const r = await sweepNetwork();
      showToast(`Found ${r.devices} devices${r.new ? `, ${r.new} new` : ''}`, r.new ? 'red' : 'green');
      load();
    } catch {
      showToast('Sweep failed', 'red');
    } finally {
      setSweeping(false);
    }
  };

  if (!data) {
    return (
      <div className="mx-auto max-w-6xl">
        <PageHeader eyebrow="Admin / Network" title="Who's on the network" />
        {error ? <div className="text-sm text-alert-red">{error}</div> : <Spinner />}
      </div>
    );
  }

  const online = data.devices.filter((d) => d.online).length;
  const unreviewed = data.devices.filter((d) => !d.known).length;
  const learning = data.learning_until && data.learning_until > Date.now() / 1000;

  return (
    <div className="mx-auto max-w-6xl">
      <PageHeader eyebrow="Admin / Network" title="Who's on the network" />

      <div className="mb-5 flex flex-wrap items-center gap-2">
        {(['all', 'online', 'new'] as Filter[]).map((f) => (
          <button
            key={f}
            onClick={() => setFilter(f)}
            className={`px-3 py-1.5 text-sm ${filter === f ? 'border-signal bg-signal-dim text-signal' : ''}`}
          >
            {f === 'all' ? 'All devices' : f === 'online' ? 'Online now' : `New (${unreviewed})`}
          </button>
        ))}
        <span className="ml-auto flex items-center gap-3 text-xs text-muted">
          Last sweep {ago(data.last_sweep)}
          <button className="px-2.5 py-1 text-xs" onClick={sweep} disabled={sweeping}>
            {sweeping ? 'Sweeping…' : 'Sweep now'}
          </button>
        </span>
      </div>

      {error && <div className="mb-4 text-sm text-alert-red">{error}</div>}
      {data.dns_error && <div className="mb-4 text-sm text-alert-red">AdGuard: {data.dns_error}</div>}
      {data.dns && data.devices_using_dns === 0 && <DnsSetup ip={data.dns_server_ip} />}
      {learning && (
        <p className="mb-4 text-sm text-ink-dim">
          Learning your network until {fmt(data.learning_until)}: devices seen until then count as yours. After that,
          anything new gets a Telegram alert.
        </p>
      )}

      <div className="mb-5 grid grid-cols-2 gap-3 md:grid-cols-5">
        <Kpi label="Devices" value={data.devices.length} hint={`${online} online now`} />
        <Kpi label="New" value={unreviewed} hint="not yet reviewed" alert={unreviewed > 0} />
        <Kpi label="Using AdGuard" value={data.devices_using_dns} hint="devices sending DNS here" />
        <Kpi label="DNS lookups" value={data.dns ? data.dns.queries.toLocaleString() : '—'} hint="last 30 days" />
        <Kpi label="Blocked" value={data.dns ? data.dns.blocked.toLocaleString() : '—'} hint="ads, trackers, threats" />
      </div>

      {data.alerts.length > 0 && (
        <Card padding={0} className="mb-5">
          <div className="px-5 pb-2 pt-4">
            <h2 className="text-base">Recent alerts</h2>
          </div>
          <ul className="divide-y divide-line">
            {data.alerts.slice(0, 8).map((a) => (
              <li key={a.id} className="flex flex-wrap items-center gap-3 px-5 py-2.5 text-sm">
                {a.kind === 'threat' ? <Badge tone="danger">threat blocked</Badge> : <Badge tone="gold">new device</Badge>}
                <span className="text-ink">
                  {a.kind === 'threat' ? (
                    <>
                      <span className="font-mono">{a.ip}</span> tried <span className="font-mono">{a.detail}</span>
                    </>
                  ) : (
                    <>
                      {a.detail || 'Unknown maker'} at <span className="font-mono">{a.ip}</span>
                    </>
                  )}
                </span>
                <span className="ml-auto text-xs text-muted">{fmt(a.ts)}</span>
              </li>
            ))}
          </ul>
        </Card>
      )}

      <Card padding={0} className="mb-5">
        <div className="overflow-x-auto">
          <table className="w-full min-w-[820px] text-sm">
            <thead>
              <tr className="border-b border-line text-left font-mono text-[11px] uppercase tracking-wider text-muted">
                <th className="px-5 py-2 font-medium">Device</th>
                <th className="px-3 py-2 font-medium">IP</th>
                <th className="px-3 py-2 font-medium">Maker</th>
                <th className="px-3 py-2 text-right font-medium">DNS (30d)</th>
                <th className="px-3 py-2 font-medium">Last seen</th>
                <th className="px-5 py-2" />
              </tr>
            </thead>
            <tbody>
              {devices.map((d) => (
                <React.Fragment key={d.mac}>
                  <tr
                    className="cursor-pointer border-b border-line last:border-0 hover:bg-bg"
                    onClick={() => setOpen(open === d.mac ? null : d.mac)}
                  >
                    <td className="px-5 py-2.5">
                      <span
                        className={`mr-2 inline-block h-2 w-2 rounded-full ${d.online ? 'bg-alert-green' : 'bg-surface-dim'}`}
                        title={d.online ? 'Online' : 'Offline'}
                      />
                      <span className={d.label ? 'text-ink' : 'text-ink-dim'}>{name(d)}</span>{' '}
                      {!d.known && <Badge tone="gold">new</Badge>}
                    </td>
                    <td className="px-3 py-2.5 font-mono text-xs text-ink-dim">{d.ip}</td>
                    <td className="max-w-[220px] truncate px-3 py-2.5 text-xs text-muted" title={d.vendor}>
                      {d.private_mac ? 'hidden (private MAC)' : shortVendor(d.vendor) || '—'}
                    </td>
                    <td className="px-3 py-2.5 text-right font-mono text-xs text-ink-dim">
                      {d.dns_queries != null ? d.dns_queries.toLocaleString() : '—'}
                    </td>
                    <td className="px-3 py-2.5 text-xs text-ink-dim">{d.online ? 'now' : ago(d.last_seen)}</td>
                    <td className="whitespace-nowrap px-5 py-2.5 text-right" onClick={(e) => e.stopPropagation()}>
                      {!d.known && (
                        <button className="mr-2 px-2.5 py-1 text-xs" onClick={() => markKnown(d)}>
                          It's mine
                        </button>
                      )}
                      <button className="px-2.5 py-1 text-xs" onClick={() => rename(d)}>
                        Name
                      </button>
                    </td>
                  </tr>
                  {open === d.mac && (
                    <tr className="border-b border-line">
                      <td colSpan={6} className="p-0">
                        <DeviceDetail device={d} onChanged={load} />
                      </td>
                    </tr>
                  )}
                </React.Fragment>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      <p className="text-xs text-muted">
        Devices are found by sweeping {data.dns_server_ip.split('.').slice(0, 3).join('.')}.0/24 every 5 minutes from
        this server, so sleeping devices can look offline. DNS numbers come from AdGuard Home and only count devices
        that use it.
      </p>
    </div>
  );
};

export default Network;
