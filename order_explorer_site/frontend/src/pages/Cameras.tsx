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
  deletePersonPhoto,
  enrollFromEvent,
  faceThumbUrl,
  fetchCameras,
  listPeople,
  renamePerson,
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
/** Curate one person: their reference photos (grid + delete), add more, rename. */
const PersonDetailModal: React.FC<{ person: Person; onClose: () => void; onChange: () => void }> = ({ person, onClose, onChange }) => {
  const { showToast } = useToast();
  const [busy, setBusy] = useState(false);
  const [newName, setNewName] = useState(person.name);
  const addRef = useRef<HTMLInputElement>(null);

  const addPhotos = async () => {
    const files = addRef.current?.files;
    if (!files || files.length === 0) return;
    setBusy(true);
    let ok = 0; let fail = 0;
    for (const f of Array.from(files)) {
      try { await addPersonPhoto(person.name, f); ok += 1; } catch { fail += 1; }
    }
    if (addRef.current) addRef.current.value = '';
    setBusy(false);
    showToast(`Added ${ok} photo${ok === 1 ? '' : 's'}${fail ? `, ${fail} rejected (need one clear face)` : ''}`,
      fail && !ok ? 'red' : 'green');
    onChange();
  };

  const removePhoto = async (fn: string) => {
    if (!window.confirm('Remove this reference photo?')) return;
    try { await deletePersonPhoto(person.name, fn); onChange(); } catch { showToast('Delete failed', 'red'); }
  };

  const doRename = async () => {
    const nn = newName.trim();
    if (!nn || nn === person.name) return;
    setBusy(true);
    try {
      await renamePerson(person.name, nn);
      showToast(`Renamed to ${nn}`, 'green');
      onChange();
      onClose();
    } catch (e) {
      const detail = axios.isAxiosError(e) ? (e.response?.data as { detail?: string })?.detail : undefined;
      showToast(detail || 'Rename failed', 'red');
    } finally {
      setBusy(false);
    }
  };

  const removePerson = async () => {
    if (!window.confirm(`Remove ${person.name} and all their reference photos?`)) return;
    try { await deletePerson(person.name); onChange(); onClose(); } catch { showToast('Delete failed', 'red'); }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4" onClick={onClose}>
      <div className="w-full max-w-2xl" onClick={(e) => e.stopPropagation()}>
        <Card padding={0} className="overflow-hidden">
          <div className="flex items-center gap-2 px-4 py-2.5">
            <input className="w-56 px-2 py-1 text-sm" value={newName} disabled={busy}
              onChange={(e) => setNewName(e.target.value)} aria-label="Person name" />
            <button className="px-2.5 py-1 text-xs" onClick={doRename}
              disabled={busy || !newName.trim() || newName.trim() === person.name}>Rename</button>
            <button className="ml-auto px-2.5 py-1 text-xs" onClick={onClose}>Close ✕</button>
          </div>
          <div className="max-h-[60vh] overflow-y-auto px-4 pb-4">
            {person.photos.length === 0 ? (
              <p className="py-6 text-center text-sm text-muted">No reference photos yet.</p>
            ) : (
              <div className="grid grid-cols-3 gap-3 sm:grid-cols-4">
                {person.photos.map((fn) => (
                  <div key={fn} className="group relative aspect-square overflow-hidden rounded-lg bg-surface-dim">
                    <img src={faceThumbUrl(person.name, fn)} alt="" className="h-full w-full object-cover" loading="lazy" />
                    <button
                      className="absolute right-1 top-1 rounded bg-black/60 px-1.5 py-0.5 text-[11px] text-white opacity-0 transition group-hover:opacity-100"
                      onClick={() => removePhoto(fn)} title="Remove this photo">✕</button>
                  </div>
                ))}
              </div>
            )}
            <div className="mt-4 flex flex-wrap items-center gap-2">
              <input ref={addRef} type="file" accept="image/*" multiple className="text-xs" disabled={busy} />
              <button className="px-3 py-1.5 text-sm" onClick={addPhotos} disabled={busy}>Add photos</button>
              <button className="ml-auto px-2.5 py-1 text-xs text-alert-red" onClick={removePerson} disabled={busy}>
                Remove person
              </button>
            </div>
            <p className="mt-2 text-xs text-muted">More varied photos (angles, lighting) improve recognition. Faces stay on this machine.</p>
          </div>
        </Card>
      </div>
    </div>
  );
};

