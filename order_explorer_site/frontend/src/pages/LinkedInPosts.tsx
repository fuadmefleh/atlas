import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  fetchLinkedInPostsStatus,
  fetchLinkedInStyle,
  learnLinkedInStyle,
  saveLinkedInProfile,
  fetchLinkedInTopics,
  saveLinkedInTopics,
  fetchLinkedInIdeas,
  suggestLinkedInIdeas,
  dismissLinkedInIdea,
  fetchLinkedInDrafts,
  draftLinkedInPost,
  updateLinkedInDraft,
  deleteLinkedInDraft,
  type LinkedInPostsStatus,
  type LinkedInIdea,
  type LinkedInDraft,
} from '../chattyApi';
import PageHeader from '../components/ui/PageHeader';
import Card from '../components/ui/Card';
import Badge from '../components/ui/Badge';
import EmptyState from '../components/ui/EmptyState';
import { useToast } from '../hooks/useToast';

const POLL_MS = 3000;

const SOURCE_TONE: Record<string, 'gold' | 'teal' | 'neutral'> = {
  signal: 'gold',
  topic: 'teal',
  original: 'neutral',
};
const SOURCE_LABEL: Record<string, string> = {
  signal: 'From your news',
  topic: 'Your topic',
  original: 'Fresh angle',
};

const formatDate = (iso: string | null): string => {
  if (!iso) return '';
  try {
    return new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
  } catch {
    return iso;
  }
};

// ── Style & topics settings ───────────────────────────────────────────────────

const StyleSettings: React.FC<{
  status: LinkedInPostsStatus | null;
  onChanged: () => void;
}> = ({ status, onChanged }) => {
  const { showToast } = useToast();
  const [examples, setExamples] = useState('');
  const [profile, setProfile] = useState('');
  const [topics, setTopics] = useState('');
  const [open, setOpen] = useState(false);

  const load = useCallback(async () => {
    try {
      const [s, t] = await Promise.all([fetchLinkedInStyle(), fetchLinkedInTopics()]);
      setExamples(s.examples);
      setProfile(s.profile);
      setTopics(t.join('\n'));
    } catch {
      /* best effort */
    }
  }, []);

  useEffect(() => { void load(); }, [load]);
  // When a style-learning run finishes, pull the freshly derived profile in.
  useEffect(() => { if (!status?.generating.style) void load(); }, [status?.generating.style, load]);

  const onLearn = async () => {
    if (!examples.trim()) { showToast('Paste at least one example post first', 'amber'); return; }
    try {
      await learnLinkedInStyle(examples);
      showToast('Atlas is studying your voice…', 'signal');
      onChanged();
    } catch (err) {
      showToast(err instanceof Error ? err.message : 'Could not start learning', 'red');
    }
  };

  const onSaveProfile = async () => {
    try {
      await saveLinkedInProfile(profile);
      showToast('Style profile saved', 'signal');
      onChanged();
    } catch (err) {
      showToast(err instanceof Error ? err.message : 'Save failed', 'red');
    }
  };

  const onSaveTopics = async () => {
    try {
      const list = topics.split('\n').map((t) => t.trim()).filter(Boolean);
      const saved = await saveLinkedInTopics(list);
      setTopics(saved.join('\n'));
      showToast('Topics saved', 'signal');
      onChanged();
    } catch (err) {
      showToast(err instanceof Error ? err.message : 'Save failed', 'red');
    }
  };

  return (
    <Card className="mb-6">
      <button
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center justify-between text-left"
      >
        <div>
          <h2 className="text-sm font-bold text-ink">Style &amp; topics</h2>
          <p className="mt-0.5 text-xs text-muted">
            {status?.has_style ? 'Voice learned' : 'No voice learned yet'}
            {' · '}
            {status?.topics_count ?? 0} topic{(status?.topics_count ?? 0) === 1 ? '' : 's'}
          </p>
        </div>
        <span className="text-sm text-muted">{open ? 'Hide' : 'Edit'}</span>
      </button>

      {open && (
        <div className="mt-4 flex flex-col gap-5 border-t border-line pt-4">
          <div className="flex flex-col gap-2">
            <label className="text-xs font-semibold uppercase tracking-wide text-muted">
              Your example posts
            </label>
            <p className="text-xs text-muted">
              Paste a handful of your own best LinkedIn posts, separated by a blank line.
              Atlas distills them into a reusable style profile.
            </p>
            <textarea
              value={examples}
              onChange={(e) => setExamples(e.target.value)}
              rows={8}
              placeholder="Paste 3–8 of your past posts here…"
              className="rounded-lg border border-line bg-transparent px-3 py-2 text-sm text-ink"
            />
            <div>
              <button
                onClick={onLearn}
                disabled={status?.generating.style}
                className="h-9 rounded-lg bg-signal px-4 text-sm font-bold text-white disabled:opacity-50"
              >
                {status?.generating.style ? 'Learning…' : 'Learn my style'}
              </button>
            </div>
          </div>

          <div className="flex flex-col gap-2">
            <label className="text-xs font-semibold uppercase tracking-wide text-muted">
              Derived style profile
            </label>
            <p className="text-xs text-muted">
              What Atlas will follow when drafting. Edit it directly to fine-tune.
            </p>
            <textarea
              value={profile}
              onChange={(e) => setProfile(e.target.value)}
              rows={8}
              placeholder="Learn your style above, or write your own guidance here."
              className="rounded-lg border border-line bg-transparent px-3 py-2 text-sm leading-relaxed text-ink"
            />
            <div>
              <button
                onClick={onSaveProfile}
                className="h-9 rounded-lg border border-line px-4 text-sm font-medium text-ink-dim"
              >
                Save profile
              </button>
            </div>
          </div>

          <div className="flex flex-col gap-2">
            <label className="text-xs font-semibold uppercase tracking-wide text-muted">
              Topics you care about
            </label>
            <p className="text-xs text-muted">One per line. Atlas draws post ideas from these.</p>
            <textarea
              value={topics}
              onChange={(e) => setTopics(e.target.value)}
              rows={5}
              placeholder={'AI agents\nE-commerce operations\nBuilding in public'}
              className="rounded-lg border border-line bg-transparent px-3 py-2 text-sm text-ink"
            />
            <div>
              <button
                onClick={onSaveTopics}
                className="h-9 rounded-lg border border-line px-4 text-sm font-medium text-ink-dim"
              >
                Save topics
              </button>
            </div>
          </div>
        </div>
      )}
    </Card>
  );
};

