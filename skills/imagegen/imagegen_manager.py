"""Image-generation (FLUX.2 [klein]) job + subject stores — JSON-backed,
mirroring skills/s2v/s2v_manager.py.

Jobs track: queued -> starting_comfy -> uploading -> generating ->
downloading -> completed/failed. The actual ComfyUI work is done by
skills/imagegen/imagegen_api.py, driven from src/web/routers/imagegen.py; this
module only persists records and reusable reference-subject images.
"""
import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from src.core.file_lock import locked
from src.web import config


def _jobs_file() -> Path:
    return config.IMAGEGEN_JOBS_DIR / "jobs.json"


def _load_jobs() -> List[dict]:
    config.IMAGEGEN_JOBS_DIR.mkdir(parents=True, exist_ok=True)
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
    config.IMAGEGEN_JOBS_DIR.mkdir(parents=True, exist_ok=True)
    with locked(_jobs_file()):
        with open(_jobs_file(), "w") as fh:
            json.dump(jobs, fh, indent=2, default=str)


def create_job(*, prompt: str, resolution: str, seed: Optional[int] = None,
               subject_id: Optional[str] = None) -> dict:
    now = datetime.now().isoformat()
    job = {
        "id": uuid.uuid4().hex[:12],
        "prompt": prompt,
        "resolution": resolution,
        "seed": seed,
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


def _subjects_file() -> Path:
    return config.IMAGEGEN_SUBJECTS_DIR / "subjects.json"


def _load_subjects() -> List[dict]:
    config.IMAGEGEN_SUBJECTS_DIR.mkdir(parents=True, exist_ok=True)
    f = _subjects_file()
    if not f.exists():
        return []
    try:
        with open(f) as fh:
            data = json.load(fh)
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def _save_subjects(subjects: List[dict]) -> None:
    config.IMAGEGEN_SUBJECTS_DIR.mkdir(parents=True, exist_ok=True)
    with locked(_subjects_file()):
        with open(_subjects_file(), "w") as fh:
            json.dump(subjects, fh, indent=2, default=str)


def create_subject(*, name: str, image_bytes: bytes, ext: str) -> dict:
    config.IMAGEGEN_SUBJECTS_DIR.mkdir(parents=True, exist_ok=True)
    subject_id = uuid.uuid4().hex[:12]
    filename = f"{subject_id}.{ext}"
    (config.IMAGEGEN_SUBJECTS_DIR / filename).write_bytes(image_bytes)
    subject = {
        "id": subject_id,
        "name": name,
        "image_filename": filename,
        "created_at": datetime.now().isoformat(),
    }
    subjects = _load_subjects()
    subjects.insert(0, subject)
    _save_subjects(subjects)
    return dict(subject)


def list_subjects() -> List[dict]:
    return _load_subjects()


def get_subject(subject_id: str) -> Optional[dict]:
    for s in _load_subjects():
        if s["id"] == subject_id:
            return dict(s)
    return None


def subject_image_path(subject_id: str) -> Optional[Path]:
    s = get_subject(subject_id)
    if not s:
        return None
    return config.IMAGEGEN_SUBJECTS_DIR / s["image_filename"]


def delete_subject(subject_id: str) -> bool:
    subjects = _load_subjects()
    target = next((s for s in subjects if s["id"] == subject_id), None)
    if target is None:
        return False
    img = config.IMAGEGEN_SUBJECTS_DIR / target["image_filename"]
    if img.exists():
        img.unlink()
    _save_subjects([s for s in subjects if s["id"] != subject_id])
    return True
