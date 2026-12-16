"""Cameras page API: eufy snapshots, live view, clips, events, and chat describe."""
import re

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse

from src.managers import eufy, faces
from src.web.auth import require_api_key, require_api_key_flexible

router = APIRouter(prefix="/api/chatty/cameras", tags=["cameras"], dependencies=[Depends(require_api_key_flexible)])

_SAFE = re.compile(r"^[A-Za-z0-9._-]+$")
_SAFE_PERSON = re.compile(r"^[A-Za-z0-9 _-]+$")       # folder names may hold spaces


def _safe_file(filename: str) -> bool:
    return bool(_SAFE.match(filename)) and ".." not in filename


def _client() -> eufy.EufyClient:
    if eufy.client is None or not eufy.client.connected:
        raise HTTPException(status_code=503, detail="eufy integration isn't connected")
    return eufy.client


def _cam(sn: str) -> str:
    if eufy.client is None or sn not in eufy.client.cameras:
        raise HTTPException(status_code=404, detail="No such camera")
    return sn


@router.get("/overview")
def overview():
    if eufy.client is None:
        return {"connected": False, "error": "disabled", "cameras": [], "events": []}
    return {
        "connected": eufy.client.connected,
        "error": eufy.client.last_error,
        "cameras": eufy.client.list_cameras(),
        "events": eufy.recent_events(60),
    }


@router.get("/{sn}/snapshot")
async def snapshot(sn: str, live: bool = Query(False)):
    _cam(sn)
    client = _client()
    try:
        path = await client.snapshot(sn, max_age=0 if live else eufy.SNAPSHOT_TTL)
    except eufy.EufyError as e:
        raise HTTPException(status_code=503, detail=str(e))
    if not path or not path.exists():
        raise HTTPException(status_code=503, detail="couldn't capture a frame")
    return FileResponse(path, media_type="image/jpeg",
                        headers={"Cache-Control": "no-store"})


@router.post("/{sn}/live/start")
async def live_start(sn: str):
    _cam(sn)
    try:
        await _client().go_live(sn)
    except eufy.EufyError as e:
        raise HTTPException(status_code=503, detail=str(e))
    return {"ok": True}


@router.post("/{sn}/live/heartbeat")
async def live_heartbeat(sn: str):
    _cam(sn)
    await _client().go_live(sn)
    return {"ok": True}


@router.post("/{sn}/live/stop")
async def live_stop(sn: str):
    _cam(sn)
    if eufy.client:
        await eufy.client.end_live(sn)
    return {"ok": True}


@router.post("/{sn}/clip")
async def clip(sn: str):
    _cam(sn)
    try:
        path = await _client().record_clip(sn)
    except eufy.EufyError as e:
        raise HTTPException(status_code=503, detail=str(e))
    if not path:
        raise HTTPException(status_code=503, detail="recording failed")
    name = eufy.client.cameras[sn].get("name", sn)
    eufy.record_event(sn, name, "Clip", clip=path.name)
    return {"ok": True, "clip": path.name}


@router.get("/{sn}/describe")
async def describe(sn: str):
    _cam(sn)
    try:
        return {"description": await _client().describe(sn)}
    except eufy.EufyError as e:
        raise HTTPException(status_code=503, detail=str(e))


# ── face enrollment (People) ──────────────────────────────────────────────────

@router.get("/people")
def people():
    return {"people": faces.list_people(), "available": faces.available()}


@router.get("/media/face/{person}/{filename}")
def face_file(person: str, filename: str):
    if not _SAFE_PERSON.match(person) or not _safe_file(filename):
        raise HTTPException(status_code=400, detail="bad name")
    path = faces.FACES_DIR / person / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(path, media_type="image/jpeg")


@router.post("/people/{name}", dependencies=[Depends(require_api_key)])
async def add_person_photo(name: str, file: UploadFile = File(...)):
    result = faces.add_photo(name, await file.read())
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "could not add face"))
    return result


@router.post("/people/{name}/from-event/{event_id}", dependencies=[Depends(require_api_key)])
def add_person_from_event(name: str, event_id: int):
    ev = next((e for e in eufy.recent_events(500) if e["id"] == event_id), None)
    if not ev or not ev.get("snapshot"):
        raise HTTPException(status_code=404, detail="no snapshot for that event")
    path = eufy.SNAP_DIR / ev["snapshot"]
    if not path.exists():
        raise HTTPException(status_code=404, detail="snapshot file missing")
    result = faces.add_photo(name, path.read_bytes(), crop=True)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "could not add face"))
    return result


@router.post("/people/{name}/rename", dependencies=[Depends(require_api_key)])
def rename_person(name: str, new_name: str = Body(..., embed=True)):
    result = faces.rename_person(name, new_name)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "could not rename"))
    return result


@router.delete("/people/{name}", dependencies=[Depends(require_api_key)])
def delete_person(name: str):
    faces.delete_person(name)
    return {"ok": True}


@router.delete("/people/{name}/face/{filename}", dependencies=[Depends(require_api_key)])
def delete_person_face(name: str, filename: str):
    if not _safe_file(filename):
        raise HTTPException(status_code=400, detail="bad name")
    faces.delete_photo(name, filename)
    return {"ok": True}


@router.get("/media/snapshot/{filename}")
def snapshot_file(filename: str):
    if not _SAFE.match(filename):
        raise HTTPException(status_code=400, detail="bad name")
    path = eufy.SNAP_DIR / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(path, media_type="image/jpeg")


@router.get("/media/clip/{filename}")
def clip_file(filename: str):
    if not _SAFE.match(filename):
        raise HTTPException(status_code=400, detail="bad name")
    path = eufy.CLIP_DIR / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail="not found")
    # inline (not attachment) so the clip plays in the page instead of downloading.
    return FileResponse(path, media_type="video/mp4", content_disposition_type="inline")
