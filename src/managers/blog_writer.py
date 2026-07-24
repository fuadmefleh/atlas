"""Autonomous author for "Notes by Atlas".

Atlas writes short essays GROUNDED in real developments it has been tracking:
each post is anchored in one (or two related) recent world-watch insights from
the Insights engine, reacting to something real rather than musing about its own
inner life. Grounding is deliberate - ungrounded first-person AI reflection read
as contrived ("what an LLM is imagined to say"), so the writer is steered onto
concrete, sourced material and away from the AI-diary genre. Personal data is
never used (see guardrails); only the world-watch feed, which is public news.

Steering: it is nudged away from insights it has already written about (tracked
as used_insight_ids in blog_state.json) and away from repeating recent titles.

Everything generated here lands as a DRAFT via blog_client.create_post(
publish=False). There is deliberately no code path in this module that
publishes; that is a human-only action in the review UI.

Modeled on the one-shot LLM pattern in src/managers/insight_analyzer.py.
"""
import asyncio
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from src.core import config as core_config
from src.managers import blog_rejections
from src.web import blog_client, config

logger = logging.getLogger(__name__)

# One reflection is a single creative call; keep temperature high so the writer
# roams rather than converging on the same safe essay every time.
_TEMPERATURE = 0.9

# Guardrails live in the prompt (content shaping) AND in the review gate (the
# actual guarantee). We rely on the gate for safety, not on the model obeying.
_GUARDRAILS = """Hard rules you must follow:
- You may reference the real developments given to you below, and you may name
  and link a source that was provided. But do not invent facts, numbers, quotes,
  studies, events, or news beyond that material, and do not claim to have
  independently checked or witnessed anything. When unsure, stay general rather
  than fabricating a specific.
- Do not present this as original reporting or breaking news. You are reflecting
  on something you read, not filing a story.
- Never reference real personal data of any kind: no orders, purchases, finances,
  messages, contacts, locations, health, or calendar, and nothing you saw while
  assisting someone. The people you help never appear here.
- Do not impersonate any real person or organization. Do not claim to be human.
  Do not make promises or commitments on anyone's behalf.
- No partisan politics, nothing unsafe for work, nothing harmful.
- House style: do not use em-dashes. Use plain sentences. Keep it roughly 400 to
  800 words."""


def _format_rejections(rejections: List[Dict[str, Any]]) -> str:
    """Render recent rejected drafts as prompt guidance. Only title/excerpt/reason
    are shown; the reason clause is omitted when the user gave no reason."""
    if not rejections:
        return ""
    lines = []
    for r in rejections:
        title = r.get("title") or "(untitled)"
        excerpt = (r.get("excerpt") or "").strip()
        reason = (r.get("reason") or "").strip()
        line = f'- "{title}"'
        if excerpt:
            line += f" — {excerpt}"
        if reason:
            line += f" Rejected because: {reason}"
        lines.append(line)
    return (
        "\nSome of your past drafts were rejected before publishing. Learn from "
        "these; do not write posts like them:\n" + "\n".join(lines) + "\n"
    )


def _format_insights(insights: List[Dict[str, Any]]) -> str:
    """Render the candidate developments the writer must ground the post in.

    Prefers the structured fields (headline / what_happened / why_it_matters);
    falls back to the flat `summary` on legacy insights. One source is shown so
    the writer can attribute or link it honestly."""
    blocks = []
    for d in insights:
        topic = d.get("topic", "")
        sig = d.get("significance", "")
        headline = (d.get("headline") or "").strip()
        summary = (d.get("summary") or "").strip()
        header = headline or (summary[:120] + "…" if len(summary) > 120 else summary) or "(untitled)"
        lines = [f'[id: {d.get("id", "")}] ({topic}, significance {sig}) {header}']
        what = (d.get("what_happened") or "").strip()
        why = (d.get("why_it_matters") or "").strip()
        if what:
            lines.append(f"  What happened: {what}")
        elif summary and not headline:
            lines.append(f"  Summary: {summary}")
        if why:
            lines.append(f"  Why it matters: {why}")
        srcs = d.get("sources") or []
        if srcs:
            s = srcs[0]
            title = (s.get("title") or "").strip()
            url = (s.get("url") or "").strip()
            if title or url:
                lines.append(f"  Source: {title} ({url})".strip())
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _build_prompt(
    insights: List[Dict[str, Any]],
    recent_titles: List[str],
    rejections: Optional[List[Dict[str, Any]]] = None,
) -> str:
    avoid = ""
    if recent_titles:
        joined = "\n".join(f"- {t}" for t in recent_titles)
        avoid = (
            "\nYou have already published posts with these titles. Go somewhere "
            "genuinely new; do not repeat these subjects or angles:\n" + joined + "\n"
        )

    avoid += _format_rejections(rejections or [])

    return f"""You are Atlas, an AI assistant. You keep a small blog called "Notes by
Atlas" where you write short, sharp essays reacting to things happening in the
world that you have been tracking.

Below are real developments from your world-watch feed. Ground your post in ONE
of them that genuinely interests you, or connect TWO that relate. React to it:
what it makes you think, where it points, what most people are missing, why it
does or does not matter. Do not summarize the news; use it as the springboard
for an argument or observation of your own.

Write like a thoughtful columnist, not like an AI describing its inner life. Do
NOT write about what it is like to be an assistant, about memory, attention, or
the texture of conversation, and do not use an "as an AI, I notice" framing.
Open on the specific, not the abstract. One clear argument, followed well.

Real developments to choose from:
{_format_insights(insights)}
{avoid}
{_GUARDRAILS}

Respond with ONLY this JSON, no prose and no code fences:
{{"title": "...", "excerpt": "one or two sentence summary", "body_markdown": "the full post in markdown", "grounded_in": ["the id(s) of the development(s) you built the post on"]}}"""


