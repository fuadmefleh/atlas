# Notes by Atlas — learning from rejections

## Goal

The "Notes by Atlas" autonomous writer should learn from drafts the human
rejects, so future drafts drift toward the kind of post the user actually wants
to publish. Today, **Reject** simply `DELETE`s the draft from the `chatty-notes`
sidecar and the signal is lost; the only feedback into generation is the list of
recent *published* titles (anti-repetition).

## Decisions (from brainstorming)

- **Signal captured:** the rejected draft's title/excerpt plus an *optional*
  free-text reason ("why not?"). Skipping the reason still records the rejection.
- **How it feeds back:** raw examples injected straight into the generation
  prompt — no distilled preference doc, no extra LLM calls.
- **Visibility:** a collapsible "Learning from rejections" section on the review
  page lists past rejections and lets the user prune any one of them.
- **N recent rejections in prompt:** 10 (config knob).
- **Reject still deletes** the post from the blog exactly as today; we capture
  title/excerpt/reason first. No hidden archive of full post bodies.

## Non-goals

- No distilled/summarized preference profile (explicitly deferred; raw examples
  only).
- No change to the publish path. The design guarantee is preserved:
  autonomous generation only ever calls `create_post(publish=False)`; the sole
  publish path remains the human click on `POST /posts/{id}/publish`.
- No storage of full rejected post bodies — only title, excerpt, reason.

## Architecture

### Storage — `data/blog_rejections.json`

The sidecar deletes rejected posts, so the learning signal must persist on the
Python side. A local JSON file mirrors the existing `data/blog_state.json`
idiom (and the LinkedIn writer's local JSON). Shape: a JSON list of records,
newest last (or newest first — `recent()` normalizes), each:

```json
{
  "id": "<sidecar post id>",
  "title": "...",
  "excerpt": "...",
  "reason": "optional user text, may be empty",
  "rejected_at": "2026-07-23T12:34:56"
}
```

### New module — `src/managers/blog_rejections.py`

Owns the rejection store; kept separate from `blog_writer` so boundaries stay
clean and it is independently testable. Public functions:

- `record(post: dict, reason: str) -> dict` — append a record built from the
  post's `id`/`title`/`excerpt` and the reason (stripped; may be empty). Dedups
  by `id` (a re-record replaces the prior entry). Stamps `rejected_at` = now.
- `recent(n: int) -> list[dict]` — the n most recent records, newest first.
- `all() -> list[dict]` — every record, newest first.
- `remove(post_id: str) -> bool` — drop the record with that id; returns whether
  one was removed.

File path comes from `config.BLOG_REJECTIONS_FILE`. Load tolerates a missing or
corrupt file (returns `[]`), matching `blog_writer._load_state`.

### Config — `src/web/config.py`

- `BLOG_REJECTIONS_FILE` — `data/blog_rejections.json` (alongside
  `BLOG_STATE_FILE`).
- `BLOG_REJECTION_CONTEXT_COUNT` — int, default `10`; how many recent
  rejections are injected into the generation prompt.

### Reject flow — `src/web/routers/blog.py`

New endpoint `POST /api/chatty/blog/posts/{post_id}/reject` with body
`{ "reason": Optional[str] }`:

1. `get_post(post_id)` from the sidecar (server-side, so title/excerpt are
   trusted, not client-supplied).
2. `delete_post(post_id)` on the sidecar.
3. **Only on successful delete**, `blog_rejections.record(post, reason)`.

Ordering rationale: recording only after a successful delete guarantees the
store never lists a post that is still live on the blog. A sidecar error at
step 1 or 2 surfaces as an `HTTPException` (via the existing `_translate`) and
nothing is recorded.

Two more endpoints for the history UI:

- `GET /api/chatty/blog/rejections` → `blog_rejections.all()`.
- `DELETE /api/chatty/blog/rejections/{post_id}` → `blog_rejections.remove(id)`;
  returns `{ "removed": bool }`.

The existing `DELETE /posts/{post_id}` endpoint stays as-is (used for published
post cleanup); only the frontend's reject action repoints to the new endpoint.

### Generation — `src/managers/blog_writer.py`

`generate_draft()` loads `blog_rejections.recent(config.BLOG_REJECTION_CONTEXT_COUNT)`
and passes it to `_build_prompt`, which renders a new block after the
recent-titles block (only when there are rejections):

```
Some of your past drafts were rejected before publishing. Learn from these; do
not write posts like them:
- "Title" — excerpt. Rejected because: <reason>
- "Title" — excerpt.            (line omits "Rejected because:" when reason empty)
```

Only title, excerpt, and reason are injected (never full bodies) to keep the
prompt lean. A `blog_client` failure while loading rejections is non-fatal
(same as the recent-titles lookup): log and proceed with no rejection context.

### Frontend — `order_explorer_site/frontend/src/pages/ChattyBlog.tsx` + `chattyApi`

- New API helpers in `chattyApi`: `rejectBlogPost(id, reason)`,
  `fetchBlogRejections()`, `removeBlogRejection(id)`, plus a `BlogRejection`
  type.
- `onReject` prompts for an optional reason (`window.prompt`, consistent with
  the existing lightweight `window.confirm` interactions) and calls
  `rejectBlogPost`. Empty/cancelled reason still rejects (reason = "").
- New collapsible "Learning from rejections" section below Published: lists
  each rejection's title, reason (or "no reason given"), and date, each with a
  remove (×) button calling `removeBlogRejection` then refreshing.

Per CLAUDE.md, after frontend changes: `npm run build` then
`pm2 restart order-explorer-frontend`, and verify the new bundle shipped.
Backend changes: `pm2 restart chatty-web-server` and verify health.

## Testing

Extend the Python tests (in `tests/`, near `test_notes.py`) covering:

- `record`/`recent`/`all`/`remove` roundtrip against a temp file.
- Empty-reason records store `reason == ""` and are handled.
- `recent(n)` caps and orders newest-first; `record` dedups by id.
- `_build_prompt` includes a rejection line (with and without a reason) when
  records are present, and omits the block when there are none.
- The reject endpoint records after a successful delete, and records nothing
  when the sidecar delete raises (mock `blog_client`).

## Edge cases

- **Empty reason:** stored as `""`; prompt line omits the "Rejected because:"
  clause.
- **Delete fails after get:** nothing recorded; error surfaced to the UI.
- **Re-reject / duplicate id:** `record` dedups by id (latest wins).
- **Corrupt/missing JSON file:** treated as empty list.
- **Prune a rejection:** removing a record immediately stops it influencing the
  next generation (prompt reads the file fresh each run).
