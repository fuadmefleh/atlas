"""Global Watch endpoint — aggregate situational awareness for all watched topics.

Pulls the latest insights across the user's watchlist and categorizes them
using worldmonitor's unified situational awareness taxonomy:

  geopolitical  — political, diplomatic, conflict, sanctions, elections
  infrastructure — outages, tech deployments, supply chain, energy, transport
  general       — everything else (market moves, product launches, etc.)

Returns a categorized feed the dashboard renders as tiles.
"""
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, Query

from src.core.logging_config import get_api_logger
from src.web import config, state
from src.web.auth import require_api_key

logger = get_api_logger()

router = APIRouter(prefix="/api/chatty/global-watch", tags=["global-watch"], dependencies=[Depends(require_api_key)])

# Worldmonitor-style category keywords for situational awareness.
# These drive the heuristic classifier that groups insights into tiles.
_GEO_KEYWORDS = {
    "election", "sanction", "treaty", "border", "conflict", "war",
    "diplomat", "embassy", "summit", "government", "parliament",
    "congress", "senate", "president", "prime minister", "minister",
    "nato", "united nations", "european union",
    "migration", "refugee", "humanitarian",
    "protest", "riot", "coup", "autocrat", "democracy",
    "blockade", "ceasefire", "cease-fire", "truce",
    "sovereignty", "territory", "annex",
}

_INFRA_KEYWORDS = {
    "outage", "service disruption", "blackout", "power grid", "energy",
    "supply chain", "logistics", "transport", "aviation",
    "cyber attack", "cyberattack", "ransomware", "data breach",
    "flood", "earthquake", "hurricane", "typhoon", "cyclone", "tsunami",
    "drought", "wildfire", "wild fire", "famine",
    "infrastructure", "pipeline",
    "semiconductor", "data center", "datacentre",
    "satellite", "internet", "bandwidth",
    "factory", "manufacturing",
}


def _classify(headline: str, summary: str) -> str:
    """Heuristic classifier: geopolitical / infrastructure / general.

    Scores each category by keyword hits (case-insensitive), picks the
    highest. Ties go geopolitical > infrastructure > general because
    geopolitical events are the most time-sensitive.
    """
    text = (headline or "") + " " + (summary or "")
    text_lower = text.lower()

    geo_score = sum(1 for kw in _GEO_KEYWORDS if kw in text_lower)
    infra_score = sum(1 for kw in _INFRA_KEYWORDS if kw in text_lower)

    if geo_score >= infra_score and geo_score > 0:
        return "geopolitical"
    if infra_score > 0:
        return "infrastructure"
    return "general"


def _build_feed() -> Dict[str, List[Dict]]:
    """Fetch insights from the manager and bucket them by category."""
    # Pull a generous window — the dashboard will do its own client-side
    # pagination if needed. Min significance 2 to filter noise.
    insights = state.insights_manager.get_insights(
        config.WEB_USER_ID, limit=120, min_significance=2, include_ad_hoc=False,
    )

    buckets: Dict[str, List[Dict]] = {
        "geopolitical": [],
        "infrastructure": [],
        "general": [],
    }

    for insight in insights:
        d = insight.to_dict()
        category = _classify(
            d.get("headline", "") or "",
            d.get("what_happened", "") or d.get("summary", "") or "",
        )
        d["category"] = category
        buckets[category].append(d)

    return buckets


def _build_topics_summary() -> List[Dict]:
    """Summarize current watchlist state for the page header."""
    topics = state.watchlist_manager.get_topics(config.WEB_USER_ID)
    return [t.to_dict() for t in topics]


# ── Route ────────────────────────────────────────────────────────────────────

@router.get("")
async def get_global_watch(
    limit: Optional[int] = Query(default=None, ge=1, le=200),
):
    """Return the categorized global-watch feed.

    If ?limit=N is given, each category is trimmed to N items.
    """
    buckets = _build_feed()

    if limit is not None:
        for cat in buckets:
            buckets[cat] = buckets[cat][:limit]

    return {
        "categories": buckets,
        "total_topics": len(_build_topics_summary()),
        "topics": _build_topics_summary(),
    }
