"""Tests for the 'Notes by Atlas' rejection-learning feature.

Covers the rejection store (record/recent/all/remove), the prompt injection in
blog_writer, and the reject endpoint's record-after-delete ordering.
"""
from unittest.mock import AsyncMock

import pytest

from src.managers import blog_rejections, blog_writer
from src.web import config


@pytest.fixture
def rejections_file(tmp_path, monkeypatch):
    """Point the store at a scratch file, never the real data/blog_rejections.json."""
    path = tmp_path / "blog_rejections.json"
    monkeypatch.setattr(config, "BLOG_REJECTIONS_FILE", path)
    return path


def _post(pid, title="A title", excerpt="An excerpt"):
    return {"id": pid, "title": title, "excerpt": excerpt}


# ── store ─────────────────────────────────────────────────────────────────────

def test_record_and_all_roundtrip(rejections_file):
    blog_rejections.record(_post("1", "First"), "too abstract")
    blog_rejections.record(_post("2", "Second"), "")

    records = blog_rejections.all()
    assert [r["title"] for r in records] == ["Second", "First"]  # newest first
    assert records[1]["reason"] == "too abstract"
    assert records[0]["reason"] == ""  # empty reason stored as ""
    assert "rejected_at" in records[0]


def test_record_dedups_by_id(rejections_file):
    blog_rejections.record(_post("1", "Original"), "reason one")
    blog_rejections.record(_post("1", "Rewritten"), "reason two")

    records = blog_rejections.all()
    assert len(records) == 1
    assert records[0]["title"] == "Rewritten"
    assert records[0]["reason"] == "reason two"


def test_recent_caps_and_orders(rejections_file):
    for i in range(5):
        blog_rejections.record(_post(str(i), f"T{i}"), "")
    recent = blog_rejections.recent(3)
    assert [r["title"] for r in recent] == ["T4", "T3", "T2"]


def test_remove(rejections_file):
    blog_rejections.record(_post("1"), "")
    blog_rejections.record(_post("2"), "")
    assert blog_rejections.remove("1") is True
    assert blog_rejections.remove("nope") is False
    assert [r["id"] for r in blog_rejections.all()] == ["2"]


def test_missing_and_corrupt_file_are_empty(rejections_file):
    assert blog_rejections.all() == []
    rejections_file.write_text("{ not json")
    assert blog_rejections.all() == []


def test_reason_is_stripped(rejections_file):
    blog_rejections.record(_post("1"), "  trailing space  ")
    assert blog_rejections.all()[0]["reason"] == "trailing space"


# ── prompt injection ──────────────────────────────────────────────────────────

_INSIGHT = {"id": "abc", "topic": "ai", "significance": 4, "headline": "A real thing",
            "what_happened": "It happened", "why_it_matters": "It matters", "sources": []}


def test_prompt_omits_block_when_no_rejections():
    prompt = blog_writer._build_prompt([_INSIGHT], ["Some title"], [])
    assert "rejected before publishing" not in prompt


def test_prompt_includes_rejections_with_and_without_reason():
    rejections = [
        {"title": "Boring one", "excerpt": "About nothing", "reason": "too vague"},
        {"title": "Silent one", "excerpt": "No excuse", "reason": ""},
    ]
    prompt = blog_writer._build_prompt([_INSIGHT], [], rejections)
    assert "rejected before publishing" in prompt
    assert '"Boring one" — About nothing Rejected because: too vague' in prompt
    # No reason -> no "Rejected because" clause for that line.
    assert '"Silent one" — No excuse\n' in prompt
    assert "No excuse Rejected because" not in prompt


# ── endpoint ──────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_reject_endpoint_records_after_delete(rejections_file, monkeypatch):
    from src.web.routers import blog

    monkeypatch.setattr(blog.blog_client, "get_post",
                        AsyncMock(return_value=_post("99", "Doomed", "gone soon")))
    delete = AsyncMock()
    monkeypatch.setattr(blog.blog_client, "delete_post", delete)

    result = await blog.reject_post("99", blog.RejectRequest(reason="not my voice"))

    delete.assert_awaited_once_with("99")
    assert result["rejected"] is True
    stored = blog_rejections.all()
    assert len(stored) == 1
    assert stored[0]["title"] == "Doomed"
    assert stored[0]["reason"] == "not my voice"


@pytest.mark.asyncio
async def test_reject_endpoint_records_nothing_when_delete_fails(rejections_file, monkeypatch):
    from src.web.routers import blog
    from fastapi import HTTPException

    monkeypatch.setattr(blog.blog_client, "get_post",
                        AsyncMock(return_value=_post("99", "Doomed")))
    monkeypatch.setattr(blog.blog_client, "delete_post",
                        AsyncMock(side_effect=blog.blog_client.BlogClientError(500, "boom")))

    with pytest.raises(HTTPException):
        await blog.reject_post("99", blog.RejectRequest(reason="x"))

    assert blog_rejections.all() == []
