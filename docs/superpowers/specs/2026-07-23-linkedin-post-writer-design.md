# Posts by Atlas — LinkedIn post writer

**Date:** 2026-07-23
**Status:** Implemented

## Goal

Let Atlas write new LinkedIn posts in the user's own voice, and proactively
surface things worth posting about. Copy-paste only: no automated posting.

## Decisions (from brainstorming)

- **Style capture:** the user pastes a handful of their own past posts; one LLM
  call distills them into a reusable *style profile* that conditions every draft.
- **Idea sources:** blended from three wells — the existing insights engine, a
  user-maintained topics list, and free ideation. *Not* the LinkedIn feed
  (avoids extra calls on the reverse-engineered API).
- **Publishing:** draft-only. The user reviews/edits and copies the text into
  LinkedIn themselves. Mirrors the blog writer's human gate; adds zero account
  risk. No LinkedIn write path exists.
- **Workflow:** an idea queue plus on-demand drafting. The user picks an idea (or
  types a free seed) and clicks "Draft it".
- **Queue refresh:** a background scheduler tops the queue up on an interval,
  plus a manual "Suggest ideas" button.

## Architecture

Mirrors the blog-writer pattern (`manager` + `router` + `scheduler_loop` in the
app lifespan), but stores everything in **local JSON files under `data/`** — there
is no sidecar because nothing is published to an external service. It is a
standalone dashboard page, deliberately independent of the read-only LinkedIn
cookie integration, so it keeps working when that session expires.

### Backend

- `src/managers/linkedin_writer.py`
  - Style: `derive_style(examples)`, `get_style()`, `set_profile()`.
  - Topics: `get_topics()`, `set_topics()` (case-insensitive de-dup).
  - Ideas: `generate_ideas(count)` (pulls insight seeds via
    `InsightsManager.get_insights`, blends with topics + free ideation, de-dups
    against open/dismissed/drafted angles), `list_ideas`, `dismiss_idea`,
    `delete_idea`.
  - Drafts: `generate_draft(idea_id | seed)` (conditioned on the style profile;
    retires the source idea), `list_drafts`, `update_draft`, `delete_draft`.
  - Scheduler: `scheduler_loop()` — hourly wake, generates ideas only when the
    interval has elapsed *and* the open queue is below its target. Never drafts.
  - One-shot LLM idiom (`_complete` / `_extract_json`) copied from `blog_writer`
    so the two features stay decoupled. Atomic temp-file writes for every store.
- `src/web/routers/linkedin_posts.py` — REST at
  `/api/chatty/linkedin-posts/*` (status, style, topics, ideas, drafts) with
  in-process generation guards and `BackgroundTasks`, like the blog router. No
  publish endpoint by design.
- Wired in `src/web/app.py`: router registered, `scheduler_loop()` started and
  cancelled in the lifespan alongside the blog writer's.

### Frontend

- `pages/LinkedInPosts.tsx` at `/linkedin-posts`, nav "Posts by Atlas" under
  Assistant → Writing (next to "Notes by Atlas"). Three regions: collapsible
  Style & Topics settings, a free-seed → draft box, and a two-column Idea queue /
  Drafts layout. Polls status while any generation is in flight. Each draft has
  Copy / Edit / Delete.
- API helpers + types added to `chattyApi.ts`.

### Config (`src/web/config.py`, `.env.example`)

`LINKEDIN_STYLE_FILE`, `LINKEDIN_TOPICS_FILE`, `LINKEDIN_IDEAS_FILE`,
`LINKEDIN_DRAFTS_FILE`, `LINKEDIN_POSTS_STATE_FILE` (all under `data/`, gitignored),
plus `LINKEDIN_IDEA_INTERVAL_HOURS` (24) and `LINKEDIN_IDEA_QUEUE_TARGET` (8).

## Safety

- Nothing here calls LinkedIn's API; drafts leave the app only by the user
  copying them. Independent of the cookie session.
- Prompt guardrails forbid fabricated facts, private-data references, and
  impersonation. The real guarantee is the copy-paste gate: nothing is posted
  without a human action outside the app.

## Testing

`tests/test_linkedin_writer.py` — 18 tests covering JSON extraction, topic
de-dup, style derivation (+ fallback), idea generation/de-dup, draft
from-idea/from-seed flows, update/delete, and the scheduler interval gate. The
chat call is stubbed; no network. Verified end-to-end against the live local LLM.
