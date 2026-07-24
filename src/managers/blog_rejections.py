"""Persistent store of rejected "Notes by Atlas" drafts.

When a human rejects a draft, the post is deleted from the chatty-notes sidecar
(see src/web/routers/blog.py), so its learning signal would otherwise be lost.
This module keeps that signal on the Python side: the rejected draft's title and
excerpt plus an optional free-text reason. blog_writer.generate_draft() feeds the
most recent records back into the generation prompt so future drafts drift away
from the kind of post the user keeps rejecting.

Local-JSON idiom, same as blog_writer's *_state.json and the LinkedIn writer's
data files. Only title/excerpt/reason are stored - never full post bodies.
"""
import json
import logging
from datetime import datetime
from typing import Any, Dict, List

from src.web import config

logger = logging.getLogger(__name__)


def _load() -> List[Dict[str, Any]]:
    """All records in file order (oldest first). Tolerates a missing or corrupt
    file by returning an empty list, mirroring blog_writer._load_state."""
    try:
        with open(config.BLOG_REJECTIONS_FILE, "r") as fh:
            data = json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else []


def _save(records: List[Dict[str, Any]]) -> None:
    config.BLOG_REJECTIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(config.BLOG_REJECTIONS_FILE, "w") as fh:
        json.dump(records, fh, indent=2)


def record(post: Dict[str, Any], reason: str) -> Dict[str, Any]:
    """Append a rejection built from the sidecar post dict and an optional reason.

    Dedups by post id (a re-record replaces the prior entry, latest wins) and
    stamps rejected_at = now. Returns the stored record."""
    entry = {
        "id": str(post.get("id") or ""),
        "title": str(post.get("title") or "").strip(),
        "excerpt": str(post.get("excerpt") or "").strip(),
        "reason": (reason or "").strip(),
        "rejected_at": datetime.now().isoformat(),
    }
    records = [r for r in _load() if r.get("id") != entry["id"]]
    records.append(entry)
    _save(records)
    logger.info("Recorded blog rejection %s: %r", entry["id"], entry["title"])
    return entry


def all() -> List[Dict[str, Any]]:  # noqa: A003 - deliberate, reads naturally
    """Every rejection, newest first."""
    return list(reversed(_load()))


def recent(n: int) -> List[Dict[str, Any]]:
    """The n most recent rejections, newest first."""
    return all()[: max(0, n)]


def remove(post_id: str) -> bool:
    """Drop the record with this id. Returns whether one was removed. Pruning a
    record immediately stops it influencing the next generation, which reads the
    file fresh each run."""
    records = _load()
    kept = [r for r in records if r.get("id") != post_id]
    if len(kept) == len(records):
        return False
    _save(kept)
    logger.info("Removed blog rejection %s", post_id)
    return True
