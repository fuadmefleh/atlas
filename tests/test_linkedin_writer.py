"""Tests for the "Posts by Atlas" LinkedIn writer manager.

Covers the pure store/dedup/parse logic and the LLM-backed flows with the chat
call stubbed out, so nothing here makes a network request. The store files are
redirected into a tmp dir per test via monkeypatching src.web.config.
"""
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.managers import linkedin_writer as lw
from src.web import config


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    """Point every LinkedIn store file at a fresh tmp dir for each test."""
    monkeypatch.setattr(config, "LINKEDIN_STYLE_FILE", tmp_path / "style.json")
    monkeypatch.setattr(config, "LINKEDIN_TOPICS_FILE", tmp_path / "topics.json")
    monkeypatch.setattr(config, "LINKEDIN_IDEAS_FILE", tmp_path / "ideas.json")
    monkeypatch.setattr(config, "LINKEDIN_DRAFTS_FILE", tmp_path / "drafts.json")
    monkeypatch.setattr(config, "LINKEDIN_POSTS_STATE_FILE", tmp_path / "state.json")
    yield


# ── JSON extraction ───────────────────────────────────────────────────────────

def test_extract_json_object_plain():
    assert lw._extract_json('{"a": 1}') == {"a": 1}


def test_extract_json_array_in_fence():
    text = 'Here you go:\n```json\n[{"angle": "x"}]\n```'
    assert lw._extract_json(text) == [{"angle": "x"}]


def test_extract_json_object_with_surrounding_prose():
    assert lw._extract_json('sure: {"body": "hi"} done') == {"body": "hi"}


def test_extract_json_garbage_returns_none():
    assert lw._extract_json("not json at all") is None


# ── Topics ────────────────────────────────────────────────────────────────────

def test_set_topics_dedups_case_insensitively_and_trims():
    out = lw.set_topics(["AI agents", "  ai agents ", "E-commerce", ""])
    assert out == ["AI agents", "E-commerce"]
    assert lw.get_topics() == ["AI agents", "E-commerce"]


# ── Style ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_derive_style_persists_examples_and_profile(monkeypatch):
    monkeypatch.setattr(lw, "_complete", AsyncMock(return_value='{"profile": "Terse and wry."}'))
    state = await lw.derive_style("Post one.\n\nPost two.")
    assert state["profile"] == "Terse and wry."
    assert "Post one." in state["examples"]
    # Persisted, so a later read returns the same profile.
    assert lw.get_style()["profile"] == "Terse and wry."


@pytest.mark.asyncio
async def test_derive_style_empty_examples_raises():
    with pytest.raises(ValueError):
        await lw.derive_style("   ")


@pytest.mark.asyncio
async def test_derive_style_falls_back_to_raw_prose_when_not_json(monkeypatch):
    monkeypatch.setattr(lw, "_complete", AsyncMock(return_value="Just prose, no JSON here."))
    state = await lw.derive_style("Example post.")
    assert state["profile"] == "Just prose, no JSON here."


# ── Ideas ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_generate_ideas_appends_and_dedups(monkeypatch):
    monkeypatch.setattr(lw, "_insight_seeds", lambda limit=12: [])
    # Two ideas, one of which duplicates an existing open idea's angle.
    lw._save_ideas([{
        "id": "old", "angle": "Why demos lie", "rationale": "", "source": "original",
        "status": "open", "created_at": "2026-01-01T00:00:00",
    }])
    payload = '[{"angle": "Why demos lie", "rationale": "dup", "source": "original"},' \
              ' {"angle": "Ship smaller", "rationale": "new", "source": "topic"}]'
    monkeypatch.setattr(lw, "_complete", AsyncMock(return_value=payload))

    fresh = await lw.generate_ideas(count=2)
    assert [i["angle"] for i in fresh] == ["Ship smaller"]
    # Queue now holds the original plus the one fresh idea, no duplicate.
    angles = sorted(i["angle"] for i in lw.list_ideas())
    assert angles == ["Ship smaller", "Why demos lie"]


@pytest.mark.asyncio
async def test_generate_ideas_non_array_raises(monkeypatch):
    monkeypatch.setattr(lw, "_insight_seeds", lambda limit=12: [])
    monkeypatch.setattr(lw, "_complete", AsyncMock(return_value='{"not": "an array"}'))
    with pytest.raises(RuntimeError):
        await lw.generate_ideas(count=3)


def test_dismiss_and_list_ideas():
    lw._save_ideas([
        {"id": "a", "angle": "A", "rationale": "", "source": "original", "status": "open", "created_at": "1"},
        {"id": "b", "angle": "B", "rationale": "", "source": "original", "status": "open", "created_at": "2"},
    ])
    assert lw.dismiss_idea("a") is True
    open_ids = [i["id"] for i in lw.list_ideas()]
    assert open_ids == ["b"]
    # Dismissed still visible when explicitly included.
    assert len(lw.list_ideas(include_dismissed=True)) == 2
    assert lw.dismiss_idea("missing") is False


# ── Drafts ────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_generate_draft_from_idea_retires_it(monkeypatch):
    lw._save_ideas([{
        "id": "idea1", "angle": "Ship smaller", "rationale": "", "source": "topic",
        "status": "open", "created_at": "1",
    }])
    monkeypatch.setattr(lw, "_complete", AsyncMock(return_value='{"body": "Ship smaller. Really."}'))

    draft = await lw.generate_draft(idea_id="idea1")
    assert draft["body"] == "Ship smaller. Really."
    assert draft["angle"] == "Ship smaller"
    # Idea drops out of the open queue (marked used), draft is saved.
    assert lw.list_ideas() == []
    assert len(lw.list_drafts()) == 1


@pytest.mark.asyncio
async def test_generate_draft_from_seed(monkeypatch):
    monkeypatch.setattr(lw, "_complete", AsyncMock(return_value='{"body": "A post."}'))
    draft = await lw.generate_draft(seed="a lesson from launch week")
    assert draft["body"] == "A post."
    assert draft["idea_id"] is None
    assert draft["angle"] == "a lesson from launch week"


@pytest.mark.asyncio
async def test_generate_draft_requires_idea_or_seed():
    with pytest.raises(ValueError):
        await lw.generate_draft()


@pytest.mark.asyncio
async def test_generate_draft_unknown_idea_raises():
    with pytest.raises(ValueError):
        await lw.generate_draft(idea_id="nope")


def test_update_and_delete_draft():
    lw._save_drafts([{
        "id": "d1", "body": "old", "angle": "", "idea_id": None,
        "created_at": "1", "updated_at": "1",
    }])
    updated = lw.update_draft("d1", "new body")
    assert updated["body"] == "new body"
    assert lw.update_draft("missing", "x") is None
    assert lw.delete_draft("d1") is True
    assert lw.delete_draft("d1") is False


# ── Scheduler gate ────────────────────────────────────────────────────────────

def test_ideas_due_when_never_run():
    assert lw._ideas_due() is True


def test_touch_idea_run_sets_due_false(monkeypatch):
    monkeypatch.setattr(config, "LINKEDIN_IDEA_INTERVAL_HOURS", 24)
    lw.touch_idea_run()
    assert lw.last_idea_run_at() is not None
    assert lw._ideas_due() is False
    assert lw.next_idea_due_at() is not None
