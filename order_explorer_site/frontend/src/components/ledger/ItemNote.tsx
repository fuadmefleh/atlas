import React, { useState } from 'react';
import axios from 'axios';
import { setItemNote } from '../../api';
import { useToast } from '../../hooks/useToast';

/**
 * Your note on one purchase line: an item from an imported order, a bank charge,
 * or an item typed in for one. Shows the note (click to edit) or an "+ Note" button.
 */
const ItemNote: React.FC<{
  orderId?: string | null;
  /** The item's imported name (what order-item notes are keyed by). */
  itemName: string;
  itemId?: number | null;
  note?: string | null;
  onSaved: (note: string | null) => void;
  className?: string;
}> = ({ orderId, itemName, itemId, note, onSaved, className = '' }) => {
  const { showToast } = useToast();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(note ?? '');
  const [saving, setSaving] = useState(false);

  if (!orderId) return null;

  const save = async () => {
    const text = draft.trim();
    if (text === (note ?? '')) {
      setEditing(false);
      return;
    }
    setSaving(true);
    try {
      await setItemNote({ order_id: orderId, item_name: itemName, item_id: itemId ?? null, note: text });
      showToast(text ? 'Note saved' : 'Note removed', 'green');
      setEditing(false);
      onSaved(text || null);
    } catch (e) {
      const detail = axios.isAxiosError(e) ? (e.response?.data as { detail?: string })?.detail : undefined;
      showToast(`Couldn’t save note: ${detail || (e instanceof Error ? e.message : String(e))}`, 'red');
    } finally {
      setSaving(false);
    }
  };

  const open = (e: React.MouseEvent) => {
    e.stopPropagation();
    setDraft(note ?? '');
    setEditing(true);
  };

  if (editing) {
    return (
      <div className={`mt-1 flex w-full max-w-md flex-col gap-1 ${className}`} onClick={(e) => e.stopPropagation()}>
        <textarea
          autoFocus
          rows={2}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              save();
            }
            if (e.key === 'Escape') setEditing(false);
          }}
          placeholder="Note for this purchase (Enter saves, Shift+Enter for a new line)"
          className="w-full rounded-md border border-signal bg-surface px-2 py-1 text-xs text-ink outline-none"
        />
        <div className="flex items-center gap-2">
          <button type="button" disabled={saving} onClick={save} className="rounded-md bg-signal px-2 py-0.5 text-xs font-semibold text-white disabled:opacity-50">
            Save note
          </button>
          {note && (
            <button type="button" disabled={saving} onClick={() => { setDraft(''); void setItemNote({ order_id: orderId, item_name: itemName, item_id: itemId ?? null, note: '' }).then(() => { showToast('Note removed', 'green'); setEditing(false); onSaved(null); }); }} className="text-xs text-muted hover:text-alert-red">
              Remove
            </button>
          )}
          <button type="button" onClick={() => setEditing(false)} className="text-xs text-muted hover:text-ink">
            Cancel
          </button>
        </div>
      </div>
    );
  }
  if (note) {
    return (
      <button
        type="button"
        onClick={open}
        title="Edit note"
        className={`mt-0.5 block max-w-md whitespace-pre-wrap text-left text-xs italic text-ink-dim hover:text-ink ${className}`}
      >
        📝 {note}
      </button>
    );
  }
  return (
    <button type="button" onClick={open} className={`ml-1.5 rounded-md border border-dashed border-line px-1.5 py-0.5 text-[11px] text-muted hover:border-signal hover:text-ink ${className}`}>
      + Note
    </button>
  );
};

export default ItemNote;
