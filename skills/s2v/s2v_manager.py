"""Talking-video (WAN 2.2 S2V) job + subject stores — JSON-backed, mirroring
skills/video_production/video_manager.py.

Jobs track: queued -> starting_comfy -> uploading -> generating ->
downloading -> completed/failed. The actual ComfyUI work is done by
skills/s2v/s2v_api.py, driven from src/web/routers/s2v.py; this module only
persists records and reference-subject images.
"""
import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from src.core.file_lock import locked
from src.web import config


def _jobs_file() -> Path:
    return config.S2V_JOBS_DIR / "jobs.json"


def _load_jobs() -> List[dict]:
    config.S2V_JOBS_DIR.mkdir(parents=True, exist_ok=True)
    f = _jobs_file()
    if not f.exists():
        return []
    try:
        with open(f) as fh:
            data = json.load(fh)
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def _save_jobs(jobs: List[dict]) -> None:
    config.S2V_JOBS_DIR.mkdir(parents=True, exist_ok=True)
    with locked(_jobs_file()):
        with open(_jobs_file(), "w") as fh:
            json.dump(jobs, fh, indent=2, default=str)


def create_job(*, prompt: str, resolution: str, subject_id: Optional[str] = None) -> dict:
    now = datetime.now().isoformat()
    job = {
        "id": uuid.uuid4().hex[:12],
        "prompt": prompt,
        "resolution": resolution,
        "subject_id": subject_id,
        "status": "queued",
        "url": None,
        "error": None,
        "created_at": now,
        "updated_at": now,
    }
    jobs = _load_jobs()
    jobs.insert(0, job)
    _save_jobs(jobs)
    return dict(job)


def get_job(job_id: str) -> Optional[dict]:
    for job in _load_jobs():
        if job["id"] == job_id:
            return dict(job)
    return None


def update_job(job_id: str, **kwargs) -> Optional[dict]:
    jobs = _load_jobs()
    for idx, job in enumerate(jobs):
        if job["id"] == job_id:
            job.update(kwargs)
            job["updated_at"] = datetime.now().isoformat()
            jobs[idx] = job
            _save_jobs(jobs)
            return dict(job)
    return None


def delete_job(job_id: str) -> bool:
    jobs = _load_jobs()
    kept = [j for j in jobs if j["id"] != job_id]
    if len(kept) == len(jobs):
        return False
    _save_jobs(kept)
    return True


def list_jobs(limit: int = 50) -> List[dict]:
    return _load_jobs()[:limit]
