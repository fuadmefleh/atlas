"""Talking Video (WAN 2.2 S2V) REST API.

Mirrors routers/video_production.py but adds file uploads (reference image +
audio) and saved subjects. Generation runs in the background via
skills/s2v/s2v_api.py against on-demand ComfyUI on manchubox.
"""
import shutil
from pathlib import Path
from typing import Optional

from fastapi import (APIRouter, BackgroundTasks, Depends, File, Form,
                     HTTPException, Query, UploadFile)

from skills.s2v import s2v_api as _s2v_api
from skills.s2v import s2v_manager as _mgr
from src.web import config
from src.web.auth import require_api_key

router = APIRouter(prefix="/api/chatty", tags=["s2v"],
                   dependencies=[Depends(require_api_key)])

_IMAGE_EXTS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
_AUDIO_EXTS = {
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/mpeg": "mp3",
    "audio/mp4": "m4a",
    "audio/x-m4a": "m4a",
    "audio/ogg": "ogg",
    "audio/webm": "webm",
}


def _job_upload_dir(job_id: str) -> Path:
    d = config.S2V_JOBS_DIR / "uploads" / job_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _remove_job_uploads(job_id: str) -> None:
    shutil.rmtree(config.S2V_JOBS_DIR / "uploads" / job_id, ignore_errors=True)


@router.get("/s2v-jobs")
async def list_s2v_jobs(limit: int = Query(default=50, ge=1, le=200)):
    return _mgr.list_jobs(limit=limit)


@router.post("/s2v-jobs", status_code=201)
async def create_s2v_job(
    background_tasks: BackgroundTasks,
    audio: UploadFile = File(...),
    image: Optional[UploadFile] = File(default=None),
    subject_id: Optional[str] = Form(default=None),
    prompt: str = Form(default=""),
    resolution: str = Form(default=config.S2V_DEFAULT_RESOLUTION),
):
    if resolution not in config.S2V_RESOLUTIONS:
        raise HTTPException(400, f"resolution must be one of {list(config.S2V_RESOLUTIONS)}")

    # Resolve the reference image: uploaded file OR a saved subject.
    if image is None and not subject_id:
        raise HTTPException(400, "Provide either an image upload or a subject_id")

    job = _mgr.create_job(prompt=prompt.strip(), resolution=resolution, subject_id=subject_id)
    upload_dir = _job_upload_dir(job["id"])

    # Save audio.
    audio_bytes = await audio.read()
    if not audio_bytes:
        _mgr.delete_job(job["id"])
        _remove_job_uploads(job["id"])
        raise HTTPException(400, "Empty audio file")
    audio_ext = _AUDIO_EXTS.get((audio.content_type or "").split(";")[0].strip().lower(), "wav")
    audio_path = upload_dir / f"audio.{audio_ext}"
    audio_path.write_bytes(audio_bytes)

    # Resolve image path.
    if image is not None:
        ext = _IMAGE_EXTS.get((image.content_type or "").split(";")[0].strip().lower(), "png")
        image_bytes = await image.read()
        if not image_bytes:
            _mgr.delete_job(job["id"])
            _remove_job_uploads(job["id"])
            raise HTTPException(400, "Empty image file")
        image_path = upload_dir / f"ref.{ext}"
        image_path.write_bytes(image_bytes)
    else:
        subj_path = _mgr.subject_image_path(subject_id)
        if subj_path is None:
            _mgr.delete_job(job["id"])
            _remove_job_uploads(job["id"])
            raise HTTPException(404, "subject_id not found")
        image_path = subj_path

    async def _run(job_id: str, img: str, aud: str, p: str, res: str):
        _mgr.update_job(job_id, status="generating")
        try:
            result = await _s2v_api.generate_s2v(Path(img), Path(aud), prompt=p, resolution=res)
            if result.get("success"):
                _mgr.update_job(job_id, status="completed", url=result.get("url"))
            else:
                _mgr.update_job(job_id, status="failed", error=result.get("error", "unknown error"))
        except Exception as e:  # noqa: BLE001
            _mgr.update_job(job_id, status="failed", error=str(e))

    background_tasks.add_task(_run, job["id"], str(image_path), str(audio_path),
                             prompt.strip(), resolution)
    return _mgr.get_job(job["id"])


@router.get("/s2v-jobs/{job_id}")
async def get_s2v_job(job_id: str):
    job = _mgr.get_job(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    return job


@router.delete("/s2v-jobs/{job_id}")
async def delete_s2v_job(job_id: str):
    if not _mgr.delete_job(job_id):
        raise HTTPException(404, "Job not found")
    _remove_job_uploads(job_id)
    return {"deleted": True}


@router.get("/s2v-subjects")
async def list_s2v_subjects():
    return _mgr.list_subjects()


@router.post("/s2v-subjects", status_code=201)
async def create_s2v_subject(name: str = Form(...), image: UploadFile = File(...)):
    ext = _IMAGE_EXTS.get((image.content_type or "").split(";")[0].strip().lower())
    if ext is None:
        raise HTTPException(415, "Image must be png, jpeg, or webp")
    data = await image.read()
    if not data:
        raise HTTPException(400, "Empty image file")
    return _mgr.create_subject(name=name.strip() or "Untitled", image_bytes=data, ext=ext)


@router.delete("/s2v-subjects/{subject_id}")
async def delete_s2v_subject(subject_id: str):
    if not _mgr.delete_subject(subject_id):
        raise HTTPException(404, "Subject not found")
    return {"deleted": True}
