import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  fetchImageGenJobs, createImageGenJob, deleteImageGenJob,
  fetchImageGenSubjects, createImageGenSubject, deleteImageGenSubject,
  chatMediaUrl,
} from '../chattyApi';
import type {
  ImageGenJob, ImageGenJobStatus, ImageGenResolution, ImageGenSubject,
} from '../chattyApi';
import PageHeader from '../components/ui/PageHeader';
import Card from '../components/ui/Card';
import Badge from '../components/ui/Badge';
import Spinner from '../components/ui/Spinner';
import EmptyState from '../components/ui/EmptyState';
import { useToast } from '../hooks/useToast';

const POLL_MS = 3000;
const RESOLUTIONS: { value: ImageGenResolution; label: string }[] = [
  { value: '1024x1024', label: '1024 × 1024 · Square' },
  { value: '1024x1536', label: '1024 × 1536 · Portrait' },
  { value: '1536x1024', label: '1536 × 1024 · Landscape' },
];
const ACTIVE: ImageGenJobStatus[] = ['queued', 'starting_comfy', 'uploading', 'generating', 'downloading'];

const statusTone: Record<ImageGenJobStatus, 'neutral' | 'teal' | 'gold' | 'ember'> = {
  queued: 'neutral', starting_comfy: 'gold', uploading: 'gold',
  generating: 'teal', downloading: 'teal', completed: 'teal', failed: 'ember',
};
const statusLabel: Record<ImageGenJobStatus, string> = {
  queued: 'Queued', starting_comfy: 'Starting GPU', uploading: 'Uploading',
  generating: 'Generating', downloading: 'Downloading', completed: 'Ready', failed: 'Failed',
};

