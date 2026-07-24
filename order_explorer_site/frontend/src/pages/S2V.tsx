import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  fetchS2VJobs, createS2VJob, deleteS2VJob,
  fetchS2VSubjects, createS2VSubject, deleteS2VSubject,
  chatMediaUrl,
} from '../chattyApi';
import type { S2VJob, S2VJobStatus, S2VResolution, S2VSubject } from '../chattyApi';
import PageHeader from '../components/ui/PageHeader';
import Card from '../components/ui/Card';
import Badge from '../components/ui/Badge';
import Spinner from '../components/ui/Spinner';
import EmptyState from '../components/ui/EmptyState';
import { useToast } from '../hooks/useToast';

const POLL_MS = 3000;
const RESOLUTIONS: S2VResolution[] = ['384', '448'];
const ACTIVE: S2VJobStatus[] = ['queued', 'starting_comfy', 'uploading', 'generating', 'downloading'];

const statusTone: Record<S2VJobStatus, 'neutral' | 'teal' | 'gold' | 'ember'> = {
  queued: 'neutral', starting_comfy: 'gold', uploading: 'gold',
  generating: 'teal', downloading: 'teal', completed: 'teal', failed: 'ember',
};
const statusLabel: Record<S2VJobStatus, string> = {
  queued: 'Queued', starting_comfy: 'Starting GPU', uploading: 'Uploading',
  generating: 'Generating', downloading: 'Downloading', completed: 'Ready', failed: 'Failed',
};

