"""FLUX.2 [klein] ComfyUI client.

Flow: ensure ComfyUI is up (via comfy-launcher, claiming the whole GPU so the
resident llama-server is paused) -> optionally upload a reference image ->
patch the workflow graph -> submit -> poll history -> download the produced
image -> save it into the chat uploads dir so the web server serves it at
/api/chatty/chat-media/<file> (same path s2v_api.py / video_api.py use).

Two workflow templates: a plain text-to-image graph, and an edit graph that
adds LoadImage -> VAEEncode -> ReferenceLatent so a single reference image can
steer the result (character consistency / restyle). The edit graph is used only
when the job supplies a reference; otherwise the LoadImage node would error on a
missing file.
"""
import asyncio
import json
import random
import uuid
from pathlib import Path
from typing import Optional

import aiohttp

from src.core import config as core_config
from src.web import config

_WORKFLOW_T2I = Path(__file__).parent / "workflow_flux2_t2i.json"
_WORKFLOW_EDIT = Path(__file__).parent / "workflow_flux2_edit.json"
_POLL_INTERVAL = 2
_POLL_MAX_ATTEMPTS = 300  # up to 10 minutes


def _load_workflow(edit: bool) -> dict:
    with open(_WORKFLOW_EDIT if edit else _WORKFLOW_T2I) as f:
        return json.load(f)


def _chat_uploads_dir() -> Path:
    d = core_config.MEMORY_DIR / core_config.WEB_USER_ID / "uploads" / "chat"
    d.mkdir(parents=True, exist_ok=True)
    return d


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


def patch_workflow(workflow: dict, *, prompt: str, width: int, height: int,
                   seed: int, image_name: Optional[str] = None) -> dict:
    """Inject job inputs into the FLUX.2 graph. Nodes are located by class_type
    (and title for the positive prompt) so the code survives node-id changes if
    the template is re-captured. See deploy/manchubox/README.md 'FLUX.2 node map'.
    """
    if prompt:
        pos = _find_node(workflow, class_type="CLIPTextEncode", title_contains="Positive")
        pos = pos or _find_node(workflow, class_type="CLIPTextEncode")
        if pos:
            pos["inputs"]["text"] = prompt
    # Both EmptyFlux2LatentImage and Flux2Scheduler carry literal width/height.
    for node in workflow.values():
        inp = node.get("inputs", {})
        if isinstance(inp.get("width"), int) and isinstance(inp.get("height"), int):
            inp["width"], inp["height"] = width, height
    noise = _find_node(workflow, class_type="RandomNoise")
    if noise:
        noise["inputs"]["noise_seed"] = seed
    # KSampler-style fallback (single-node samplers keep the seed under "seed").
    ksampler = _find_node(workflow, class_type="KSampler")
    if ksampler and "seed" in ksampler["inputs"]:
        ksampler["inputs"]["seed"] = seed
    if image_name:
        img = _find_node(workflow, class_type="LoadImage")
        if img:
            img["inputs"]["image"] = image_name
    return workflow


async def ensure_comfy_up(*, exclusive_gpu: bool = False) -> None:
    """Bring ComfyUI up, optionally claiming the whole GPU.

    `exclusive_gpu` stops the resident LLM to free its memory, which is a real
    outage for everything using it — an in-flight coding-agent turn dies, and
    the LLM takes 60-90 s to reload afterwards. It used to be sent
    unconditionally, from a time when the resident model was a llama-server
    sized to fill the card.

    That is no longer true. The LLM is now vLLM pinned at
    gpu-memory-utilization 0.60 *specifically* so image jobs can run beside it,
    and a FLUX.2 job needs about 17.2 GB (klein-9b fp8 8.8 + Qwen3-8B encoder
    8.1 + VAE 0.3) against roughly 19.7 GB free. It fits, with little enough
    spare that the largest renders still ask for the card — see
    `_needs_exclusive_gpu`.
    """
    async with aiohttp.ClientSession() as session:
        async with session.post(
            f"{config.COMFY_LAUNCHER_URL}/ensure-up",
            json={"exclusive_gpu": exclusive_gpu},
            # Must exceed the launcher's READY_TIMEOUT (300 s); stopping llama +
            # loading FLUX.2 can take a while on the first job.
            timeout=aiohttp.ClientTimeout(total=420),
        ) as resp:
            data = await resp.json()
    if not data.get("ready"):
        raise RuntimeError(data.get("error", "ComfyUI did not become ready"))


