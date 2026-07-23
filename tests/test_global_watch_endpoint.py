"""Tests for the Global Watch endpoint (GET /api/chatty/global-watch).

Validates:
- Auth requirement
- Categorization of insights into geopolitical / infrastructure / general
- Feed aggregation from watchlist + insights
- Limit parameter
- Empty state
"""
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent))

import chatty_web_server as server
from src.web import config, state


@pytest.fixture
def client():
    return TestClient(server.app)


def _headers():
    return {"X-API-Key": config.API_KEY}


def _mock_insight(
    topic: str,
    headline: str,
    summary: str,
    what_happened: str = "",
    why_it_matters: str = "",
    significance: int = 3,
    created_at: str = "2026-07-01T00:00:00",
    insight_id: str = "ins-1",
    sources: list = None,
):
    """Build a mock insight object with a .to_dict() method."""
    obj = MagicMock()
    obj.to_dict.return_value = {
        "id": insight_id,
        "topic": topic,
        "headline": headline,
        "summary": summary,
        "what_happened": what_happened,
        "why_it_matters": why_it_matters,
        "significance": significance,
        "created_at": created_at,
        "sources": sources or [],
    }
    return obj


def _mock_topic(topic: str, kind: str = "news", topic_id: str = "t1"):
    obj = MagicMock()
    obj.to_dict.return_value = {
        "id": topic_id,
        "topic": topic,
        "kind": kind,
        "user_id": config.WEB_USER_ID,
        "created_at": "2026-07-01T00:00:00",
        "last_run_at": None,
        "seen_urls": [],
    }
    return obj


# ── Auth ─────────────────────────────────────────────────────────────────────

def test_requires_api_key(client):
    resp = client.get("/api/chatty/global-watch", headers={"X-API-Key": "wrong"})
    assert resp.status_code == 401


# ── Empty state ──────────────────────────────────────────────────────────────

def test_empty_watchlist_returns_empty_categories(client):
    with patch.object(state, "insights_manager", MagicMock(get_insights=MagicMock(return_value=[]))), \
         patch.object(state, "watchlist_manager", MagicMock(get_topics=MagicMock(return_value=[]))):
        resp = client.get("/api/chatty/global-watch", headers=_headers())

    assert resp.status_code == 200
    body = resp.json()
    assert body["total_topics"] == 0
    assert body["topics"] == []
    assert body["categories"]["geopolitical"] == []
    assert body["categories"]["infrastructure"] == []
    assert body["categories"]["general"] == []


# ── Categorization ───────────────────────────────────────────────────────────

def test_geopolitical_insight_categorized(client):
    insights = [_mock_insight("Ukraine", "New sanctions imposed", "EU announces sanctions",
                              what_happened="The European Union imposed new sanctions")]
    with patch.object(state, "insights_manager", MagicMock(get_insights=MagicMock(return_value=insights))), \
         patch.object(state, "watchlist_manager", MagicMock(get_topics=MagicMock(return_value=[]))):
        resp = client.get("/api/chatty/global-watch", headers=_headers())

    body = resp.json()
    assert len(body["categories"]["geopolitical"]) == 1
    assert body["categories"]["geopolitical"][0]["category"] == "geopolitical"


def test_infrastructure_insight_categorized(client):
    insights = [_mock_insight("Power Grid", "Major blackout", "Grid outage affects millions",
                              what_happened="Massive power outage across the region")]
    with patch.object(state, "insights_manager", MagicMock(get_insights=MagicMock(return_value=insights))), \
         patch.object(state, "watchlist_manager", MagicMock(get_topics=MagicMock(return_value=[]))):
        resp = client.get("/api/chatty/global-watch", headers=_headers())

    body = resp.json()
    assert len(body["categories"]["infrastructure"]) == 1
    assert body["categories"]["infrastructure"][0]["category"] == "infrastructure"


def test_general_insight_categorized(client):
    insights = [_mock_insight("Tech Corp", "New product launch", "Company releases AI assistant")]
    with patch.object(state, "insights_manager", MagicMock(get_insights=MagicMock(return_value=insights))), \
         patch.object(state, "watchlist_manager", MagicMock(get_topics=MagicMock(return_value=[]))):
        resp = client.get("/api/chatty/global-watch", headers=_headers())

    body = resp.json()
    assert len(body["categories"]["general"]) == 1
    assert body["categories"]["general"][0]["category"] == "general"


def test_geopolitical_keywords_in_summary_catch(client):
    """Keywords in what_happened / summary also drive classification."""
    insights = [_mock_insight("Market", "Stock update", "election year volatility continues")]
    with patch.object(state, "insights_manager", MagicMock(get_insights=MagicMock(return_value=insights))), \
         patch.object(state, "watchlist_manager", MagicMock(get_topics=MagicMock(return_value=[]))):
        resp = client.get("/api/chatty/global-watch", headers=_headers())

    body = resp.json()
    assert len(body["categories"]["geopolitical"]) == 1


