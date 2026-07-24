"""WAN 2.2 S2V ComfyUI client.

Flow: ensure ComfyUI is up (via comfy-launcher) -> upload the reference image
and driving audio -> patch the workflow graph -> submit -> poll history ->
download the produced video -> save it into the chat uploads dir so the web
server serves it at /api/chatty/chat-media/<file> (same path video_api.py uses).
"""
import asyncio
import json
import subprocess
import tempfile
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
                   prompt: str, width: int, height: int) -> dict:
    """Inject job inputs into the WAN 2.2 S2V graph. Nodes are located by
    class_type (and title for the positive prompt) so the code survives
    node-id changes when the template is re-captured.

    Only the reference image, driving audio, positive prompt, and the
    WanSoundImageToVideo frame size are patched. Video length is NOT patched:
    in the shipped template the ``length`` inputs are LINKS to a shared "Chunk
    Length" primitive (77), and the total length is fixed by the number of
    WanSoundImageToVideo(Extend) stages (~231 frames / ~14 s). Overwriting a
    linked input with an int would break the graph. The finished video is
    trimmed to the audio's duration afterwards instead. Only the width/height
    literals on WanSoundImageToVideo carry both keys, so that node alone is
    resized. See deploy/manchubox/README.md 'Workflow node map'.
    """
    img = _find_node(workflow, class_type="LoadImage")
    if img:
        img["inputs"]["image"] = image_name
    aud = _find_node(workflow, class_type="LoadAudio")
    if aud:
        aud["inputs"]["audio"] = audio_name
    # Only override the positive prompt when the user actually supplied one;
    # a blank prompt would otherwise wipe the template's descriptive default
    # motion prompt and degrade the result.
    if prompt:
        pos = _find_node(workflow, class_type="CLIPTextEncode", title_contains="Positive")
        if pos:
            pos["inputs"]["text"] = prompt
    for node in workflow.values():
        inp = node.get("inputs", {})
        # Only resize literal width/height (skip any that are graph links).
        if isinstance(inp.get("width"), int) and isinstance(inp.get("height"), int):
            inp["width"], inp["height"] = width, height
    return workflow


async def ensure_comfy_up() -> None:
    async with aiohttp.ClientSession() as session:
        async with session.post(
            f"{config.COMFY_LAUNCHER_URL}/ensure-up",
            # Must exceed the launcher's own READY_TIMEOUT (300 s) so we don't
            # abort while it is still legitimately booting ComfyUI.
            timeout=aiohttp.ClientTimeout(total=360),
        ) as resp:
            data = await resp.json()
    if not data.get("ready"):
        raise RuntimeError(data.get("error", "ComfyUI did not become ready"))


async def _free_comfy(session: aiohttp.ClientSession) -> None:
    """Ask ComfyUI to release cached VRAM before a job (best-effort).

    The WAN 2.2 S2V 14B model runs right at the A6000's 48 GB ceiling, so VRAM
    fragmentation left by a previous generation can OOM the next one. Freeing
    cached memory (without unloading the models, which would force a slow
    reload) defragments the allocator between jobs. Failures are ignored.
    """
    try:
        async with session.post(
            f"{config.COMFY_URL}/free",
            json={"unload_models": False, "free_memory": True},
            timeout=aiohttp.ClientTimeout(total=30),
        ):
            pass
    except Exception:
        pass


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


def _trim_video_bytes(data: bytes, seconds: float) -> bytes:
    """Trim the rendered video to the audio's duration.

    The template always renders a fixed ~14 s (231 frames); CreateVideo muxes
    the full audio in. Trimming to the audio length gives an output whose
    duration matches the clip. Best-effort: on any ffmpeg failure the untrimmed
    bytes are returned so a job never fails purely on the trim step.
    """
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "in.mp4"
        dst = Path(td) / "out.mp4"
        src.write_bytes(data)
        try:
            subprocess.run(
                ["ffmpeg", "-y", "-i", str(src), "-t", f"{seconds:.3f}",
                 "-c:v", "libx264", "-c:a", "aac", str(dst)],
                check=True, capture_output=True,
            )
            return dst.read_bytes()
        except Exception:
            return data


def _save_video(data: bytes) -> str:
    filename = f"{uuid.uuid4()}.mp4"
    (_chat_uploads_dir() / filename).write_bytes(data)
    return f"/api/chatty/chat-media/{filename}"


async def generate_s2v(image_path: Path, audio_path: Path, *,
                       prompt: str, resolution: str) -> dict:
    try:
        seconds = await asyncio.to_thread(audio_seconds, audio_path)
        if seconds > config.S2V_MAX_AUDIO_SECONDS:
            return {"success": False,
                    "error": f"Audio is too long ({seconds:.0f}s > "
                             f"{config.S2V_MAX_AUDIO_SECONDS}s limit)"}

        await ensure_comfy_up()

        width, height = config.S2V_RESOLUTIONS.get(
            resolution, config.S2V_RESOLUTIONS[config.S2V_DEFAULT_RESOLUTION])

        async with aiohttp.ClientSession() as session:
            await _free_comfy(session)  # defragment VRAM before a tight-fit job
            image_name = await _upload_asset(session, image_path)
            audio_name = await _upload_asset(session, audio_path)
            workflow = patch_workflow(
                _load_workflow(), image_name=image_name, audio_name=audio_name,
                prompt=prompt, width=width, height=height)
            prompt_id = await _submit(session, workflow)
            fileinfo = await _poll(session, prompt_id)
            video_bytes = await _fetch_output(session, fileinfo)

        video_bytes = await asyncio.to_thread(_trim_video_bytes, video_bytes, seconds)
        url = await asyncio.to_thread(_save_video, video_bytes)
        return {"success": True, "url": url, "duration_seconds": round(seconds, 1),
                "resolution": resolution}
    except Exception as e:  # noqa: BLE001 - surfaced to the user as job.error
        return {"success": False, "error": str(e)}
