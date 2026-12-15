import React, { useCallback, useEffect, useState } from 'react';
import {
  disableTwoFactor,
  enableTwoFactor,
  fetchTwoFactor,
  revokeOtherSessions,
  revokeSession,
  setStoredApiKey,
  startTwoFactorSetup,
  type TwoFactorOverview,
  type TwoFactorSetup,
} from '../../chattyApi';
import Card from '../ui/Card';
import Badge from '../ui/Badge';
import Input from '../ui/form/Input';
import { useToast } from '../../hooks/useToast';

const fmtEpoch = (s: number) =>
  new Date(s * 1000).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });

const device = (ua: string) => {
  const b = ua.match(/(Edg|Chrome|Firefox|Safari|curl)[/ ]?[\d.]*/)?.[1];
  const os = ua.match(/(Windows|Android|iPhone|iPad|Mac OS X|Linux)/)?.[1];
  return [b === 'Edg' ? 'Edge' : b, os === 'Mac OS X' ? 'Mac' : os].filter(Boolean).join(' · ') || 'Unknown device';
};

const errText = (e: unknown, fallback: string) =>
  (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail ?? fallback;

/** Setup flow: QR → confirm code → show recovery codes once. */
const Enroll: React.FC<{ onDone: () => void }> = ({ onDone }) => {
  const [setup, setSetup] = useState<TwoFactorSetup | null>(null);
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [recovery, setRecovery] = useState<string[] | null>(null);

  const start = async () => {
    setBusy(true);
    setError('');
    try {
      setSetup(await startTwoFactorSetup());
    } catch (e) {
      setError(errText(e, "Couldn't start setup."));
    } finally {
      setBusy(false);
    }
  };

  const confirm = async (ev: React.FormEvent) => {
    ev.preventDefault();
    setBusy(true);
    setError('');
    try {
      const r = await enableTwoFactor(code.trim());
      // This browser may have been using the bare key, which stops working
      // from outside now: switch it to the session the server just issued.
      setStoredApiKey(r.token);
      setRecovery(r.recovery_codes);
    } catch (e) {
      setError(errText(e, "That code didn't match."));
      setCode('');
    } finally {
      setBusy(false);
    }
  };

  if (recovery) {
    return (
      <div>
        <p className="mb-2 text-sm text-ink">
          Two-factor login is on. Save these recovery codes somewhere safe (a password manager). Each works once
          in place of a code if you lose your phone. <strong>They won't be shown again.</strong>
        </p>
        <div className="mb-3 grid max-w-md grid-cols-2 gap-1.5 rounded-lg border border-line bg-bg p-3 font-mono text-sm">
          {recovery.map((c) => (
            <span key={c}>{c}</span>
          ))}
        </div>
        <div className="flex gap-2">
          <button
            className="px-3 py-1.5 text-sm"
            onClick={() => navigator.clipboard?.writeText(recovery.join('\n'))}
          >
            Copy codes
          </button>
          <button className="border-signal bg-signal-dim px-3 py-1.5 text-sm text-signal" onClick={onDone}>
            I've saved them
          </button>
        </div>
      </div>
    );
  }

  if (!setup) {
    return (
      <div>
        <p className="mb-3 text-sm text-ink-dim">
          Off. Right now your access key alone gets anyone in. Turn this on and signing in will also need a 6-digit
          code from an authenticator app on your phone (Google Authenticator, 1Password, Authy…). Scripts on this
          server keep working with the bare key.
        </p>
        <button className="border-signal bg-signal-dim px-3 py-1.5 text-sm text-signal" onClick={start} disabled={busy}>
          {busy ? 'Starting…' : 'Set up two-factor login'}
        </button>
        {error && <p className="mt-2 text-sm text-alert-red">{error}</p>}
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-5 md:flex-row">
      <img src={setup.qr} alt="QR code for your authenticator app" className="h-48 w-48 rounded-lg border border-line" />
      <form onSubmit={confirm} className="flex max-w-sm flex-col gap-3">
        <p className="text-sm text-ink">
          1. Scan the QR code with your authenticator app.
          <br />
          Can't scan? Enter this key manually:
        </p>
        <code className="break-all rounded bg-bg px-2 py-1 font-mono text-xs text-ink-dim">{setup.secret}</code>
        <p className="text-sm text-ink">2. Type the 6-digit code it shows:</p>
        <Input
          type="text"
          inputMode="numeric"
          autoComplete="one-time-code"
          placeholder="123456"
          value={code}
          onChange={(e) => setCode(e.target.value)}
          className="font-mono tracking-widest"
          autoFocus
        />
        {error && <p className="text-sm text-alert-red">{error}</p>}
        <button
          type="submit"
          className="border-signal bg-signal-dim px-3 py-1.5 text-sm text-signal"
          disabled={busy || code.replace(/\D/g, '').length !== 6}
        >
          {busy ? 'Checking…' : 'Turn on'}
        </button>
      </form>
    </div>
  );
};

const TwoFactorCard: React.FC = () => {
  const [data, setData] = useState<TwoFactorOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const { showToast } = useToast();

  const load = useCallback(() => {
    fetchTwoFactor()
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch(() => setError("Couldn't load two-factor settings."));
  }, []);

  useEffect(load, [load]);

  const turnOff = async () => {
    const code = window.prompt('Enter a current authenticator code (or a recovery code) to turn two-factor login off:');
    if (!code) return;
    try {
      await disableTwoFactor(code.trim());
      showToast('Two-factor login turned off', 'green');
      load();
    } catch (e) {
      showToast(errText(e, "That code didn't match"), 'red');
    }
  };

  const signOut = async (id: number) => {
    await revokeSession(id);
    showToast('Device signed out', 'green');
    load();
  };

  const signOutOthers = async () => {
    if (!window.confirm('Sign out every other device? They will need the key and a code to get back in.')) return;
    const r = await revokeOtherSessions();
    showToast(`Signed out ${r.revoked} device${r.revoked === 1 ? '' : 's'}`, 'green');
    load();
  };

  return (
    <Card padding={0}>
      <div className="flex flex-wrap items-center gap-2 px-5 pb-2 pt-4">
        <h2 className="text-base">Two-factor login</h2>
        {data && (data.enabled ? <Badge tone="teal">on</Badge> : <Badge tone="gold">off</Badge>)}
        {data?.enabled && (
          <span className="ml-auto flex items-center gap-3 text-xs text-muted">
            {data.recovery_codes_left} recovery code{data.recovery_codes_left === 1 ? '' : 's'} left
            <button className="px-2.5 py-1 text-xs" onClick={turnOff}>
              Turn off
            </button>
          </span>
        )}
      </div>
      <div className="px-5 pb-4">
        {error && <p className="text-sm text-alert-red">{error}</p>}
        {data && !data.enabled && <Enroll onDone={load} />}
        {data?.enabled && (
          <p className="text-sm text-ink-dim">
            Signing in needs your key and an authenticator code. Each device then stays signed in for{' '}
            {data.session_days} days. The bare key only works from this server itself.
          </p>
        )}
      </div>

      {data && data.sessions.length > 0 && (
        <div className="overflow-x-auto border-t border-line">
          <div className="flex items-center px-5 pb-1 pt-3">
            <h3 className="text-sm">Signed-in devices</h3>
            {data.sessions.length > 1 && (
              <button className="ml-auto px-2.5 py-1 text-xs" onClick={signOutOthers}>
                Sign out all others
              </button>
            )}
          </div>
          <table className="w-full min-w-[640px] text-sm">
            <thead>
              <tr className="border-b border-line text-left font-mono text-[11px] uppercase tracking-wider text-muted">
                <th className="px-5 py-2 font-medium">Device</th>
                <th className="px-3 py-2 font-medium">Address</th>
                <th className="px-3 py-2 font-medium">Signed in</th>
                <th className="px-3 py-2 font-medium">Last active</th>
                <th className="px-3 py-2 font-medium">Expires</th>
                <th className="px-5 py-2" />
              </tr>
            </thead>
            <tbody>
              {data.sessions.map((s) => {
                const current = s.id === data.current_session_id;
                return (
                  <tr key={s.id} className="border-b border-line last:border-0">
                    <td className="px-5 py-2.5">
                      {device(s.user_agent)} {current && <Badge tone="teal">this browser</Badge>}
                    </td>
                    <td className="px-3 py-2.5 font-mono text-xs text-ink-dim">{s.ip}</td>
                    <td className="px-3 py-2.5 text-ink-dim">{fmtEpoch(s.created)}</td>
                    <td className="px-3 py-2.5 text-ink-dim">{fmtEpoch(s.last_used)}</td>
                    <td className="px-3 py-2.5 text-ink-dim">{fmtEpoch(s.expires)}</td>
                    <td className="px-5 py-2.5 text-right">
                      {!current && (
                        <button className="px-2.5 py-1 text-xs" onClick={() => signOut(s.id)}>
                          Sign out
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
};

export default TwoFactorCard;