// ── Idea queue ────────────────────────────────────────────────────────────────

const IdeaCard: React.FC<{
  idea: LinkedInIdea;
  busy: boolean;
  onDraft: (idea: LinkedInIdea) => void;
  onDismiss: (idea: LinkedInIdea) => void;
}> = ({ idea, busy, onDraft, onDismiss }) => (
  <Card className="mb-3">
    <div className="flex items-start justify-between gap-2">
      <p className="text-sm font-semibold leading-snug text-ink">{idea.angle}</p>
        <Badge tone={SOURCE_TONE[idea.source] ?? 'neutral'}>{SOURCE_LABEL[idea.source] ?? idea.source}</Badge>
    </div>
    {idea.rationale && <p className="mt-1.5 text-xs leading-relaxed text-muted">{idea.rationale}</p>}
    <div className="mt-3 flex gap-2">
      <button
        onClick={() => onDraft(idea)}
        disabled={busy}
        className="h-8 rounded-lg bg-signal px-3 text-xs font-bold text-white disabled:opacity-50"
      >
        {busy ? 'Drafting…' : 'Draft it'}
      </button>
      <button
        onClick={() => onDismiss(idea)}
        className="h-8 rounded-lg border border-line px-3 text-xs font-medium text-ink-dim"
      >
        Dismiss
      </button>
    </div>
  </Card>
);

// ── Draft ─────────────────────────────────────────────────────────────────────