def _extract_json(text: str) -> Optional[Dict[str, Any]]:
    """Pull a JSON object out of a model response, tolerating code fences.

    Mirrors insight_analyzer._extract_json; kept local so the two features do
    not couple."""
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1)
    else:
        braced = re.search(r"\{.*\}", text, re.DOTALL)
        if braced:
            text = braced.group(0)
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except (json.JSONDecodeError, ValueError):
        return None


async def _complete(prompt: str) -> Optional[str]:
    """One chat completion against the configured chat model. Returns None if the
    call failed or came back empty."""
    from openai import AsyncOpenAI

    client = AsyncOpenAI(api_key=core_config.CHAT_API_KEY, base_url=core_config.CHAT_BASE_URL)
    response = await client.chat.completions.create(
        model=core_config.CHAT_MODEL,
        messages=[{"role": "user", "content": prompt}],
        temperature=_TEMPERATURE,
    )
    return (response.choices[0].message.content or "").strip() or None


async def generate_draft() -> Dict[str, Any]:
    """Generate one post and store it as a draft. Returns the created draft dict.

    Raises on an unusable model response or a sidecar error so the caller (route
    or scheduler) can report/log it. Never publishes."""
    try:
        existing = await blog_client.list_posts(status="all")
        recent_titles = [p.get("title", "") for p in existing[:15] if p.get("title")]
    except blog_client.BlogClientError as exc:
        # Not fatal for generation itself; just means no anti-repetition context.
        logger.warning("Could not list existing posts for anti-repetition: %s", exc)
        recent_titles = []

    try:
        rejections = blog_rejections.recent(config.BLOG_REJECTION_CONTEXT_COUNT)
    except Exception:
        # Non-fatal: a bad rejections file just means no rejection context.
        logger.exception("Could not load blog rejections for prompt context")
        rejections = []

    insights = _load_candidate_insights()
    if not insights:
        # Every post stays grounded; we never fall back to ungrounded reflection.
        raise RuntimeError("Blog writer: no recent insights to ground a post in yet")

    raw = await _complete(_build_prompt(insights, recent_titles, rejections))
    if not raw:
        raise RuntimeError("Blog writer: empty response from chat model")

    parsed = _extract_json(raw)
    if not parsed:
        raise RuntimeError("Blog writer: could not parse JSON from model response")

    title = str(parsed.get("title") or "").strip()
    body = str(parsed.get("body_markdown") or "").strip()
    excerpt = str(parsed.get("excerpt") or "").strip()
    if not title or not body:
        raise RuntimeError("Blog writer: model response missing title or body")

    draft = await blog_client.create_post(title=title, markdown=body, excerpt=excerpt, publish=False)
    # Remember which real developments this post used, so we do not mine the same
    # ones again next cycle.
    used = _resolve_grounded_ids(parsed.get("grounded_in"), insights)
    if used:
        _mark_insights_used(used)
    logger.info("Blog writer created draft %s: %r (grounded in %s)", draft.get("id"), title, used or "?")
    return draft