def test_infrastructure_keywords_in_summary_catch(client):
    insights = [_mock_insight("Tech", "Update", "supply chain disruption expected")]
    with patch.object(state, "insights_manager", MagicMock(get_insights=MagicMock(return_value=insights))), \
         patch.object(state, "watchlist_manager", MagicMock(get_topics=MagicMock(return_value=[]))):
        resp = client.get("/api/chatty/global-watch", headers=_headers())

    body = resp.json()
    assert len(body["categories"]["infrastructure"]) == 1


# ── Multi-category distribution ──────────────────────────────────────────────

def test_mixed_insights_distributed_across_categories(client):
    insights = [
        _mock_insight("EU", "Sanctions", "New sanctions on Russia", insight_id="i1"),
        _mock_insight("Power", "Outage", "Grid blackout", insight_id="i2"),
        _mock_insight("Tech", "Launch", "New product", insight_id="i3"),
    ]
    with patch.object(state, "insights_manager", MagicMock(get_insights=MagicMock(return_value=insights))), \
         patch.object(state, "watchlist_manager", MagicMock(get_topics=MagicMock(return_value=[]))):
        resp = client.get("/api/chatty/global-watch", headers=_headers())

    body = resp.json()
    assert len(body["categories"]["geopolitical"]) == 1
    assert len(body["categories"]["infrastructure"]) == 1
    assert len(body["categories"]["general"]) == 1


# ── Limit parameter ──────────────────────────────────────────────────────────

def test_limit_trims_each_category(client):
    insights = [
        _mock_insight("EU", "Sanctions", "New sanctions", insight_id=f"geo-{i}")
        for i in range(10)
    ]
    with patch.object(state, "insights_manager", MagicMock(get_insights=MagicMock(return_value=insights))), \
         patch.object(state, "watchlist_manager", MagicMock(get_topics=MagicMock(return_value=[]))):
        resp = client.get("/api/chatty/global-watch?limit=3", headers=_headers())

    body = resp.json()
    assert len(body["categories"]["geopolitical"]) == 3


def test_limit_rejects_invalid_values(client):
    resp = client.get("/api/chatty/global-watch?limit=0", headers=_headers())
    assert resp.status_code == 422

    resp = client.get("/api/chatty/global-watch?limit=-1", headers=_headers())
    assert resp.status_code == 422

    resp = client.get("/api/chatty/global-watch?limit=500", headers=_headers())
    assert resp.status_code == 422


# ── Topics summary ───────────────────────────────────────────────────────────

def test_response_includes_watchlist_topics(client):
    topics = [_mock_topic("AI News", "news"), _mock_topic("AAPL", "stock")]
    with patch.object(state, "insights_manager", MagicMock(get_insights=MagicMock(return_value=[]))), \
         patch.object(state, "watchlist_manager", MagicMock(get_topics=MagicMock(return_value=topics))):
        resp = client.get("/api/chatty/global-watch", headers=_headers())

    body = resp.json()
    assert body["total_topics"] == 2
    assert len(body["topics"]) == 2
    assert {t["topic"] for t in body["topics"]} == {"AI News", "AAPL"}


# ── Significance filtering ───────────────────────────────────────────────────

def test_calls_manager_with_min_significance_2(client):
    """The endpoint asks the manager to filter out significance < 2."""
    mock_mgr = MagicMock(get_insights=MagicMock(return_value=[]))
    with patch.object(state, "insights_manager", mock_mgr), \
         patch.object(state, "watchlist_manager", MagicMock(get_topics=MagicMock(return_value=[]))):
        client.get("/api/chatty/global-watch", headers=_headers())

    call_kwargs = mock_mgr.get_insights.call_args.kwargs
    assert call_kwargs["min_significance"] == 2
    assert call_kwargs["include_ad_hoc"] is False


# ── Response shape ───────────────────────────────────────────────────────────

def test_tile_contains_category_field(client):
    insights = [_mock_insight("EU", "Sanctions", "New sanctions")]
    with patch.object(state, "insights_manager", MagicMock(get_insights=MagicMock(return_value=insights))), \
         patch.object(state, "watchlist_manager", MagicMock(get_topics=MagicMock(return_value=[]))):
        resp = client.get("/api/chatty/global-watch", headers=_headers())

    body = resp.json()
    tile = body["categories"]["geopolitical"][0]
    assert tile["category"] == "geopolitical"
    assert tile["id"] == "ins-1"
    assert tile["topic"] == "EU"
    assert tile["headline"] == "Sanctions"
