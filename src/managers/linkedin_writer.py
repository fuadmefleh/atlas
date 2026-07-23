"""Assistant author for "Posts by Atlas" - LinkedIn drafts in the user's voice.

Three jobs, all copy-paste only (nothing here calls LinkedIn's API):

1. Style. The user pastes a few of their own past posts; one LLM call distills
   them into a reusable *style profile* (tone, hook, structure, length, emoji
   and hashtag habits). Every draft is conditioned on that profile so the
   output sounds like them, not like a generic assistant.

2. Ideas. A queue of suggested things to post about, each a one-line angle plus
   a short rationale and a source tag. Ideas are blended from three wells: the
   insights engine (src/managers/insights_manager.py), a user-maintained topics
   list, and free ideation. A background scheduler tops the queue up on an
   interval; the user can also ask for a batch on demand.

3. Drafts. The user picks an idea (or types a free seed) and Atlas expands it
   into a full post in their style. Drafts are saved locally and edited in the
   UI; publishing is the user copying the text into LinkedIn themselves.

Storage is plain JSON files under data/ (see src/web/config.py). There is no
sidecar and no publish code path here by design - see the [[linkedin-integration]]
memory for why the LinkedIn surface stays read-only.

The one-shot LLM idiom (_complete / _extract_json) mirrors
src/managers/blog_writer.py; kept local so the two features do not couple.
"""
import asyncio
import json
import logging
import re
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from src.core import config as core_config
from src.web import config

logger = logging.getLogger(__name__)

# Style derivation wants to be faithful, not creative: keep it low so the
# profile it writes actually reflects the examples. Drafting roams a bit more.
_STYLE_TEMPERATURE = 0.3
_IDEA_TEMPERATURE = 0.9
_DRAFT_TEMPERATURE = 0.8

_GUARDRAILS = """Hard rules:
- Never invent facts, statistics, quotes, studies, or events and present them as
  real. Concrete opinion and perspective are welcome; fabricated evidence is not.
- Never reference private data you might have seen while assisting the user: no
  orders, finances, messages, contacts, health, or calendar details.
- Do not impersonate a real named person or organization, and do not put words in
  anyone else's mouth.
- No partisan politics, nothing unsafe for work, nothing harmful."""


# ── JSON store helpers ────────────────────────────────────────────────────────
# Each feature owns one small JSON file. Writes go through a temp-file rename so
# a crash mid-write can't leave a half-written store that fails every later load.

