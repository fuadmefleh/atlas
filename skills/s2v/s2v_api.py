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
_POLL_MAX_ATTEMPTS = 800  # up to 40 minutes (long audio => many chunks)

# WAN 2.2 S2V generates video in fixed 77-frame chunks at 16 fps (~4.8 s each);
# longer audio needs proportionally more WanSoundImageToVideoExtend stages.
_FRAMES_PER_CHUNK = 77
_FPS = 16


def chunk_count(seconds: float) -> int:
    """Number of 77-frame chunks needed to cover *seconds* of audio."""
    import math
    return max(1, math.ceil(seconds * _FPS / _FRAMES_PER_CHUNK))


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


def use_tiled_vae_decode(workflow: dict) -> dict:
    """Convert the final VAEDecode into a VAEDecodeTiled.

    A plain VAEDecode of a long clip (hundreds of frames) allocates the whole
    decode at once and OOMs — especially since manchubox shares its 48 GB GPU
    with a resident ~26 GB llama-server, leaving ComfyUI only ~20 GB. Tiled
    decode processes a bounded window of frames at a time (``temporal_size``),
    so decode memory stays flat regardless of total video length.
    """
    for node in workflow.values():
        if node.get("class_type") == "VAEDecode":
            node["class_type"] = "VAEDecodeTiled"
            node["inputs"].update({
                "tile_size": 256, "overlap": 64,
                "temporal_size": 32, "temporal_overlap": 8,
            })
    return workflow


def set_chunk_count(workflow: dict, n_chunks: int) -> dict:
    """Rebuild the chunk chain so the video spans *n_chunks* 77-frame chunks.

    The shipped template hardcodes 3 chunks (1 WanSoundImageToVideo + 2
    WanSoundImageToVideoExtend stages), capping length at ~14 s. Each chunk is
    one linear unit: an Extend node consumes the running concatenated latent, a
    KSampler denoises it, and a LatentConcat appends it. This drops the
    template's extend units and regenerates ``n_chunks - 1`` of them so the
    audio-driven video can be arbitrarily long. The final assembly (LatentCut
    94 / LatentConcat 95 -> VAEDecode) is repointed at the last running concat.
    """
    # Drop the template's two extend units (subgraph-expanded ids like "79:76").
    for nid in [k for k in workflow if ":" in k]:
        del workflow[nid]

    # Shared inputs every Extend/KSampler reuses (links into the base graph).
    ext_shared = {
        "length": ["104", 0], "positive": ["6", 0], "negative": ["7", 0],
        "vae": ["39", 0], "audio_encoder_output": ["56", 0], "ref_image": ["52", 0],
    }
    running = ["3", 0]  # chunk-0 sampled latent (node 3 = the main KSampler)
    nid = 1000
    for i in range(1, n_chunks):
        ext_id, ks_id, cat_id = str(nid), str(nid + 1), str(nid + 2)
        nid += 3
        workflow[ext_id] = {
            "class_type": "WanSoundImageToVideoExtend",
            "inputs": {**ext_shared, "video_latent": list(running)},
        }
        workflow[ks_id] = {
            "class_type": "KSampler",
            "inputs": {
                "seed": 20 + i * 111, "steps": ["103", 0], "cfg": ["105", 0],
                "sampler_name": "uni_pc", "scheduler": "simple", "denoise": 1,
                "model": ["54", 0], "positive": [ext_id, 0],
                "negative": [ext_id, 1], "latent_image": [ext_id, 2],
            },
        }
        workflow[cat_id] = {
            "class_type": "LatentConcat",
            "inputs": {"dim": "t", "samples1": list(running), "samples2": [ks_id, 0]},
        }
        running = [cat_id, 0]

    # Repoint the final assembly (was <85:182:0>) at the last running concat.
    workflow["94"]["inputs"]["samples"] = list(running)
    workflow["95"]["inputs"]["samples2"] = list(running)
    return workflow


async def ensure_comfy_up() -> None:
    async with aiohttp.ClientSession() as session:
        async with session.post(
            f"{config.COMFY_LAUNCHER_URL}/ensure-up",
            # Claim the whole GPU (pauses the ~26 GB llama-server). The WAN 2.2
            # S2V 14B model + audio encoder + VAE do not fit in the ~10 GB left
            # when llama is resident and ComfyUI reserves 12 GB — ComfyUI then
            # offloads the audio encoder to CPU, which crashes AudioEncoderEncode
            # with a cuda-input/cpu-weight device mismatch.
            json={"exclusive_gpu": True},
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


def _workflow_error_detail(status: dict) -> str:
    """Pull ComfyUI's real node-level error out of a history status entry.

    ComfyUI records the failure in status["messages"] as ("execution_error",
    {...}) tuples. Surfacing the node type + exception (rather than a generic
    "workflow error") is what turns an opaque failure into a diagnosable one.
    """
    for kind, data in status.get("messages", []):
        if kind == "execution_error" and isinstance(data, dict):
            node = data.get("node_type", "?")
            exc = (data.get("exception_message") or "").strip()
            return f"ComfyUI workflow error in {node}: {exc}"
    return "ComfyUI reported a workflow error"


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
                raise RuntimeError(_workflow_error_detail(status))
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

        n_chunks = chunk_count(seconds)
        async with aiohttp.ClientSession() as session:
            await _free_comfy(session)  # defragment VRAM before a tight-fit job
            image_name = await _upload_asset(session, image_path)
            audio_name = await _upload_asset(session, audio_path)
            workflow = set_chunk_count(_load_workflow(), n_chunks)
            workflow = use_tiled_vae_decode(workflow)
            workflow = patch_workflow(
                workflow, image_name=image_name, audio_name=audio_name,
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