const S2V: React.FC = () => {
  const { showToast } = useToast();
  const [jobs, setJobs] = useState<S2VJob[]>([]);
  const [subjects, setSubjects] = useState<S2VSubject[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const [prompt, setPrompt] = useState('');
  const [resolution, setResolution] = useState<S2VResolution>('384');
  const [audioFile, setAudioFile] = useState<File | null>(null);
  const [imageFile, setImageFile] = useState<File | null>(null);
  const [subjectId, setSubjectId] = useState<string>('');
  const [submitting, setSubmitting] = useState(false);
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const [newSubjectName, setNewSubjectName] = useState('');
  const [newSubjectImage, setNewSubjectImage] = useState<File | null>(null);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const load = useCallback(async () => {
    try {
      const [j, s] = await Promise.all([fetchS2VJobs(), fetchS2VSubjects()]);
      setJobs(j); setSubjects(s); setError('');
    } catch {
      setError('Failed to load talking-video jobs');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const hasActive = jobs.some((j) => ACTIVE.includes(j.status));
  useEffect(() => {
    if (hasActive && !pollRef.current) {
      pollRef.current = setInterval(load, POLL_MS);
    } else if (!hasActive && pollRef.current) {
      clearInterval(pollRef.current); pollRef.current = null;
    }
    return () => { if (pollRef.current) { clearInterval(pollRef.current); pollRef.current = null; } };
  }, [hasActive, load]);

  const handleSubmit = async () => {
    if (!audioFile) { showToast('Add an audio clip first', 'red'); return; }
    if (!imageFile && !subjectId) { showToast('Upload an image or pick a subject', 'red'); return; }
    setSubmitting(true);
    try {
      const job = await createS2VJob({
        audio: audioFile, image: imageFile, subjectId: subjectId || null,
        prompt: prompt.trim(), resolution,
      });
      setJobs((prev) => [job, ...prev]);
      setPrompt(''); setAudioFile(null); setImageFile(null);
      showToast('Talking-video generation started', 'signal');
    } catch {
      showToast('Failed to submit job', 'red');
    } finally {
      setSubmitting(false);
    }
  };

  const handleDelete = async (id: string) => {
    if (!confirm('Delete this job?')) return;
    try {
      await deleteS2VJob(id);
      setJobs((prev) => prev.filter((j) => j.id !== id));
    } catch { showToast('Failed to delete', 'red'); }
  };

  const handleAddSubject = async () => {
    if (!newSubjectName.trim() || !newSubjectImage) {
      showToast('Name and image required', 'red'); return;
    }
    try {
      const s = await createS2VSubject(newSubjectName.trim(), newSubjectImage);
      setSubjects((prev) => [s, ...prev]);
      setNewSubjectName(''); setNewSubjectImage(null);
      showToast('Subject saved', 'signal');
    } catch { showToast('Failed to save subject', 'red'); }
  };

  const handleDeleteSubject = async (id: string) => {
    if (!confirm('Delete this subject?')) return;
    try {
      await deleteS2VSubject(id);
      setSubjects((prev) => prev.filter((s) => s.id !== id));
      if (subjectId === id) setSubjectId('');
    } catch { showToast('Failed to delete subject', 'red'); }
  };

  return (
    <div className="flex h-full flex-col">
      <div className="shrink-0 border-b border-line px-4 pt-4 md:px-6 md:pt-5">
        <PageHeader eyebrow="Assistant / Media" title="Talking Video (S2V)" />
      </div>

      <div className="flex-1 overflow-y-auto px-4 py-4 md:px-6">
        {error && (
          <div className="mb-4 rounded-lg border border-alert-red bg-alert-red/10 px-4 py-2.5 text-sm text-alert-red">
            {error}
            <button onClick={() => setError('')} className="ml-2 font-bold">×</button>
          </div>
        )}

        {/* Create form */}
        <Card className="mb-6">
          <div className="space-y-4">
            <div>
              <label className="mb-1.5 block text-xs font-medium text-ink-dim">Reference image</label>
              <input type="file" accept="image/*"
                     onChange={(e) => { setImageFile(e.target.files?.[0] ?? null); setSubjectId(''); }}
                     className="block w-full text-sm text-ink" />
              {subjects.length > 0 && (
                <div className="mt-2">
                  <span className="text-[11px] text-muted">…or pick a saved subject:</span>
                  <div className="mt-1 flex flex-wrap gap-2">
                    {subjects.map((s) => (
                      <button key={s.id}
                        onClick={() => { setSubjectId(s.id === subjectId ? '' : s.id); setImageFile(null); }}
                        className={`rounded-lg border px-3 py-1.5 text-xs ${
                          subjectId === s.id ? 'border-signal text-signal' : 'border-line text-ink-dim'}`}>
                        {s.name}
                      </button>
                    ))}
                  </div>
                </div>
              )}
            </div>

            <div>
              <label className="mb-1.5 block text-xs font-medium text-ink-dim">Audio clip</label>
              <input type="file" accept="audio/*"
                     onChange={(e) => setAudioFile(e.target.files?.[0] ?? null)}
                     className="block w-full text-sm text-ink" />
              <p className="mt-1 text-[11px] text-muted">
                The video length matches your audio (up to 60&nbsp;s). Longer
                clips take proportionally longer to render.
              </p>
            </div>

            <div>
              <label className="mb-1.5 block text-xs font-medium text-ink-dim">Prompt (optional — motion / scene)</label>
              <textarea value={prompt} onChange={(e) => setPrompt(e.target.value)} rows={2}
                placeholder="e.g. subject speaks to camera, subtle head movement, soft studio lighting"
                className="w-full resize-none rounded-lg border border-line bg-bg px-3.5 py-2.5 text-sm text-ink outline-none focus:border-signal" />
            </div>

            <div className="flex flex-wrap items-end gap-4">
              <div>
                <label className="mb-1.5 block text-xs font-medium text-ink-dim">Resolution</label>
                <select value={resolution} onChange={(e) => setResolution(e.target.value as S2VResolution)}
                  className="rounded-lg border border-line bg-bg px-3 py-2 text-sm text-ink outline-none focus:border-signal">
                  {RESOLUTIONS.map((r) => <option key={r} value={r}>{r} × {r}</option>)}
                </select>
              </div>
              <button onClick={handleSubmit} disabled={submitting || !audioFile || (!imageFile && !subjectId)}
                className="shrink-0 rounded-lg bg-signal px-5 py-2 text-sm font-semibold text-white hover:opacity-90 disabled:opacity-50">
                {submitting ? 'Submitting…' : 'Generate Talking Video'}
              </button>
            </div>
          </div>
        </Card>

        {/* Saved subjects manager */}
        <Card className="mb-6">
          <div className="mb-2 text-xs font-medium text-ink-dim">Saved subjects</div>
          <div className="flex flex-wrap items-end gap-3">
            <input type="text" value={newSubjectName} onChange={(e) => setNewSubjectName(e.target.value)}
              placeholder="Subject name"
              className="rounded-lg border border-line bg-bg px-3 py-2 text-sm text-ink outline-none focus:border-signal" />
            <input type="file" accept="image/*"
              onChange={(e) => setNewSubjectImage(e.target.files?.[0] ?? null)}
              className="text-sm text-ink" />
            <button onClick={handleAddSubject}
              className="rounded-lg border border-line px-4 py-2 text-sm text-ink hover:border-signal">Save subject</button>
          </div>
          {subjects.length > 0 && (
            <div className="mt-3 flex flex-wrap gap-2">
              {subjects.map((s) => (
                <span key={s.id} className="inline-flex items-center gap-2 rounded-lg border border-line px-3 py-1.5 text-xs text-ink-dim">
                  {s.name}
                  <button onClick={() => handleDeleteSubject(s.id)} className="text-muted hover:text-alert-red">×</button>
                </span>
              ))}
            </div>
          )}
        </Card>

        {/* Jobs list */}
        {loading ? (
          <div className="flex justify-center py-10"><Spinner label="Loading jobs…" /></div>
        ) : jobs.length === 0 ? (
          <EmptyState title="No talking videos yet"
            description="Upload a reference image and an audio clip above to generate your first one." />
        ) : (
          <div className="flex flex-col gap-3">
            {jobs.map((job) => (
              <Card key={job.id} className="overflow-hidden">
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0 flex-1">
                    <div className="mb-1 flex items-center gap-2">
                      <Badge tone={statusTone[job.status]}>{statusLabel[job.status]}</Badge>
                      {ACTIVE.includes(job.status) && <Spinner size="sm" />}
                    </div>
                    <p className="truncate text-sm text-ink">{job.prompt || '(no prompt)'}</p>
                    <div className="mt-1 text-[11px] text-muted">{job.resolution}</div>
                    {job.error && <p className="mt-1.5 text-xs text-alert-red">Error: {job.error}</p>}
                  </div>
                  <div className="flex shrink-0 items-center gap-1.5">
                    <button onClick={() => setExpandedId(expandedId === job.id ? null : job.id)}
                      className="rounded-lg p-1.5 text-muted hover:bg-surface-dim hover:text-ink">
                      {expandedId === job.id ? '▲' : '▼'}
                    </button>
                    <button onClick={() => handleDelete(job.id)}
                      className="rounded-lg p-1.5 text-muted hover:bg-surface-dim hover:text-alert-red">🗑</button>
                  </div>
                </div>
                {expandedId === job.id && job.status === 'completed' && job.url && (
                  <div className="mt-3 overflow-hidden rounded-lg bg-bg">
                    <video src={chatMediaUrl(job.url)} controls className="max-h-96 w-full" />
                  </div>
                )}
              </Card>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};

export default S2V;
