import React, { useCallback, useEffect, useRef, useState } from 'react';
import axios from 'axios';
import {
  addPersonPhoto,
  cameraClipUrl,
  cameraDescribe,
  cameraEventSnapshotUrl,
  cameraLiveHeartbeat,
  cameraLiveStart,
  cameraLiveStop,
  cameraRecordClip,
  cameraSnapshotUrl,
  deletePerson,
  enrollFromEvent,
  faceThumbUrl,
  fetchCameras,
  listPeople,
  type Camera,
  type CameraEvent,
  type CamerasOverview,
  type Person,
} from '../chattyApi';
import PageHeader from '../components/ui/PageHeader';
import Card from '../components/ui/Card';
import Badge from '../components/ui/Badge';
import Spinner from '../components/ui/Spinner';
import { useToast } from '../hooks/useToast';

const when = (s: number | null) => {
  if (!s) return 'never';
  const m = Math.round(Date.now() / 1000 - s) / 60;
  if (m < 1) return 'just now';
  if (m < 60) return `${Math.round(m)} min ago`;
  const h = m / 60;
  return h < 48 ? `${Math.round(h)} h ago` : `${Math.round(h / 24)} d ago`;
};
const clock = (s: number) =>
  new Date(s * 1000).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });

const Battery: React.FC<{ c: Camera }> = ({ c }) => {
  if (c.battery == null) return <span className="text-xs text-muted">wired</span>;
  const low = c.battery <= 15;
  return (
    <span className={`text-xs ${low ? 'text-alert-red' : 'text-muted'}`}>
      🔋 {c.battery}%{c.charging ? ' ⚡' : ''}
    </span>
  );
};

/** One camera tile. Shows the last saved frame; opens the live view on click. */
const CameraCard: React.FC<{ cam: Camera; onOpen: () => void }> = ({ cam, onOpen }) => {
  const hasSnap = cam.snapshot_ts != null;
  return (
    <Card padding={0} className="overflow-hidden">
      <button className="group relative block w-full border-0 bg-surface-dim p-0" onClick={onOpen}
        style={{ aspectRatio: '16 / 9' }}>
        {hasSnap ? (
          <img src={`${cameraEventSnapshotUrl(`${cam.serial}.jpg`)}&t=${Math.round(cam.snapshot_ts!)}`}
            alt={cam.name} className="h-full w-full object-cover" loading="lazy" />
        ) : (
          <div className="flex h-full w-full items-center justify-center text-sm text-muted">Tap to view</div>
        )}
        <span className="absolute left-2 top-2 flex items-center gap-1 rounded bg-black/55 px-2 py-0.5 text-xs font-medium text-white">
          {cam.name}
        </span>
        {cam.live && (
          <span className="absolute right-2 top-2 flex items-center gap-1 rounded bg-alert-red px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-white">
            ● live
          </span>
        )}
        <span className="absolute inset-0 hidden items-center justify-center bg-black/30 text-sm font-medium text-white group-hover:flex">
          ▶ Live view
        </span>
      </button>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2">
        <Battery c={cam} />
        {cam.battery != null && cam.battery <= 15 && <Badge tone="danger">charge soon</Badge>}
        {cam.motion_detection === false && <Badge tone="gold">motion off</Badge>}
        {!cam.enabled && <Badge tone="danger">disabled</Badge>}
        <span className="ml-auto text-xs text-muted">{when(cam.snapshot_ts)}</span>
      </div>
    </Card>
  );
};

