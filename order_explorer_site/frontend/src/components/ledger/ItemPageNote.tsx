import React, { useEffect, useState } from 'react';
import axios from 'axios';
import { fetchItemPageNote, saveItemPageNote } from '../../api';
import { useToast } from '../../hooks/useToast';

/** Your note about an item as a whole: shown under its title on the item page. */
const ItemPageNote: React.FC<{ name: string }> = ({ name }) => {
  const { showToast } = useToast();
  const [note, setNote] = useState<string | null>(null);
  const [draft, setDraft] = useState('');
  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let live = true;
    setEditing(false);
    fetchItemPageNote(name).then((n) => live && setNote(n)).catch(() => live && setNote(null));
    return () => {
      live = false;
    };
  }, [name]);

  const save = async (text: string) => {
    setSaving(true);
    try {
      const saved = await saveItemPageNote(name, text.trim());
      setNote(saved);
      setEditing(false);
      showToast(saved ? 'Note saved' : 'Note removed', 'green');
    } catch (e) {
      const detail = axios.isAxiosError(e) ? (e.response?.data as { detail?: string })?.detail : undefined;
      showToast(`Couldn’t save note: ${detail || (e instanceof Error ? e.message : String(e))}`, 'red');
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="mb-5 rounded-xl border border-line bg-surface px-4 py-3">
      <div className="mb-1.5 flex items-center justify-between">
        <span className="font-mono text-[11px] uppercase tracking-wider text-muted">Notes</span>
        {!editing && (
          <button
            type="button"
            onClick={() => {
              setDraft(note ?? '');
              setEditing(true);
            }}
            className="rounded-md border border-line px-2 py-0.5 text-xs text-ink-dim hover:border-signal hover:text-ink"
          >
            {note ? 'Edit' : '+ Add note'}
          </button>
        )}
      </div>
      {editing ? (
        <div className="flex flex-col gap-2">
          <textarea
            autoFocus
            rows={3}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) save(draft);
              if (e.key === 'Escape') setEditing(false);
            }}
            placeholder="Anything about this item: where it's cheapest, which size to buy, what it's for…"
            className="w-full rounded-md border border-signal bg-surface px-3 py-2 text-sm text-ink outline-none"
          />
          <div className="flex items-center gap-2">
            <button type="button" disabled={saving} onClick={() => save(draft)} className="rounded-md bg-signal px-3 py-1 text-xs font-semibold text-white disabled:opacity-50">
              Save note
            </button>
            {note && (
              <button type="button" disabled={saving} onClick={() => save('')} className="text-xs text-muted hover:text-alert-red">
                Remove
              </button>
            )}
            <button type="button" onClick={() => setEditing(false)} className="text-xs text-muted hover:text-ink">
              Cancel
            </button>
            <span className="ml-auto text-[11px] text-muted">Ctrl+Enter saves</span>
          </div>
        </div>
      ) : note ? (
        <p className="whitespace-pre-wrap text-sm text-ink">{note}</p>
      ) : (
        <p className="text-sm text-muted">No notes yet. Notes on single purchases are in the Note column of the purchase history below.</p>
      )}
    </div>
  );
};

export default ItemPageNote;
