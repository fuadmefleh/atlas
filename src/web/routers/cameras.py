"""Cameras page API: eufy snapshots, live view, clips, events, and chat describe."""
import re

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse

from src.managers import eufy
from src.web.auth import require_api_key_flexible

router = APIRouter(prefix="/api/chatty/cameras", tags=["cameras"], dependencies=[Depends(require_api_key_flexible)])

_SAFE = re.compile(r"^[A-Za-z0-9._-]+$")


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
    return FileResponse(path, media_type="video/mp4", filename=filename)