/** Expanded live view: polls fresh frames while open, heartbeating to keep awake. */
const LiveView: React.FC<{ cam: Camera; onClose: () => void; onEvent: () => void; onPlayClip: (url: string) => void }> = ({ cam, onClose, onEvent, onPlayClip }) => {
  const [src, setSrc] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [status, setStatus] = useState('Waking camera…');
  const [desc, setDesc] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const { showToast } = useToast();
  const alive = useRef(true);

  const grab = useCallback(() => {
    // Swap to a fresh frame; onload/onerror drives the next poll.
    const next = cameraSnapshotUrl(cam.serial, { live: true, cacheBust: Date.now() });
    const img = new Image();
    img.onload = () => {
      if (!alive.current) return;
      setSrc(next);
      setLoading(false);
      setStatus('Live · refreshes every few seconds');
      setTimeout(() => alive.current && grab(), 1200);
    };
    img.onerror = () => {
      if (!alive.current) return;
      setStatus('Camera is waking or unreachable — retrying…');
      setTimeout(() => alive.current && grab(), 3000);
    };
    img.src = next;
  }, [cam.serial]);

  useEffect(() => {
    alive.current = true;
    cameraLiveStart(cam.serial).catch(() => {});
    grab();
    const hb = window.setInterval(() => cameraLiveHeartbeat(cam.serial).catch(() => {}), 10000);
    return () => {
      alive.current = false;
      window.clearInterval(hb);
      cameraLiveStop(cam.serial).catch(() => {});
    };
  }, [cam.serial, grab]);

  const record = async () => {
    setBusy(true);
    showToast('Recording a 20-second clip…', 'green');
    try {
      const { clip } = await cameraRecordClip(cam.serial);
      showToast('Clip saved', 'green');
      onEvent();
      if (clip) onPlayClip(cameraClipUrl(clip));
    } catch {
      showToast('Recording failed', 'red');
    } finally {
      setBusy(false);
    }
  };

  const describe = async () => {
    setBusy(true);
    setDesc('Atlas is looking…');
    try {
      setDesc((await cameraDescribe(cam.serial)).description);
    } catch {
      setDesc("Couldn't analyze the view.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4" onClick={onClose}>
      <div className="w-full max-w-4xl" onClick={(e) => e.stopPropagation()}>
        <Card padding={0} className="overflow-hidden">
          <div className="flex items-center gap-2 px-4 py-2.5">
            <span className="h-2 w-2 rounded-full bg-alert-red" />
            <h2 className="text-base">{cam.name}</h2>
            <span className="text-xs text-muted">{status}</span>
            <button className="ml-auto px-2.5 py-1 text-xs" onClick={onClose}>Close ✕</button>
          </div>
          <div className="relative bg-black" style={{ aspectRatio: '16 / 9' }}>
            {src && <img src={src} alt={cam.name} className="h-full w-full object-contain" />}
            {loading && (
              <div className="absolute inset-0 flex items-center justify-center text-sm text-white/80">
                <Spinner /> <span className="ml-2">{status}</span>
              </div>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2 px-4 py-3">
            <button className="px-3 py-1.5 text-sm" onClick={record} disabled={busy}>⏺ Record clip</button>
            <button className="px-3 py-1.5 text-sm" onClick={describe} disabled={busy}>✨ Ask Atlas what it sees</button>
            <span className="ml-auto"><Battery c={cam} /></span>
          </div>
          {desc && <p className="border-t border-line px-4 py-3 text-sm text-ink-dim">{desc}</p>}
        </Card>
      </div>
    </div>
  );
};

/** Enrolled people — reference photos Atlas matches person detections against. */
const PeoplePanel: React.FC = () => {
  const [people, setPeople] = useState<Person[] | null>(null);
  const [available, setAvailable] = useState(true);
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const { showToast } = useToast();
  const fileRef = useRef<HTMLInputElement>(null);

  const load = useCallback(() => {
    listPeople().then((d) => { setPeople(d.people); setAvailable(d.available); }).catch(() => setPeople([]));
  }, []);
  useEffect(() => { load(); }, [load]);

  const add = async () => {
    const who = name.trim();
    const file = fileRef.current?.files?.[0];
    if (!who || !file) { showToast('Enter a name and choose a photo', 'red'); return; }
    setBusy(true);
    try {
      await addPersonPhoto(who, file);
      showToast(`Added a photo for ${who}`, 'green');
      setName('');
      if (fileRef.current) fileRef.current.value = '';
      load();
    } catch (e) {
      const detail = axios.isAxiosError(e) ? (e.response?.data as { detail?: string })?.detail : undefined;
      showToast(detail || 'Could not add that photo', 'red');
    } finally {
      setBusy(false);
    }
  };

  const remove = async (who: string) => {
    if (!window.confirm(`Remove ${who} and all their reference photos?`)) return;
    try { await deletePerson(who); load(); } catch { showToast('Delete failed', 'red'); }
  };

  return (
    <Card className="mb-6">
      <div className="mb-3 flex items-center gap-2">
        <h2 className="text-base">People Atlas recognizes</h2>
        {!available && <Badge tone="gold">face recognition unavailable</Badge>}
      </div>
      {people && people.length > 0 ? (
        <div className="mb-4 flex flex-wrap gap-3">
          {people.map((p) => (
            <div key={p.name} className="w-24 text-center">
              <div className="aspect-square overflow-hidden rounded-lg bg-surface-dim">
                {p.photos[0] && (
                  <img src={faceThumbUrl(p.name, p.photos[0])} alt={p.name}
                    className="h-full w-full object-cover" loading="lazy" />
                )}
              </div>
              <div className="mt-1 truncate text-xs text-ink" title={p.name}>{p.name}</div>
              <div className="text-[11px] text-muted">{p.count} photo{p.count === 1 ? '' : 's'}</div>
              <button className="mt-0.5 text-[11px] text-alert-red" onClick={() => remove(p.name)}>remove</button>
            </div>
          ))}
        </div>
      ) : (
        <p className="mb-4 text-sm text-muted">
          No one enrolled yet. Add a clear photo of a face and Atlas will name them in person alerts.
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <input className="w-40 px-2 py-1 text-sm" placeholder="Name" value={name}
          onChange={(e) => setName(e.target.value)} disabled={busy || !available} />
        <input ref={fileRef} type="file" accept="image/*" className="text-xs" disabled={busy || !available} />
        <button className="px-3 py-1.5 text-sm" onClick={add} disabled={busy || !available}>Add person</button>
      </div>
      <p className="mt-2 text-xs text-muted">Faces stay on this machine — they're never sent to any outside service.</p>
    </Card>
  );
};

/** In-page video player for a saved clip — plays inline, never downloads. */
const ClipView: React.FC<{ url: string; onClose: () => void }> = ({ url, onClose }) => (
  <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4" onClick={onClose}>
    <div className="w-full max-w-4xl" onClick={(e) => e.stopPropagation()}>
      <Card padding={0} className="overflow-hidden">
        <div className="flex items-center gap-2 px-4 py-2.5">
          <h2 className="text-base">Clip</h2>
          <button className="ml-auto px-2.5 py-1 text-xs" onClick={onClose}>Close ✕</button>
        </div>
        <video src={url} controls autoPlay playsInline className="block max-h-[70vh] w-full bg-black" />
      </Card>
    </div>
  </div>
);

const Cameras: React.FC = () => {
  const [data, setData] = useState<CamerasOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<Camera | null>(null);
  const [clip, setClip] = useState<string | null>(null);
  const { showToast } = useToast();

  const load = useCallback(() => {
    fetchCameras().then((d) => { setData(d); setError(null); }).catch(() => setError("Couldn't load cameras."));
  }, []);

  const enroll = useCallback(async (e: CameraEvent) => {
    const who = window.prompt('Enroll this face as which person?');
    if (!who || !who.trim()) return;
    try {
      await enrollFromEvent(who.trim(), e.id);
      showToast(`Added this face to ${who.trim()}`, 'green');
    } catch (err) {
      const detail = axios.isAxiosError(err) ? (err.response?.data as { detail?: string })?.detail : undefined;
      showToast(detail || 'Could not enroll that face', 'red');
    }
  }, [showToast]);

  useEffect(() => {
    load();
    const t = window.setInterval(load, 30000);
    return () => window.clearInterval(t);
  }, [load]);

  if (!data) {
    return (
      <div className="mx-auto max-w-6xl">
        <PageHeader eyebrow="Home / Cameras" title="Cameras" />
        {error ? <div className="text-sm text-alert-red">{error}</div> : <Spinner />}
      </div>
    );
  }

  const events: CameraEvent[] = data.events || [];

  return (
    <div className="mx-auto max-w-6xl">
      <PageHeader eyebrow="Home / Cameras" title="Cameras" />

      {!data.connected && (
        <Card className="mb-5 border-alert-amber">
          <p className="text-sm text-ink-dim">
            Not connected to the eufy service{data.error ? ` (${data.error})` : ''}. Live view and alerts are paused;
            it retries automatically.
          </p>
        </Card>
      )}

      <div className="mb-6 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {data.cameras.map((c) => <CameraCard key={c.serial} cam={c} onOpen={() => setOpen(c)} />)}
      </div>

      <PeoplePanel />

      <h2 className="mb-2 text-base">Recent activity</h2>
      {events.length === 0 ? (
        <p className="text-sm text-muted">No events yet. Motion, people and doorbell rings will show up here.</p>
      ) : (
        <Card padding={0}>
          <ul className="divide-y divide-line">
            {events.map((e) => (
              <li key={e.id} className="flex items-center gap-3 px-4 py-2.5">
                {e.snapshot ? (
                  <a href={cameraEventSnapshotUrl(e.snapshot)} target="_blank" rel="noreferrer">
                    <img src={cameraEventSnapshotUrl(e.snapshot)} alt={e.kind}
                      className="h-12 w-20 rounded object-cover" loading="lazy" />
                  </a>
                ) : (
                  <div className="h-12 w-20 rounded bg-surface-dim" />
                )}
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5 text-sm text-ink">
                    <span className="font-medium">{e.camera}</span>
                    <Badge tone={e.kind.toLowerCase().includes('person') || e.kind.includes('Unknown') ? 'danger' : 'gold'}>
                      {e.kind}
                    </Badge>
                    {e.who && <span className="text-xs font-medium text-ink">· 👤 {e.who}</span>}
                  </div>
                  <div className="text-xs text-muted">{clock(e.ts)}</div>
                </div>
                <div className="ml-auto flex items-center gap-2">
                  {e.snapshot && (e.kind.toLowerCase().includes('person') || e.kind.includes('Unknown')) && (
                    <button className="px-2 py-1 text-xs" onClick={() => enroll(e)}>+ Add to a person</button>
                  )}
                  {e.clip && (
                    <button className="px-2.5 py-1 text-xs" onClick={() => setClip(cameraClipUrl(e.clip))}>
                      ▶ Clip
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </Card>
      )}

      <p className="mt-4 text-xs text-muted">
        These are battery cameras, so there's no always-on feed — Atlas wakes a camera to grab a frame or clip, then lets
        it sleep. Motion and doorbell events wake it automatically and send a Telegram alert.
      </p>

      {open && <LiveView cam={open} onClose={() => setOpen(null)} onEvent={load} onPlayClip={setClip} />}
      {clip && <ClipView url={clip} onClose={() => setClip(null)} />}
    </div>
  );
};

export default Cameras;