const DraftCard: React.FC<{
  draft: LinkedInDraft;
  onChanged: () => void;
}> = ({ draft, onChanged }) => {
  const { showToast } = useToast();
  const [editing, setEditing] = useState(false);
  const [body, setBody] = useState(draft.body);
  const [busy, setBusy] = useState(false);

  const onCopy = async () => {
    try {
      await navigator.clipboard.writeText(draft.body);
      showToast('Copied — paste it into LinkedIn', 'signal');
    } catch {
      showToast('Copy failed; select and copy manually', 'red');
    }
  };

  const onSave = async () => {
    setBusy(true);
    try {
      await updateLinkedInDraft(draft.id, body);
      showToast('Draft saved', 'signal');
      setEditing(false);
      onChanged();
    } catch (err) {
      showToast(err instanceof Error ? err.message : 'Save failed', 'red');
    } finally {
      setBusy(false);
    }
  };

  const onDelete = async () => {
    if (!window.confirm('Delete this draft?')) return;
    setBusy(true);
    try {
      await deleteLinkedInDraft(draft.id);
      showToast('Draft deleted', 'amber');
      onChanged();
    } catch (err) {
      showToast(err instanceof Error ? err.message : 'Delete failed', 'red');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card className="mb-3">
      {draft.angle && <p className="mb-2 text-xs italic text-muted">On: {draft.angle}</p>}
      {editing ? (
        <textarea
          value={body}
          onChange={(e) => setBody(e.target.value)}
          rows={12}
          className="w-full rounded-lg border border-line bg-transparent px-3 py-2 text-sm leading-relaxed text-ink"
        />
      ) : (
        <p className="whitespace-pre-wrap text-sm leading-relaxed text-ink">{draft.body}</p>
      )}
      <p className="mt-2 text-xs text-muted">Drafted {formatDate(draft.created_at)}</p>
      <div className="mt-3 flex flex-wrap gap-2">
        {editing ? (
          <>
            <button
              onClick={onSave}
              disabled={busy}
              className="h-9 rounded-lg bg-signal px-4 text-sm font-bold text-white disabled:opacity-50"
            >
              {busy ? 'Saving…' : 'Save'}
            </button>
            <button
              onClick={() => { setEditing(false); setBody(draft.body); }}
              className="h-9 rounded-lg border border-line px-4 text-sm font-medium text-ink-dim"
            >
              Cancel
            </button>
          </>
        ) : (
          <>
            <button
              onClick={onCopy}
              className="h-9 rounded-lg bg-signal px-4 text-sm font-bold text-white"
            >
              Copy
            </button>
            <button
              onClick={() => setEditing(true)}
              className="h-9 rounded-lg border border-line px-3 text-sm font-medium text-ink-dim"
            >
              Edit
            </button>
            <button
              onClick={onDelete}
              disabled={busy}
              className="h-9 rounded-lg border border-alert-red/40 px-3 text-sm font-semibold text-alert-red disabled:opacity-50"
            >
              Delete
            </button>
          </>
        )}
      </div>
    </Card>
  );
};

// ── Page ──────────────────────────────────────────────────────────────────────

const LinkedInPosts: React.FC = () => {
  const { showToast } = useToast();
  const [status, setStatus] = useState<LinkedInPostsStatus | null>(null);
  const [ideas, setIdeas] = useState<LinkedInIdea[]>([]);
  const [drafts, setDrafts] = useState<LinkedInDraft[]>([]);
  const [seed, setSeed] = useState('');
  const [loading, setLoading] = useState(true);
  const [draftingId, setDraftingId] = useState<string | null>(null);
  const pollRef = useRef<number | null>(null);
  const prevGen = useRef<{ ideas: boolean; draft: boolean }>({ ideas: false, draft: false });

  const loadAll = useCallback(async () => {
    try {
      const [i, d] = await Promise.all([fetchLinkedInIdeas(), fetchLinkedInDrafts()]);
      setIdeas(i);
      setDrafts(d);
    } catch (err) {
      showToast(err instanceof Error ? err.message : 'Failed to load', 'red');
    } finally {
      setLoading(false);
    }
  }, [showToast]);

  const loadStatus = useCallback(async () => {
    try {
      setStatus(await fetchLinkedInPostsStatus());
    } catch {
      /* best effort */
    }
  }, []);

  useEffect(() => { void loadAll(); void loadStatus(); }, [loadAll, loadStatus]);

  // Poll while any generation is in flight; refresh lists as each run settles.
  const anyGenerating = !!status && (status.generating.ideas || status.generating.draft || status.generating.style);
  useEffect(() => {
    if (!anyGenerating) {
      if (pollRef.current) { window.clearInterval(pollRef.current); pollRef.current = null; }
      return;
    }
    if (pollRef.current) return;
    pollRef.current = window.setInterval(async () => {
      const next = await fetchLinkedInPostsStatus();
      setStatus(next);
      const wasIdeas = prevGen.current.ideas;
      const wasDraft = prevGen.current.draft;
      if (wasIdeas && !next.generating.ideas) {
        if (next.generating.error) showToast(`Ideas failed: ${next.generating.error}`, 'red');
        else showToast('Fresh ideas added', 'signal');
        void loadAll();
      }
      if (wasDraft && !next.generating.draft) {
        setDraftingId(null);
        if (next.generating.error) showToast(`Draft failed: ${next.generating.error}`, 'red');
        else showToast('New draft ready', 'signal');
        void loadAll();
      }
      prevGen.current = { ideas: next.generating.ideas, draft: next.generating.draft };
    }, POLL_MS);
    return () => {
      if (pollRef.current) { window.clearInterval(pollRef.current); pollRef.current = null; }
    };
  }, [anyGenerating, loadAll, showToast]);

  const onSuggest = async () => {
    try {
      await suggestLinkedInIdeas(6);
      showToast('Atlas is thinking up ideas…', 'signal');
      prevGen.current.ideas = true;
      await loadStatus();
    } catch (err) {
      showToast(err instanceof Error ? err.message : 'Could not start', 'red');
    }
  };

  const onDraftFromIdea = async (idea: LinkedInIdea) => {
    try {
      setDraftingId(idea.id);
      await draftLinkedInPost({ idea_id: idea.id });
      showToast('Drafting a post in your voice…', 'signal');
      prevGen.current.draft = true;
      await loadStatus();
    } catch (err) {
      setDraftingId(null);
      showToast(err instanceof Error ? err.message : 'Could not start', 'red');
    }
  };

  const onDraftFromSeed = async () => {
    if (!seed.trim()) { showToast('Type something to write about first', 'amber'); return; }
    try {
      setDraftingId('seed');
      await draftLinkedInPost({ seed });
      showToast('Drafting a post in your voice…', 'signal');
      prevGen.current.draft = true;
      setSeed('');
      await loadStatus();
    } catch (err) {
      setDraftingId(null);
      showToast(err instanceof Error ? err.message : 'Could not start', 'red');
    }
  };

  const onDismissIdea = async (idea: LinkedInIdea) => {
    setIdeas((prev) => prev.filter((i) => i.id !== idea.id));
    try {
      await dismissLinkedInIdea(idea.id);
    } catch {
      void loadAll();
    }
  };

  const draftBusy = status?.generating.draft ?? false;

  return (
    <div className="mx-auto max-w-[1100px] px-4 py-6 md:px-6">
      <PageHeader
        eyebrow="Assistant / Writing"
        eyebrowColor="var(--signal)"
        title="Posts by Atlas"
        actions={
          <button
            onClick={onSuggest}
            disabled={status?.generating.ideas}
            className="h-9 rounded-lg bg-signal px-4 text-sm font-bold text-white disabled:opacity-50"
          >
            {status?.generating.ideas ? 'Thinking…' : 'Suggest ideas'}
          </button>
        }
      />

      <Card className="mb-6">
        <p className="text-sm leading-relaxed text-ink-dim">
          Atlas learns your voice from your past posts, keeps a queue of things worth posting about,
          and drafts full posts in your style. Everything stays here as a{' '}
          <span className="font-semibold text-ink">draft you copy into LinkedIn yourself</span> —
          nothing is ever posted automatically.
        </p>
      </Card>

      <StyleSettings status={status} onChanged={() => void loadStatus()} />

      {/* Free-form seed → draft */}
      <Card className="mb-8">
        <label className="text-xs font-semibold uppercase tracking-wide text-muted">
          Write about something specific
        </label>
        <div className="mt-2 flex flex-col gap-2 sm:flex-row">
          <input
            value={seed}
            onChange={(e) => setSeed(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter') void onDraftFromSeed(); }}
            placeholder="e.g. the lesson from our worst launch week"
            className="flex-1 rounded-lg border border-line bg-transparent px-3 py-2 text-sm text-ink"
          />
          <button
            onClick={onDraftFromSeed}
            disabled={draftBusy}
            className="h-10 shrink-0 rounded-lg bg-signal px-4 text-sm font-bold text-white disabled:opacity-50"
          >
            {draftingId === 'seed' && draftBusy ? 'Drafting…' : 'Draft it'}
          </button>
        </div>
      </Card>

      <div className="grid grid-cols-1 gap-8 lg:grid-cols-2">
        <div>
          <h2 className="mb-3 text-sm font-bold uppercase tracking-wide text-muted">
            Idea queue{ideas.length > 0 && ` (${ideas.length})`}
          </h2>
          {loading ? (
            <EmptyState title="Loading…" description="Fetching your ideas." />
          ) : ideas.length === 0 ? (
            <EmptyState
              title="No ideas yet"
              description="Add topics above and hit “Suggest ideas”, and Atlas will fill this queue."
            />
          ) : (
            ideas.map((idea) => (
              <IdeaCard
                key={idea.id}
                idea={idea}
                busy={draftBusy && draftingId === idea.id}
                onDraft={onDraftFromIdea}
                onDismiss={onDismissIdea}
              />
            ))
          )}
        </div>

        <div>
          <h2 className="mb-3 text-sm font-bold uppercase tracking-wide text-muted">
            Drafts{drafts.length > 0 && ` (${drafts.length})`}
          </h2>
          {loading ? (
            <EmptyState title="Loading…" description="Fetching your drafts." />
          ) : drafts.length === 0 ? (
            <EmptyState
              title="No drafts yet"
              description="Draft from an idea or write about something specific above."
            />
          ) : (
            drafts.map((draft) => (
              <DraftCard key={draft.id} draft={draft} onChanged={() => void loadAll()} />
            ))
          )}
        </div>
      </div>
    </div>
  );
};

export default LinkedInPosts;
