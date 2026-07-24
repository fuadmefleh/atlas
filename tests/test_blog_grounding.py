"""Tests for grounding 'Notes by Atlas' posts in real world-watch insights.

Covers insight rendering, the grounded prompt, used-id tracking, and that
generation refuses to write when there is no grounding material.
"""
from unittest.mock import AsyncMock

import pytest

from src.managers import blog_writer
from src.web import config


@pytest.fixture
def state_file(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BLOG_STATE_FILE", tmp_path / "blog_state.json")
    return tmp_path / "blog_state.json"


def _insight(iid, **kw):
    base = {
        "id": iid, "topic": "ai", "significance": 4,
        "headline": f"Headline {iid}", "what_happened": "It happened",
        "why_it_matters": "It matters",
        "sources": [{"title": "Src", "url": "http://x/y"}],
    }
    base.update(kw)
    return base


# ── rendering ─────────────────────────────────────────────────────────────────

def test_format_insights_uses_structured_fields():
    out = blog_writer._format_insights([_insight("a1")])
    assert "[id: a1]" in out
    assert "Headline a1" in out
    assert "What happened: It happened" in out
    assert "Why it matters: It matters" in out
    assert "Source: Src (http://x/y)" in out


def test_format_insights_falls_back_to_summary_for_legacy():
    legacy = {"id": "old", "topic": "news", "significance": 3,
              "summary": "A flat legacy paragraph.", "sources": []}
    out = blog_writer._format_insights([legacy])
    assert "Summary: A flat legacy paragraph." in out


def test_prompt_is_grounded_not_navel_gazing():
    prompt = blog_writer._build_prompt([_insight("a1")], [], [])
    assert "world-watch feed" in prompt
    assert "[id: a1]" in prompt
    assert "grounded_in" in prompt
    # The old contrived genre is explicitly steered against, not invited.
    assert "what it is like to be an assistant" in prompt  # only as a prohibition
    assert "columnist" in prompt


# ── grounded-id resolution ────────────────────────────────────────────────────

def test_resolve_grounded_ids_plain_and_bracketed():
    offered = [_insight("a1"), _insight("b2"), _insight("c3")]
    assert blog_writer._resolve_grounded_ids(["a1"], offered) == ["a1"]
    # tolerates the model echoing the bracketed form, dedups, ignores unknowns
    got = blog_writer._resolve_grounded_ids(["[id: b2]", "b2", "zzz"], offered)
    assert got == ["b2"]


def test_resolve_grounded_ids_bad_input():
    assert blog_writer._resolve_grounded_ids(None, [_insight("a1")]) == []
    assert blog_writer._resolve_grounded_ids("a1", [_insight("a1")]) == []


# ── used-id tracking ──────────────────────────────────────────────────────────

def test_mark_and_filter_used_insights(state_file, monkeypatch):
    blog_writer._mark_insights_used(["a1"])
    monkeypatch.setattr(
        blog_writer, "_load_candidate_insights",
        blog_writer._load_candidate_insights,  # keep real, but stub the manager
    )

    class _Ins:
        def __init__(self, d):
            self._d = d
        def to_dict(self):
            return self._d

    class _Mgr:
        def get_insights(self, *a, **k):
            return [_Ins(_insight("a1")), _Ins(_insight("a2"))]

    import src.managers.insights_manager as im
    monkeypatch.setattr(im, "InsightsManager", lambda *a, **k: _Mgr())

    pool = blog_writer._load_candidate_insights()
    # a1 already used -> only fresh a2 offered
    assert [d["id"] for d in pool] == ["a2"]


def test_used_ids_are_capped(state_file):
    blog_writer._mark_insights_used([str(i) for i in range(250)])
    stored = blog_writer._load_state()["used_insight_ids"]
    assert len(stored) == blog_writer._MAX_USED_INSIGHT_IDS
    assert stored[-1] == "249"  # newest kept


# ── refuses to write ungrounded ───────────────────────────────────────────────

@pytest.mark.asyncio
async def test_generate_refuses_without_insights(state_file, monkeypatch):
    monkeypatch.setattr(blog_writer.blog_client, "list_posts", AsyncMock(return_value=[]))
    monkeypatch.setattr(blog_writer.blog_rejections, "recent", lambda n: [])
    monkeypatch.setattr(blog_writer, "_load_candidate_insights", lambda: [])
    complete = AsyncMock()
    monkeypatch.setattr(blog_writer, "_complete", complete)

    with pytest.raises(RuntimeError, match="no recent insights"):
        await blog_writer.generate_draft()
    complete.assert_not_awaited()  # never even calls the model


@pytest.mark.asyncio
async def test_generate_marks_grounded_insight_used(state_file, monkeypatch):
    monkeypatch.setattr(blog_writer.blog_client, "list_posts", AsyncMock(return_value=[]))
    monkeypatch.setattr(blog_writer.blog_rejections, "recent", lambda n: [])
    monkeypatch.setattr(blog_writer, "_load_candidate_insights", lambda: [_insight("a1"), _insight("b2")])
    monkeypatch.setattr(blog_writer, "_complete", AsyncMock(return_value=(
        '{"title": "T", "excerpt": "E", "body_markdown": "B", "grounded_in": ["a1"]}'
    )))
    monkeypatch.setattr(blog_writer.blog_client, "create_post",
                        AsyncMock(return_value={"id": "post1"}))

    await blog_writer.generate_draft()
    assert blog_writer._load_state()["used_insight_ids"] == ["a1"]