def _load(path, default: Any) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def _save(path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    tmp.replace(path)


def _now() -> str:
    return datetime.now().isoformat()


def _extract_json(text: str) -> Optional[Any]:
    """Pull a JSON value (object or array) out of a model response, tolerating
    code fences. Mirrors blog_writer._extract_json but also accepts a top-level
    array, since idea generation returns a list."""
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.+?)\s*```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    else:
        braced = re.search(r"(\{.*\}|\[.*\])", text, re.DOTALL)
        if braced:
            text = braced.group(1)
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None


async def _complete(prompt: str, temperature: float) -> Optional[str]:
    """One chat completion against the configured chat model. Returns None on an
    empty or failed response. Same client construction as blog_writer."""
    from openai import AsyncOpenAI

    client = AsyncOpenAI(api_key=core_config.CHAT_API_KEY, base_url=core_config.CHAT_BASE_URL)
    response = await client.chat.completions.create(
        model=core_config.CHAT_MODEL,
        messages=[{"role": "user", "content": prompt}],
        temperature=temperature,
    )
    return (response.choices[0].message.content or "").strip() or None


# ── Style profile ─────────────────────────────────────────────────────────────

def get_style() -> Dict[str, Any]:
    """The stored style state: the user's pasted examples, the derived profile,
    and when it was last updated. Empty strings when nothing is set yet."""
    return _load(config.LINKEDIN_STYLE_FILE, {"examples": "", "profile": "", "updated_at": None})


def set_profile(profile: str) -> Dict[str, Any]:
    """Overwrite the profile text directly (the UI lets the user hand-edit what
    the model derived). Leaves the stored examples untouched."""
    state = get_style()
    state["profile"] = profile.strip()
    state["updated_at"] = _now()
    _save(config.LINKEDIN_STYLE_FILE, state)
    return state


def _build_style_prompt(examples: str) -> str:
    return f"""You are a writing coach studying one author's LinkedIn posts so you
can help them write more in the same voice. Below are several real posts by this
author, separated by lines of dashes.

Study them and write a STYLE PROFILE: a concise, practical description another
writer could follow to reliably produce a post that sounds like this author.
Cover, only where the examples actually show it:
- Voice and tone (e.g. plainspoken, wry, earnest, contrarian).
- How they open (the hook pattern) and how they close (call to action? question?).
- Structure and formatting (paragraph length, line breaks, lists, one-liners).
- Typical length in words.
- Emoji and hashtag habits (how many, where, or none at all).
- Recurring themes, phrases, or rhetorical moves.
- What they clearly avoid.

Be specific and quote short signature phrases where useful. Do not invent traits
the examples do not support. 200-350 words. Write the profile as plain guidance,
not as a post.

THE AUTHOR'S POSTS:
{examples}

Respond with ONLY this JSON, no prose and no code fences:
{{"profile": "the full style profile as described above"}}"""


async def derive_style(examples: str) -> Dict[str, Any]:
    """Distill pasted example posts into a style profile and persist both.

    Raises on an unusable model response so the caller can surface it."""
    examples = examples.strip()
    if not examples:
        raise ValueError("No example posts provided to learn from.")

    raw = await _complete(_build_style_prompt(examples), _STYLE_TEMPERATURE)
    if not raw:
        raise RuntimeError("Style learner: empty response from chat model")
    parsed = _extract_json(raw)
    profile = ""
    if isinstance(parsed, dict):
        profile = str(parsed.get("profile") or "").strip()
    if not profile:
        # The model sometimes ignores the JSON ask and just writes the profile;
        # rather than fail, fall back to its raw prose.
        profile = raw
    state = {"examples": examples, "profile": profile, "updated_at": _now()}
    _save(config.LINKEDIN_STYLE_FILE, state)
    logger.info("LinkedIn style profile derived (%d chars from %d chars of examples)",
                len(profile), len(examples))
    return state


# ── Topics ────────────────────────────────────────────────────────────────────

def get_topics() -> List[str]:
    return _load(config.LINKEDIN_TOPICS_FILE, {"topics": []}).get("topics", [])


def set_topics(topics: List[str]) -> List[str]:
    cleaned = [t.strip() for t in topics if isinstance(t, str) and t.strip()]
    # De-dup preserving order; topics are a small human-curated list.
    seen, out = set(), []
    for t in cleaned:
        key = t.lower()
        if key not in seen:
            seen.add(key)
            out.append(t)
    _save(config.LINKEDIN_TOPICS_FILE, {"topics": out})
    return out


# ── Ideas ─────────────────────────────────────────────────────────────────────

def _load_ideas() -> List[Dict[str, Any]]:
    return _load(config.LINKEDIN_IDEAS_FILE, {"ideas": []}).get("ideas", [])


def _save_ideas(ideas: List[Dict[str, Any]]) -> None:
    _save(config.LINKEDIN_IDEAS_FILE, {"ideas": ideas})


def list_ideas(include_dismissed: bool = False) -> List[Dict[str, Any]]:
    ideas = _load_ideas()
    if not include_dismissed:
        ideas = [i for i in ideas if i.get("status") == "open"]
    ideas.sort(key=lambda i: i.get("created_at", ""), reverse=True)
    return ideas


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def dismiss_idea(idea_id: str) -> bool:
    ideas = _load_ideas()
    for i in ideas:
        if i.get("id") == idea_id:
            i["status"] = "dismissed"
            _save_ideas(ideas)
            return True
    return False


def delete_idea(idea_id: str) -> bool:
    ideas = _load_ideas()
    kept = [i for i in ideas if i.get("id") != idea_id]
    if len(kept) == len(ideas):
        return False
    _save_ideas(kept)
    return True


def _insight_seeds(limit: int = 12) -> List[str]:
    """Recent insights, rendered as one-line seeds for the idea generator.

    Read-only and best-effort: if the insights engine is unavailable or empty
    (fresh install, no watchlist), idea generation simply leans on topics and
    free ideation instead."""
    try:
        from src.managers.insights_manager import InsightsManager
    except Exception:
        return []
    user_id = config.WEB_USER_ID
    if not user_id:
        return []
    try:
        mgr = InsightsManager()
        insights = mgr.get_insights(user_id, limit=limit, min_significance=2)
    except Exception as exc:
        logger.warning("Could not read insights for idea seeds: %s", exc)
        return []
    seeds = []
    for ins in insights:
        line = (ins.headline or ins.summary or "").strip()
        if not line:
            continue
        why = (ins.why_it_matters or "").strip()
        seeds.append(f"[{ins.topic}] {line}" + (f" - {why}" if why else ""))
    return seeds


def _build_idea_prompt(count: int, topics: List[str], seeds: List[str],
                       avoid: List[str], profile: str) -> str:
    topics_block = "\n".join(f"- {t}" for t in topics) or "(none provided)"
    seeds_block = "\n".join(f"- {s}" for s in seeds) or "(no current news signals)"
    avoid_block = "\n".join(f"- {a}" for a in avoid[:30]) or "(nothing yet)"
    voice = f"\nThe author's voice, for relevance (do not copy it into the angles):\n{profile}\n" if profile else ""

    return f"""You help a LinkedIn author decide what to post. Propose {count} fresh,
specific post ideas they could write. Draw from three wells and mix them:

1. TOPICS the author cares about:
{topics_block}

2. CURRENT SIGNALS from their news/insights feed (react to or build on these):
{seeds_block}

3. ORIGINAL angles you think would resonate for someone with these interests -
   contrarian takes, lessons learned, frameworks, questions worth asking.
{voice}
Each idea must be a concrete ANGLE, not a broad topic. Bad: "AI agents". Good:
"Why most 'AI agent' demos quietly rely on a human in the loop, and what that
means for what you should actually automate first".

Avoid anything that repeats these already-suggested or already-written angles:
{avoid_block}

{_GUARDRAILS}

Respond with ONLY a JSON array of exactly {count} objects, no prose, no code fences:
[{{"angle": "the specific post angle, one sentence", "rationale": "one line on why it would land", "source": "topic|signal|original"}}]"""


async def generate_ideas(count: int = 6) -> List[Dict[str, Any]]:
    """Generate a batch of post ideas, append the fresh ones to the queue, and
    return just the newly added ideas. De-dups against open + dismissed + drafted
    angles so the queue does not fill with restatements.

    Raises on an unusable model response."""
    topics = get_topics()
    seeds = _insight_seeds()
    existing = _load_ideas()
    drafted_angles = [d.get("angle", "") for d in _load_drafts()]
    avoid = [i.get("angle", "") for i in existing] + drafted_angles
    profile = get_style().get("profile", "")

    raw = await _complete(_build_idea_prompt(count, topics, seeds, avoid, profile), _IDEA_TEMPERATURE)
    if not raw:
        raise RuntimeError("Idea generator: empty response from chat model")
    parsed = _extract_json(raw)
    if not isinstance(parsed, list):
        raise RuntimeError("Idea generator: response was not a JSON array")

    seen = {_norm(a) for a in avoid}
    fresh: List[Dict[str, Any]] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        angle = str(item.get("angle") or "").strip()
        if not angle or _norm(angle) in seen:
            continue
        seen.add(_norm(angle))
        source = str(item.get("source") or "original").strip().lower()
        if source not in ("topic", "signal", "original"):
            source = "original"
        fresh.append({
            "id": uuid.uuid4().hex,
            "angle": angle,
            "rationale": str(item.get("rationale") or "").strip(),
            "source": source,
            "status": "open",
            "created_at": _now(),
        })

    if fresh:
        _save_ideas(existing + fresh)
    logger.info("Idea generator produced %d ideas, %d fresh after de-dup", len(parsed), len(fresh))
    return fresh


# ── Drafts ────────────────────────────────────────────────────────────────────

def _load_drafts() -> List[Dict[str, Any]]:
    return _load(config.LINKEDIN_DRAFTS_FILE, {"drafts": []}).get("drafts", [])


def _save_drafts(drafts: List[Dict[str, Any]]) -> None:
    _save(config.LINKEDIN_DRAFTS_FILE, {"drafts": drafts})


def list_drafts() -> List[Dict[str, Any]]:
    drafts = _load_drafts()
    drafts.sort(key=lambda d: d.get("updated_at", d.get("created_at", "")), reverse=True)
    return drafts


def update_draft(draft_id: str, body: str) -> Optional[Dict[str, Any]]:
    drafts = _load_drafts()
    for d in drafts:
        if d.get("id") == draft_id:
            d["body"] = body
            d["updated_at"] = _now()
            _save_drafts(drafts)
            return d
    return None


def delete_draft(draft_id: str) -> bool:
    drafts = _load_drafts()
    kept = [d for d in drafts if d.get("id") != draft_id]
    if len(kept) == len(drafts):
        return False
    _save_drafts(kept)
    return True


def _build_draft_prompt(angle: str, profile: str) -> str:
    style_block = (
        f"Write it in this author's established voice. Follow this style profile "
        f"closely:\n{profile}\n"
        if profile else
        "No style profile has been set yet, so write in a clear, natural, "
        "professional LinkedIn voice: a strong first-line hook, short paragraphs, "
        "and a closing thought or question.\n"
    )
    return f"""Write one complete LinkedIn post for the author, on this angle:

"{angle}"

{style_block}
Additional rules:
- Return the post text exactly as it should be pasted into LinkedIn: real line
  breaks between paragraphs, no markdown headers, no surrounding quotation marks.
- Match the length and formatting habits in the style profile. When unsure, keep
  it tight - most strong LinkedIn posts are under 200 words.
- Only add hashtags if the style profile shows the author uses them.

{_GUARDRAILS}

Respond with ONLY this JSON, no prose and no code fences:
{{"body": "the full post text, with newlines as \\n"}}"""


async def generate_draft(idea_id: Optional[str] = None, seed: Optional[str] = None) -> Dict[str, Any]:
    """Expand an idea (by id) or a free-text seed into a full draft in the user's
    voice, save it, and return it. Exactly one of idea_id / seed should be given;
    if both are absent it raises.

    When drafting from a queued idea, that idea is marked 'used' so it drops out
    of the open queue."""
    angle = ""
    used_idea: Optional[Dict[str, Any]] = None
    if idea_id:
        for i in _load_ideas():
            if i.get("id") == idea_id:
                used_idea = i
                angle = i.get("angle", "")
                break
        if used_idea is None:
            raise ValueError("Idea not found.")
    elif seed and seed.strip():
        angle = seed.strip()
    else:
        raise ValueError("Provide an idea or a seed to draft from.")

    profile = get_style().get("profile", "")
    raw = await _complete(_build_draft_prompt(angle, profile), _DRAFT_TEMPERATURE)
    if not raw:
        raise RuntimeError("Draft writer: empty response from chat model")
    parsed = _extract_json(raw)
    body = ""
    if isinstance(parsed, dict):
        body = str(parsed.get("body") or "").strip()
    if not body:
        body = raw.strip()
    if not body:
        raise RuntimeError("Draft writer: model returned no post text")

    draft = {
        "id": uuid.uuid4().hex,
        "body": body,
        "angle": angle,
        "idea_id": idea_id,
        "created_at": _now(),
        "updated_at": _now(),
    }
    drafts = _load_drafts()
    drafts.append(draft)
    _save_drafts(drafts)

    # Retire the source idea from the open queue now that it has become a draft.
    if used_idea is not None:
        ideas = _load_ideas()
        for i in ideas:
            if i.get("id") == idea_id:
                i["status"] = "used"
        _save_ideas(ideas)

    logger.info("LinkedIn draft %s created (%d chars) from %s",
                draft["id"], len(body), "idea" if idea_id else "seed")
    return draft


# ── Scheduler state (interval gate) ───────────────────────────────────────────
# Same idiom as blog_writer: stamp last_run before the work so a crash still
# advances the clock, and share one clock between the scheduler and manual runs.

def _load_state() -> Dict[str, Any]:
    return _load(config.LINKEDIN_POSTS_STATE_FILE, {})


def last_idea_run_at() -> Optional[str]:
    return _load_state().get("last_idea_run_at")


def next_idea_due_at() -> Optional[str]:
    last = last_idea_run_at()
    if not last:
        return None
    try:
        return (datetime.fromisoformat(last)
                + timedelta(hours=config.LINKEDIN_IDEA_INTERVAL_HOURS)).isoformat()
    except ValueError:
        return None


def touch_idea_run() -> None:
    state = _load_state()
    state["last_idea_run_at"] = _now()
    _save(config.LINKEDIN_POSTS_STATE_FILE, state)


def _ideas_due() -> bool:
    last = last_idea_run_at()
    if not last:
        return True
    try:
        elapsed = datetime.now() - datetime.fromisoformat(last)
    except ValueError:
        return True
    return elapsed >= timedelta(hours=config.LINKEDIN_IDEA_INTERVAL_HOURS)


async def scheduler_loop() -> None:
    """Background task started from the web app's lifespan. Wakes hourly and,
    when the interval has elapsed AND the open queue is below its target size,
    tops the queue up with a fresh batch of ideas. It never drafts posts on its
    own - drafting is always a deliberate user action."""
    logger.info("LinkedIn idea scheduler started (interval %sh, queue target %d)",
                config.LINKEDIN_IDEA_INTERVAL_HOURS, config.LINKEDIN_IDEA_QUEUE_TARGET)
    await asyncio.sleep(90)  # let the app settle; avoid a restart-storm burst
    while True:
        try:
            if _ideas_due():
                # Stamp before the work, mirroring blog_writer/heartbeat.
                touch_idea_run()
                open_count = len(list_ideas())
                target = config.LINKEDIN_IDEA_QUEUE_TARGET
                if open_count < target:
                    logger.info("Idea queue at %d/%d, generating a batch", open_count, target)
                    await generate_ideas(count=max(3, target - open_count))
                else:
                    logger.info("Idea queue already full (%d), skipping", open_count)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("LinkedIn idea scheduler tick failed; will retry next interval")
        await asyncio.sleep(3600)