/** Pick which person a detected face belongs to — existing person or a new name. */
const EnrollModal: React.FC<{ event: CameraEvent; onClose: () => void; onDone: () => void }> = ({ event, onClose, onDone }) => {
  const { showToast } = useToast();
  const [people, setPeople] = useState<Person[]>([]);
  const [newName, setNewName] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => { listPeople().then((d) => setPeople(d.people)).catch(() => setPeople([])); }, []);

  const enroll = async (who: string) => {
    const n = who.trim();
    if (!n) return;
    setBusy(true);
    try {
      await enrollFromEvent(n, event.id);
      showToast(`Added this face to ${n}`, 'green');
      onDone();
      onClose();
    } catch (e) {
      const detail = axios.isAxiosError(e) ? (e.response?.data as { detail?: string })?.detail : undefined;
      showToast(detail || 'Could not use that face', 'red');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4" onClick={onClose}>
      <div className="w-full max-w-md" onClick={(e) => e.stopPropagation()}>
        <Card padding={0} className="overflow-hidden">
          <div className="flex items-center gap-2 px-4 py-2.5">
            <h2 className="text-base">Use this face as a reference</h2>
            <button className="ml-auto px-2.5 py-1 text-xs" onClick={onClose}>Close ✕</button>
          </div>
          <div className="px-4 pb-4">
            {event.snapshot && (
              <img src={cameraEventSnapshotUrl(event.snapshot)} alt=""
                className="mb-3 h-40 w-full rounded object-cover" />
            )}
            {people.length > 0 && (
              <>
                <p className="mb-1.5 text-xs text-muted">Add to an existing person:</p>
                <div className="mb-3 flex flex-wrap gap-2">
                  {people.map((p) => (
                    <button key={p.name} className="px-2.5 py-1 text-xs" disabled={busy}
                      onClick={() => enroll(p.name)}>{p.name}</button>
                  ))}
                </div>
              </>
            )}
            <p className="mb-1.5 text-xs text-muted">Or create a new person:</p>
            <div className="flex items-center gap-2">
              <input className="flex-1 px-2 py-1 text-sm" placeholder="New name" value={newName} disabled={busy}
                onChange={(e) => setNewName(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter') enroll(newName); }} />
              <button className="px-3 py-1.5 text-sm" onClick={() => enroll(newName)} disabled={busy || !newName.trim()}>Add</button>
            </div>
            <p className="mt-2 text-xs text-muted">Atlas saves just the cropped face.</p>
          </div>
        </Card>
      </div>
    </div>
  );
};

const PeoplePanel: React.FC<{ people: Person[] | null; available: boolean; onRefresh: () => void }> = ({ people, available, onRefresh }) => {
  const [selectedName, setSelectedName] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const { showToast } = useToast();
  const fileRef = useRef<HTMLInputElement>(null);

  const load = onRefresh;
  const selected = people?.find((p) => p.name === selectedName) ?? null;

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

  return (
    <Card className="mb-6">
      <div className="mb-3 flex items-center gap-2">
        <h2 className="text-base">People Atlas recognizes</h2>
        {!available && <Badge tone="gold">face recognition unavailable</Badge>}
      </div>
      {people && people.length > 0 ? (
        <div className="mb-4 flex flex-wrap gap-3">
          {people.map((p) => (
            <button key={p.name} className="w-24 rounded-lg p-0 text-center hover:bg-surface-dim"
              onClick={() => setSelectedName(p.name)} title={`Manage ${p.name}`}>
              <div className="aspect-square overflow-hidden rounded-lg bg-surface-dim">
                {p.photos[0] && (
                  <img src={faceThumbUrl(p.name, p.photos[0])} alt={p.name}
                    className="h-full w-full object-cover" loading="lazy" />
                )}
              </div>
              <div className="mt-1 truncate px-1 text-xs text-ink">{p.name}</div>
              <div className="text-[11px] text-muted">{p.count} photo{p.count === 1 ? '' : 's'}</div>
            </button>
          ))}
        </div>
      ) : (
        <p className="mb-4 text-sm text-muted">
          No one enrolled yet. Add a clear photo of a face and Atlas will name them in person alerts.
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <input className="w-40 px-2 py-1 text-sm" placeholder="New person's name" value={name}
          onChange={(e) => setName(e.target.value)} disabled={busy || !available} />
        <input ref={fileRef} type="file" accept="image/*" className="text-xs" disabled={busy || !available} />
        <button className="px-3 py-1.5 text-sm" onClick={add} disabled={busy || !available}>Add person</button>
      </div>
      <p className="mt-2 text-xs text-muted">Tap a person to add, curate or rename their photos. Faces stay on this machine — never sent to any outside service.</p>
      {selected && (
        <PersonDetailModal person={selected} onClose={() => setSelectedName(null)} onChange={load} />
      )}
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
  const [enrollEvent, setEnrollEvent] = useState<CameraEvent | null>(null);
  const [people, setPeople] = useState<Person[] | null>(null);
  const [peopleAvailable, setPeopleAvailable] = useState(true);

  const load = useCallback(() => {
    fetchCameras().then((d) => { setData(d); setError(null); }).catch(() => setError("Couldn't load cameras."));
  }, []);

  const loadPeople = useCallback(() => {
    listPeople().then((d) => { setPeople(d.people); setPeopleAvailable(d.available); }).catch(() => setPeople([]));
  }, []);

  useEffect(() => {
    load();
    loadPeople();
    const t = window.setInterval(load, 30000);
    return () => window.clearInterval(t);
  }, [load, loadPeople]);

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

      <PeoplePanel people={people} available={peopleAvailable} onRefresh={loadPeople} />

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
                    <button className="px-2 py-1 text-xs" onClick={() => setEnrollEvent(e)}>+ Add to a person</button>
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
      {enrollEvent && <EnrollModal event={enrollEvent} onClose={() => setEnrollEvent(null)} onDone={() => { load(); loadPeople(); }} />}
    </div>
  );
};

export default Cameras;
