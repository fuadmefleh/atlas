"""API for "Posts by Atlas" - the LinkedIn post writer.

Atlas learns the user's voice from pasted examples, keeps a queue of suggested
post ideas, and drafts full posts in that voice (see
src/managers/linkedin_writer.py). Everything is copy-paste only: there is no
publish endpoint here, because posts leave the app by the user copying them into
LinkedIn themselves. This router deliberately never touches the read-only
LinkedIn cookie integration.
"""
import logging
from typing import List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel

from src.managers import linkedin_writer
from src.web.auth import require_api_key

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/chatty/linkedin-posts",
    tags=["linkedin-posts"],
    dependencies=[Depends(require_api_key)],
)

# In-process generation guards. Both style-derivation and idea/draft generation
# are single slow LLM calls; these stop a second concurrent request from piling
# on (mirrors the blog router's one-scan guard). Separate flags so learning a
# style doesn't block drafting and vice versa.
_gen = {"ideas": False, "draft": False, "style": False, "error": None}


# ── Request models ────────────────────────────────────────────────────────────

class ExamplesIn(BaseModel):
    examples: str


class ProfileIn(BaseModel):
    profile: str


class TopicsIn(BaseModel):
    topics: List[str]


class SuggestIn(BaseModel):
    count: int = 6


class DraftIn(BaseModel):
    idea_id: Optional[str] = None
    seed: Optional[str] = None


class DraftUpdateIn(BaseModel):
    body: str


# ── Status ────────────────────────────────────────────────────────────────────

@router.get("/status")
async def status():
    style = linkedin_writer.get_style()
    return {
        "generating": _gen,
        "has_style": bool(style.get("profile")),
        "topics_count": len(linkedin_writer.get_topics()),
        "open_ideas": len(linkedin_writer.list_ideas()),
        "drafts_count": len(linkedin_writer.list_drafts()),
        "last_idea_run_at": linkedin_writer.last_idea_run_at(),
        "next_idea_due_at": linkedin_writer.next_idea_due_at(),
    }


# ── Style ─────────────────────────────────────────────────────────────────────

@router.get("/style")
async def get_style():
    return linkedin_writer.get_style()


async def _run_style(examples: str):
    _gen["style"] = True
    _gen["error"] = None
    try:
        await linkedin_writer.derive_style(examples)
    except Exception as exc:  # noqa: BLE001 - surface to UI
        logger.exception("Style derivation failed")
        _gen["error"] = str(exc)
    finally:
        _gen["style"] = False


@router.post("/style/learn", status_code=202)
async def learn_style(body: ExamplesIn, background_tasks: BackgroundTasks):
    if not body.examples.strip():
        raise HTTPException(status_code=400, detail="Paste at least one example post to learn from.")
    if _gen["style"]:
        raise HTTPException(status_code=409, detail="Already learning a style.")
    # Persist the raw examples immediately so they survive even if derivation
    # fails; the background task overwrites with examples + profile on success.
    background_tasks.add_task(_run_style, body.examples)
    return {"started": True}


@router.put("/style")
async def put_style(body: ProfileIn):
    """Hand-edit the derived profile."""
    return linkedin_writer.set_profile(body.profile)


# ── Topics ────────────────────────────────────────────────────────────────────

@router.get("/topics")
async def get_topics():
    return {"topics": linkedin_writer.get_topics()}


@router.put("/topics")
async def put_topics(body: TopicsIn):
    return {"topics": linkedin_writer.set_topics(body.topics)}


# ── Ideas ─────────────────────────────────────────────────────────────────────

@router.get("/ideas")
async def get_ideas(include_dismissed: bool = False):
    return linkedin_writer.list_ideas(include_dismissed=include_dismissed)


async def _run_ideas(count: int):
    _gen["ideas"] = True
    _gen["error"] = None
    # Advance the interval clock so the scheduler won't also fire right after.
    linkedin_writer.touch_idea_run()
    try:
        await linkedin_writer.generate_ideas(count=count)
    except Exception as exc:  # noqa: BLE001
        logger.exception("On-demand idea generation failed")
        _gen["error"] = str(exc)
    finally:
        _gen["ideas"] = False


@router.post("/ideas/suggest", status_code=202)
async def suggest_ideas(body: SuggestIn, background_tasks: BackgroundTasks):
    if _gen["ideas"]:
        raise HTTPException(status_code=409, detail="Already generating ideas.")
    count = max(1, min(body.count, 12))
    background_tasks.add_task(_run_ideas, count)
    return {"started": True}


@router.post("/ideas/{idea_id}/dismiss")
async def dismiss_idea(idea_id: str):
    if not linkedin_writer.dismiss_idea(idea_id):
        raise HTTPException(status_code=404, detail="Idea not found.")
    return {"dismissed": True}


@router.delete("/ideas/{idea_id}")
async def delete_idea(idea_id: str):
    if not linkedin_writer.delete_idea(idea_id):
        raise HTTPException(status_code=404, detail="Idea not found.")
    return {"deleted": True}


# ── Drafts ────────────────────────────────────────────────────────────────────

@router.get("/drafts")
async def get_drafts():
    return linkedin_writer.list_drafts()


async def _run_draft(idea_id: Optional[str], seed: Optional[str]):
    _gen["draft"] = True
    _gen["error"] = None
    try:
        await linkedin_writer.generate_draft(idea_id=idea_id, seed=seed)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Draft generation failed")
        _gen["error"] = str(exc)
    finally:
        _gen["draft"] = False


@router.post("/drafts", status_code=202)
async def create_draft(body: DraftIn, background_tasks: BackgroundTasks):
    if not body.idea_id and not (body.seed and body.seed.strip()):
        raise HTTPException(status_code=400, detail="Provide an idea or a seed to draft from.")
    if _gen["draft"]:
        raise HTTPException(status_code=409, detail="A draft is already being written.")
    background_tasks.add_task(_run_draft, body.idea_id, body.seed)
    return {"started": True}


@router.put("/drafts/{draft_id}")
async def edit_draft(draft_id: str, body: DraftUpdateIn):
    updated = linkedin_writer.update_draft(draft_id, body.body)
    if updated is None:
        raise HTTPException(status_code=404, detail="Draft not found.")
    return updated


@router.delete("/drafts/{draft_id}")
async def remove_draft(draft_id: str):
    if not linkedin_writer.delete_draft(draft_id):
        raise HTTPException(status_code=404, detail="Draft not found.")
    return {"deleted": True}