async def _free_comfy(session: aiohttp.ClientSession) -> None:
    """Best-effort VRAM defragment before a job (mirrors s2v_api)."""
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
    """Poll /history until an output image appears; return its file descriptor."""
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
                files = node_out.get("images")
                if files:
                    return files[0]
        await asyncio.sleep(_POLL_INTERVAL)
    raise RuntimeError("Image generation timed out")


async def _fetch_output(session: aiohttp.ClientSession, fileinfo: dict) -> bytes:
    params = {"filename": fileinfo["filename"],
              "subfolder": fileinfo.get("subfolder", ""),
              "type": fileinfo.get("type", "output")}
    async with session.get(f"{config.COMFY_URL}/view", params=params,
                           timeout=aiohttp.ClientTimeout(total=300)) as resp:
        resp.raise_for_status()
        return await resp.read()


def _save_image(data: bytes) -> str:
    filename = f"{uuid.uuid4()}.png"
    (_chat_uploads_dir() / filename).write_bytes(data)
    return f"/api/chatty/chat-media/{filename}"


# Pixels above which a render asks for the whole GPU — stopping the resident LLM
# and costing every in-flight agent turn.
#
# Measured against a live vLLM, both renders coexisting with it and with a
# coding-agent benchmark running:
#
#     1024x1024 (1.0 MP)   peak 31.7 GB of 49.1   17.4 GB free   56s
#     1536x1024 (1.5 MP)   peak 36.1 GB of 49.1   13.0 GB free   46s
#
# The models dominate; extra pixels cost about 4.4 GB per half-megapixel. Every
# resolution IMAGEGEN_RESOLUTIONS offers tops out at 1.5 MP, and an unrecognised
# one falls back to the default, so in practice nothing configured today needs
# the card to itself.
#
# The threshold is kept rather than deleted, set above every configured size and
# below where the headroom would get thin (~2.5 MP on this extrapolation). It
# costs nothing now and stops a larger resolution added later from silently
# running out of memory mid-render.
EXCLUSIVE_GPU_PIXEL_THRESHOLD = 2 * 1024 * 1024


def _needs_exclusive_gpu(width: int, height: int) -> bool:
    return width * height > EXCLUSIVE_GPU_PIXEL_THRESHOLD


async def generate_image(*, prompt: str, resolution: str,
                         reference_path: Optional[Path] = None,
                         seed: Optional[int] = None) -> dict:
    try:
        if seed is None:
            seed = random.randint(0, 2**32 - 1)
        width, height = config.IMAGEGEN_RESOLUTIONS.get(
            resolution, config.IMAGEGEN_RESOLUTIONS[config.IMAGEGEN_DEFAULT_RESOLUTION])

        await ensure_comfy_up(exclusive_gpu=_needs_exclusive_gpu(width, height))

        async with aiohttp.ClientSession() as session:
            await _free_comfy(session)
            image_name = None
            if reference_path is not None:
                image_name = await _upload_asset(session, reference_path)
            workflow = _load_workflow(edit=image_name is not None)
            workflow = patch_workflow(
                workflow, prompt=prompt, width=width, height=height,
                seed=seed, image_name=image_name)
            prompt_id = await _submit(session, workflow)
            fileinfo = await _poll(session, prompt_id)
            image_bytes = await _fetch_output(session, fileinfo)

        url = await asyncio.to_thread(_save_image, image_bytes)
        return {"success": True, "url": url, "resolution": resolution, "seed": seed}
    except Exception as e:  # noqa: BLE001 - surfaced to the user as job.error
        return {"success": False, "error": str(e)}
