"""Image Generation (FLUX.2 [klein]) REST API.

Mirrors routers/s2v.py: a text prompt plus an optional single reference image
(uploaded or a saved subject) produce one image. Generation runs in the
background via skills/imagegen/imagegen_api.py against on-demand ComfyUI on
manchubox, which pauses the resident llama-server for the job.
"""
import shutil
from pathlib import Path
from typing import Optional

from fastapi import (APIRouter, BackgroundTasks, Depends, File, Form,
                     HTTPException, Query, UploadFile)
from fastapi.responses import FileResponse

from skills.imagegen import imagegen_api as _api
from skills.imagegen import imagegen_manager as _mgr
from src.web import config
from src.web.auth import require_api_key

router = APIRouter(prefix="/api/chatty", tags=["imagegen"],
                   dependencies=[Depends(require_api_key)])

_IMAGE_EXTS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}


def _job_upload_dir(job_id: str) -> Path:
    d = config.IMAGEGEN_JOBS_DIR / "uploads" / job_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _remove_job_uploads(job_id: str) -> None:
    shutil.rmtree(config.IMAGEGEN_JOBS_DIR / "uploads" / job_id, ignore_errors=True)


@router.get("/imagegen-jobs")
async def list_imagegen_jobs(limit: int = Query(default=50, ge=1, le=200)):
    return _mgr.list_jobs(limit=limit)


@router.post("/imagegen-jobs", status_code=201)
async def create_imagegen_job(
    background_tasks: BackgroundTasks,
    image: Optional[UploadFile] = File(default=None),
    subject_id: Optional[str] = Form(default=None),
    prompt: str = Form(default=""),
    resolution: str = Form(default=config.IMAGEGEN_DEFAULT_RESOLUTION),
    seed: Optional[int] = Form(default=None),
):
    if resolution not in config.IMAGEGEN_RESOLUTIONS:
        raise HTTPException(400, f"resolution must be one of {list(config.IMAGEGEN_RESOLUTIONS)}")
    if not prompt.strip():
        raise HTTPException(400, "A text prompt is required")

    job = _mgr.create_job(prompt=prompt.strip(), resolution=resolution,
                          seed=seed, subject_id=subject_id)

    # Resolve an optional reference image: uploaded file OR a saved subject.
    image_path: Optional[Path] = None
    if image is not None:
        ext = _IMAGE_EXTS.get((image.content_type or "").split(";")[0].strip().lower())
        if ext is None:
            _mgr.delete_job(job["id"])
            raise HTTPException(415, "Reference image must be png, jpeg, or webp")
        image_bytes = await image.read()
        if not image_bytes:
            _mgr.delete_job(job["id"])
            raise HTTPException(400, "Empty image file")
        upload_dir = _job_upload_dir(job["id"])
        image_path = upload_dir / f"ref.{ext}"
        image_path.write_bytes(image_bytes)
    elif subject_id:
        subj_path = _mgr.subject_image_path(subject_id)
        if subj_path is None:
            _mgr.delete_job(job["id"])
            raise HTTPException(404, "subject_id not found")
        image_path = subj_path

    async def _run(job_id: str, ref: Optional[str], p: str, res: str, sd: Optional[int]):
        _mgr.update_job(job_id, status="generating")
        try:
            result = await _api.generate_image(
                prompt=p, resolution=res,
                reference_path=Path(ref) if ref else None, seed=sd)
            if result.get("success"):
                _mgr.update_job(job_id, status="completed", url=result.get("url"),
                                seed=result.get("seed"))
            else:
                _mgr.update_job(job_id, status="failed", error=result.get("error", "unknown error"))
        except Exception as e:  # noqa: BLE001
            _mgr.update_job(job_id, status="failed", error=str(e))

    background_tasks.add_task(_run, job["id"], str(image_path) if image_path else None,
                             prompt.strip(), resolution, seed)
    return _mgr.get_job(job["id"])


@router.get("/imagegen-jobs/{job_id}")
async def get_imagegen_job(job_id: str):
    job = _mgr.get_job(job_id)
    if job is None:
        raise HTTPException(404, "Job not found")
    return job


@router.delete("/imagegen-jobs/{job_id}")
async def delete_imagegen_job(job_id: str):
    if not _mgr.delete_job(job_id):
        raise HTTPException(404, "Job not found")
    _remove_job_uploads(job_id)
    return {"deleted": True}


@router.get("/imagegen-subjects")
async def list_imagegen_subjects():
    return _mgr.list_subjects()


@router.post("/imagegen-subjects", status_code=201)
async def create_imagegen_subject(name: str = Form(...), image: UploadFile = File(...)):
    ext = _IMAGE_EXTS.get((image.content_type or "").split(";")[0].strip().lower())
    if ext is None:
        raise HTTPException(415, "Image must be png, jpeg, or webp")
    data = await image.read()
    if not data:
        raise HTTPException(400, "Empty image file")
    return _mgr.create_subject(name=name.strip() or "Untitled", image_bytes=data, ext=ext)


@router.get("/imagegen-subjects/{subject_id}/image")
async def get_imagegen_subject_image(subject_id: str):
    path = _mgr.subject_image_path(subject_id)
    if path is None or not path.exists():
        raise HTTPException(404, "Subject not found")
    return FileResponse(path)


@router.delete("/imagegen-subjects/{subject_id}")
async def delete_imagegen_subject(subject_id: str):
    if not _mgr.delete_subject(subject_id):
        raise HTTPException(404, "Subject not found")
    return {"deleted": True}