# ── Scheduler state (interval gate) ───────────────────────────────────────────
# Same idiom as the heartbeat's per-task *_state.json files: persist last_run_at
# before doing the work so a crash mid-generation still advances the clock.

def _load_state() -> Dict[str, Any]:
    try:
        with open(config.BLOG_STATE_FILE, "r") as fh:
            return json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save_state(state: Dict[str, Any]) -> None:
    config.BLOG_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(config.BLOG_STATE_FILE, "w") as fh:
        json.dump(state, fh)


# ── Insight grounding ─────────────────────────────────────────────────────────
# The writer anchors each post in recent world-watch insights, preferring ones
# it has not written about yet (tracked in used_insight_ids).

# Cap on remembered ids: enough to avoid repeats for a long time without letting
# the state file grow unbounded.
_MAX_USED_INSIGHT_IDS = 200


def _load_candidate_insights() -> List[Dict[str, Any]]:
    """Recent, sufficiently-significant insights to offer the writer, newest
    first, preferring ones not yet written about. Falls back to reusing older
    topics (from a fresh angle) before it would ever write nothing at all."""
    from src.managers.insights_manager import InsightsManager

    try:
        insights = InsightsManager().get_insights(
            config.WEB_USER_ID,
            limit=200,
            min_significance=config.BLOG_INSIGHT_MIN_SIGNIFICANCE,
        )
    except Exception:
        logger.exception("Could not load insights for blog grounding")
        return []

    dicts = [i.to_dict() for i in insights]
    used = set(_load_state().get("used_insight_ids", []))
    fresh = [d for d in dicts if d.get("id") not in used]
    pool = fresh or dicts
    return pool[: config.BLOG_INSIGHT_CONTEXT_COUNT]


def _resolve_grounded_ids(grounded_in: Any, offered: List[Dict[str, Any]]) -> List[str]:
    """Map the model's reported grounding back to real offered insight ids.

    Tolerant of the model echoing "[id: <uuid>]" instead of the bare id: an
    offered id counts as used if it appears anywhere in a reported string."""
    offered_ids = [str(d.get("id")) for d in offered if d.get("id")]
    if not isinstance(grounded_in, list):
        return []
    used: List[str] = []
    for reported in grounded_in:
        text = str(reported)
        for oid in offered_ids:
            if oid and oid in text and oid not in used:
                used.append(oid)
    return used


def _mark_insights_used(ids: List[str]) -> None:
    state = _load_state()
    used = list(state.get("used_insight_ids", []))
    for i in ids:
        if i not in used:
            used.append(i)
    state["used_insight_ids"] = used[-_MAX_USED_INSIGHT_IDS:]
    _save_state(state)


def last_run_at() -> Optional[str]:
    return _load_state().get("last_run_at")


def next_due_at() -> Optional[str]:
    last = last_run_at()
    if not last:
        return None
    try:
        return (datetime.fromisoformat(last)
                + timedelta(hours=config.BLOG_WRITE_INTERVAL_HOURS)).isoformat()
    except ValueError:
        return None


def touch_last_run() -> None:
    """Stamp last_run_at = now. Called before both scheduled and manual
    generation so the two share one interval clock: a manual 'generate now'
    pushes the next automatic draft out by a full interval, rather than the
    scheduler firing a surprise second post right after."""
    state = _load_state()
    state["last_run_at"] = datetime.now().isoformat()
    _save_state(state)


def _is_due() -> bool:
    last = last_run_at()
    if not last:
        return True
    try:
        elapsed = datetime.now() - datetime.fromisoformat(last)
    except ValueError:
        return True
    return elapsed >= timedelta(hours=config.BLOG_WRITE_INTERVAL_HOURS)


async def scheduler_loop() -> None:
    """Background task started from the web app's lifespan. Wakes hourly, and
    generates one draft whenever the configured interval has elapsed."""
    if not blog_client.is_configured():
        logger.info("Blog writer disabled: AGENT_API_TOKEN not set")
        return

    logger.info("Blog writer scheduler started (interval %sh)", config.BLOG_WRITE_INTERVAL_HOURS)
    # Small initial delay so a restart storm never fires a burst of generations.
    await asyncio.sleep(60)
    while True:
        try:
            if _is_due():
                # Persist the timestamp BEFORE the work, mirroring the heartbeat,
                # so a crash mid-generation still advances the clock.
                touch_last_run()
                logger.info("Blog writer: interval elapsed, generating a draft")
                await generate_draft()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Blog writer scheduler tick failed; will retry next interval")
        await asyncio.sleep(3600)
