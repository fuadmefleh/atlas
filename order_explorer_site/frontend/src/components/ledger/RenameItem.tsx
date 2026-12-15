import React, { useState } from 'react';
import axios from 'axios';
import { renameItem, renameItemEverywhere } from '../../api';
import { useToast } from '../../hooks/useToast';

/**
 * Rename an item: every purchase shown under ``current`` gets the new name,
 * whether it came from an imported order (kept as a rename the order data never
 * sees, so re-imports don't undo it), a bank charge or an item typed in for one.
 * ``originals`` (names it was imported under) enable "Use imported name".
 */
const RenameItem: React.FC<{
  current: string;
  originals?: string[];
  onRenamed: (newName: string) => void;
  compact?: boolean;
}> = ({ current, originals = [], onRenamed, compact }) => {
  const { showToast } = useToast();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(current);
  const [saving, setSaving] = useState(false);
  const renamed = originals.some((o) => o !== current);

  const save = async (name: string) => {
    setSaving(true);
    try {
      if (name.trim()) await renameItemEverywhere(current, name.trim());
      else for (const o of originals) await renameItem(o, '');
      const shown = name.trim() || (originals.length === 1 ? originals[0] : current);
      showToast(name.trim() ? `Renamed to “${shown}”` : `Back to “${shown}”`, 'green');
      setEditing(false);
      onRenamed(shown);
    } catch (e) {
      const detail = axios.isAxiosError(e) ? (e.response?.data as { detail?: string })?.detail : undefined;
      showToast(`Couldn’t rename: ${detail || (e instanceof Error ? e.message : String(e))}`, 'red');
    } finally {
      setSaving(false);
    }
  };

  if (!current) return null;
  if (!editing) {
    return (
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation();
          setDraft(current);
          setEditing(true);
        }}
        title={renamed ? `Imported as: ${originals.join(' / ')}` : 'Give this item a clearer name'}
        className={compact
          ? 'ml-1.5 rounded-md border border-line px-1.5 py-1 text-xs text-muted hover:border-signal hover:text-ink'
          : 'rounded-lg border border-line px-3 py-2 text-sm text-ink-dim hover:border-signal hover:text-ink'}
      >
        Rename
      </button>
    );
  }
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5" onClick={(e) => e.stopPropagation()}>
      <input
        autoFocus
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && draft.trim() && draft.trim() !== current) save(draft);
          if (e.key === 'Escape') setEditing(false);
        }}
        className={`${compact ? 'w-56 px-2 py-1 text-xs' : 'w-72 px-3 py-2 text-sm'} rounded-md border border-signal bg-surface text-ink outline-none`}
      />
      <button type="button" disabled={saving || !draft.trim() || draft.trim() === current} onClick={() => save(draft)} className="rounded-md bg-signal px-2 py-1 text-xs font-semibold text-white disabled:opacity-50">
        Save
      </button>
      {renamed && originals.length === 1 && (
        <button type="button" disabled={saving} onClick={() => save('')} className="text-xs text-muted hover:text-ink" title={`Imported as: ${originals[0]}`}>
          Use imported name
        </button>
      )}
      <button type="button" onClick={() => setEditing(false)} className="text-xs text-muted hover:text-ink">
        Cancel
      </button>
    </span>
  );
};

export default RenameItem;
