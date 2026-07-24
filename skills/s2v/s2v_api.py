"""WAN 2.2 S2V ComfyUI client.

Flow: ensure ComfyUI is up (via comfy-launcher) -> upload the reference image
and driving audio -> patch the workflow graph -> submit -> poll history ->
download the produced video -> save it into the chat uploads dir so the web
server serves it at /api/chatty/chat-media/<file> (same path video_api.py uses).
"""
import asyncio
import json
import math
import os
import subprocess
import uuid
from pathlib import Path
from typing import Optional

import aiohttp

from src.core import config as core_config
from src.web import config

_WORKFLOW_PATH = Path(__file__).parent / "workflow_s2v.json"
_POLL_INTERVAL = 3
_POLL_MAX_ATTEMPTS = 200  # up to 10 minutes


def _load_workflow() -> dict:
    with open(_WORKFLOW_PATH) as f:
        return json.load(f)


def _chat_uploads_dir() -> Path:
    d = core_config.MEMORY_DIR / core_config.WEB_USER_ID / "uploads" / "chat"
    d.mkdir(parents=True, exist_ok=True)
    return d


def audio_seconds(path: Path) -> float:
    """Duration of an audio file in seconds, via ffprobe."""
    out = subprocess.check_output(
        ["ffprobe", "-v", "quiet", "-print_format", "json",
         "-show_format", str(path)]
    )
    return float(json.loads(out)["format"]["duration"])


def extension_count(seconds: float) -> int:
    frames = seconds * 16
    return max(1, math.ceil(frames / 77))


def _find_node(workflow: dict, *, class_type: str, title_contains: Optional[str] = None):
    for node in workflow.values():
        if node.get("class_type") != class_type:
            continue
        if title_contains:
            title = (node.get("_meta") or {}).get("title", "")
            if title_contains.lower() not in title.lower():
                continue
        return node
    return None


def patch_workflow(workflow: dict, *, image_name: str, audio_name: str,
                   prompt: str, width: int, height: int, total_frames: int) -> dict:
    """Inject job inputs into the graph. Nodes are located by class_type (and
    title for the positive prompt) so the code survives node-id changes when the
    template is re-captured. See deploy/manchubox/README.md 'Workflow node map'.
    """
    img = _find_node(workflow, class_type="LoadImage")
    if img:
        img["inputs"]["image"] = image_name
    aud = _find_node(workflow, class_type="LoadAudio")
    if aud:
        aud["inputs"]["audio"] = audio_name
    pos = _find_node(workflow, class_type="CLIPTextEncode", title_contains="Positive")
    if pos:
        pos["inputs"]["text"] = prompt
    for node in workflow.values():
        inp = node.get("inputs", {})
        if "width" in inp and "height" in inp:
            inp["width"], inp["height"] = width, height
        for key in ("length", "num_frames", "video_length"):
            if key in inp:
                inp[key] = total_frames
    return workflow


async def ensure_comfy_up() -> None:
    async with aiohttp.ClientSession() as session:
        async with session.post(
            f"{config.COMFY_LAUNCHER_URL}/ensure-up",
            timeout=aiohttp.ClientTimeout(total=config.S2V_MAX_AUDIO_SECONDS + 240),
        ) as resp:
            data = await resp.json()
    if not data.get("ready"):
        raise RuntimeError(data.get("error", "ComfyUI did not become ready"))


async def _upload_asset(session: aiohttp.ClientSession, path: Path) -> str:
    form = aiohttp.FormData()
    form.add_field("image", path.read_bytes(), filename=path.name,
                   content_type="application/octet-stream")
    form.add_field("overwrite", "true")
    async with session.post(f"{config.COMFY_URL}/upload/image", data=form,
                            timeout=aiohttp.ClientTimeout(total=120)) as resp:
        resp.raise_for_status()
        body = await resp.json()
    return body.get("name", path.name)


async def _submit(session: aiohttp.ClientSession, workflow: dict) -> str:
    payload = {"prompt": workflow, "client_id": uuid.uuid4().hex}
    async with session.post(f"{config.COMFY_URL}/prompt", json=payload,
                            timeout=aiohttp.ClientTimeout(total=60)) as resp:
        if resp.status != 200:
            raise RuntimeError(f"ComfyUI /prompt failed ({resp.status}): {await resp.text()}")
        body = await resp.json()
    prompt_id = body.get("prompt_id")
    if not prompt_id:
        raise RuntimeError("ComfyUI response missing prompt_id")
    return prompt_id


async def _poll(session: aiohttp.ClientSession, prompt_id: str) -> dict:
    """Poll /history until an output video appears; return its file descriptor."""
    for _ in range(_POLL_MAX_ATTEMPTS):
        async with session.get(f"{config.COMFY_URL}/history/{prompt_id}",
                               timeout=aiohttp.ClientTimeout(total=30)) as resp:
            history = await resp.json()
        entry = history.get(prompt_id)
        if entry:
            status = entry.get("status", {})
            if status.get("status_str") == "error":
                raise RuntimeError("ComfyUI reported a workflow error")
            for node_out in entry.get("outputs", {}).values():
                files = node_out.get("gifs") or node_out.get("videos") or node_out.get("images")
                if files:
                    return files[0]
        await asyncio.sleep(_POLL_INTERVAL)
    raise RuntimeError("S2V generation timed out")


async def _fetch_output(session: aiohttp.ClientSession, fileinfo: dict) -> bytes:
    params = {"filename": fileinfo["filename"],
              "subfolder": fileinfo.get("subfolder", ""),
              "type": fileinfo.get("type", "output")}
    async with session.get(f"{config.COMFY_URL}/view", params=params,
                           timeout=aiohttp.ClientTimeout(total=300)) as resp:
        resp.raise_for_status()
        return await resp.read()


def _save_video(data: bytes) -> str:
    filename = f"{uuid.uuid4()}.mp4"
    (_chat_uploads_dir() / filename).write_bytes(data)
    api_key = os.getenv("CHATTY_WEB_API_KEY", "changeme")
    return f"/api/chatty/chat-media/{filename}?api_key={api_key}"


async def generate_s2v(image_path: Path, audio_path: Path, *,
                       prompt: str, resolution: str) -> dict:
    try:
        await ensure_comfy_up()

        seconds = audio_seconds(audio_path)
        if seconds > config.S2V_MAX_AUDIO_SECONDS:
            return {"success": False,
                    "error": f"Audio is too long ({seconds:.0f}s > "
                             f"{config.S2V_MAX_AUDIO_SECONDS}s limit)"}
        total_frames = extension_count(seconds) * 77
        width, height = config.S2V_RESOLUTIONS.get(
            resolution, config.S2V_RESOLUTIONS[config.S2V_DEFAULT_RESOLUTION])

        async with aiohttp.ClientSession() as session:
            image_name = await _upload_asset(session, image_path)
            audio_name = await _upload_asset(session, audio_path)
            workflow = patch_workflow(
                _load_workflow(), image_name=image_name, audio_name=audio_name,
                prompt=prompt, width=width, height=height, total_frames=total_frames)
            prompt_id = await _submit(session, workflow)
            fileinfo = await _poll(session, prompt_id)
            video_bytes = await _fetch_output(session, fileinfo)

        url = _save_video(video_bytes)
        return {"success": True, "url": url, "duration_seconds": round(seconds, 1),
                "resolution": resolution}
    except Exception as e:  # noqa: BLE001 - surfaced to the user as job.error
        return {"success": False, "error": str(e)}