const ImageGen: React.FC = () => {
  const { showToast } = useToast();
  const [jobs, setJobs] = useState<ImageGenJob[]>([]);
  const [subjects, setSubjects] = useState<ImageGenSubject[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const [prompt, setPrompt] = useState('');
  const [resolution, setResolution] = useState<ImageGenResolution>('1024x1024');
  const [imageFile, setImageFile] = useState<File | null>(null);
  const [subjectId, setSubjectId] = useState<string>('');
  const [seed, setSeed] = useState<string>('');
  const [submitting, setSubmitting] = useState(false);
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const [newSubjectName, setNewSubjectName] = useState('');
  const [newSubjectImage, setNewSubjectImage] = useState<File | null>(null);
  const pollRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const load = useCallback(async () => {
    try {
      const [j, s] = await Promise.all([fetchImageGenJobs(), fetchImageGenSubjects()]);
      setJobs(j); setSubjects(s); setError('');
    } catch {
      setError('Failed to load image-generation jobs');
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
    if (!prompt.trim()) { showToast('Enter a prompt first', 'red'); return; }
    setSubmitting(true);
    try {
      const parsedSeed = seed.trim() === '' ? null : Number(seed.trim());
      if (parsedSeed != null && !Number.isFinite(parsedSeed)) {
        showToast('Seed must be a number', 'red'); setSubmitting(false); return;
      }
      const job = await createImageGenJob({
        prompt: prompt.trim(), resolution,
        image: imageFile, subjectId: subjectId || null, seed: parsedSeed,
      });
      setJobs((prev) => [job, ...prev]);
      setPrompt(''); setImageFile(null); setSubjectId('');
      showToast('Image generation started', 'signal');
    } catch {
      showToast('Failed to submit job', 'red');
    } finally {
      setSubmitting(false);
    }
  };

  const handleDelete = async (id: string) => {
    if (!confirm('Delete this job?')) return;
    try {
      await deleteImageGenJob(id);
      setJobs((prev) => prev.filter((j) => j.id !== id));
    } catch { showToast('Failed to delete', 'red'); }
  };

  const handleAddSubject = async () => {
    if (!newSubjectName.trim() || !newSubjectImage) {
      showToast('Name and image required', 'red'); return;
    }
    try {
      const s = await createImageGenSubject(newSubjectName.trim(), newSubjectImage);
      setSubjects((prev) => [s, ...prev]);
      setNewSubjectName(''); setNewSubjectImage(null);
      showToast('Reference saved', 'signal');
    } catch { showToast('Failed to save reference', 'red'); }
  };

  const handleDeleteSubject = async (id: string) => {
    if (!confirm('Delete this reference?')) return;
    try {
      await deleteImageGenSubject(id);
      setSubjects((prev) => prev.filter((s) => s.id !== id));
      if (subjectId === id) setSubjectId('');
    } catch { showToast('Failed to delete reference', 'red'); }
  };

  return (
    <div className="flex h-full flex-col">
      <div className="shrink-0 border-b border-line px-4 pt-4 md:px-6 md:pt-5">
        <PageHeader eyebrow="Assistant / Media" title="Image Generation" />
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
              <label className="mb-1.5 block text-xs font-medium text-ink-dim">Prompt</label>
              <textarea value={prompt} onChange={(e) => setPrompt(e.target.value)} rows={3}
                placeholder="e.g. a photoreal portrait of a red fox in a misty pine forest, golden hour, shallow depth of field"
                className="w-full resize-none rounded-lg border border-line bg-bg px-3.5 py-2.5 text-sm text-ink outline-none focus:border-signal" />
            </div>

            <div>
              <label className="mb-1.5 block text-xs font-medium text-ink-dim">
                Reference image (optional — edit / restyle / keep a character consistent)
              </label>
              <input type="file" accept="image/*"
                     onChange={(e) => { setImageFile(e.target.files?.[0] ?? null); setSubjectId(''); }}
                     className="block w-full text-sm text-ink" />
              {subjects.length > 0 && (
                <div className="mt-2">
                  <span className="text-[11px] text-muted">…or pick a saved reference:</span>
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

            <div className="flex flex-wrap items-end gap-4">
              <div>
                <label className="mb-1.5 block text-xs font-medium text-ink-dim">Resolution</label>
                <select value={resolution} onChange={(e) => setResolution(e.target.value as ImageGenResolution)}
                  className="rounded-lg border border-line bg-bg px-3 py-2 text-sm text-ink outline-none focus:border-signal">
                  {RESOLUTIONS.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
                </select>
              </div>
              <div>
                <label className="mb-1.5 block text-xs font-medium text-ink-dim">Seed (optional)</label>
                <input type="text" inputMode="numeric" value={seed} onChange={(e) => setSeed(e.target.value)}
                  placeholder="random"
                  className="w-28 rounded-lg border border-line bg-bg px-3 py-2 text-sm text-ink outline-none focus:border-signal" />
              </div>
              <button onClick={handleSubmit} disabled={submitting || !prompt.trim()}
                className="shrink-0 rounded-lg bg-signal px-5 py-2 text-sm font-semibold text-white hover:opacity-90 disabled:opacity-50">
                {submitting ? 'Submitting…' : 'Generate Image'}
              </button>
            </div>
            <p className="text-[11px] text-muted">
              Runs FLUX.2&nbsp;[klein] on the GPU box. The first image after an idle
              period briefly pauses the resident chat model to free the GPU.
            </p>
          </div>
        </Card>

        {/* Saved references manager */}
        <Card className="mb-6">
          <div className="mb-2 text-xs font-medium text-ink-dim">Saved references</div>
          <div className="flex flex-wrap items-end gap-3">
            <input type="text" value={newSubjectName} onChange={(e) => setNewSubjectName(e.target.value)}
              placeholder="Reference name"
              className="rounded-lg border border-line bg-bg px-3 py-2 text-sm text-ink outline-none focus:border-signal" />
            <input type="file" accept="image/*"
              onChange={(e) => setNewSubjectImage(e.target.files?.[0] ?? null)}
              className="text-sm text-ink" />
            <button onClick={handleAddSubject}
              className="rounded-lg border border-line px-4 py-2 text-sm text-ink hover:border-signal">Save reference</button>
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
          <EmptyState title="No images yet"
            description="Enter a prompt above (optionally with a reference image) to generate your first one." />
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
                    <div className="mt-1 text-[11px] text-muted">
                      {job.resolution}{job.seed != null ? ` · seed ${job.seed}` : ''}
                    </div>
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
                    <img src={chatMediaUrl(job.url)} alt={job.prompt}
                         className="max-h-[32rem] w-full object-contain" />
                    <div className="p-2">
                      <a href={chatMediaUrl(job.url)} download
                         className="text-xs text-signal hover:underline">Download image</a>
                    </div>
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

export default ImageGen;
