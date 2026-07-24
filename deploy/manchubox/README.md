# manchubox — ComfyUI + WAN 2.2 S2V (on-demand) for Atlas "Talking Video"

This box (`manchubox`, RTX A6000 48 GB) runs WAN 2.2 S2V on ComfyUI, started
**on demand** by a tiny always-on launcher so the GPU's VRAM is free when idle.
Atlas (the web app on the main box) drives it over the LAN.

- ComfyUI: `~/comfy/ComfyUI`, in a **Python 3.12** venv at `~/comfy/venv`
  (the box ships Python 3.14, which has no stable torch/ComfyUI wheels; we use
  [`uv`](https://astral.sh/uv) to provision a standalone 3.12 — no sudo).
- `comfy-launcher`: always-on systemd **user** service on `:8189`.
- ComfyUI itself listens on `:8188`, started/stopped by the launcher.

## 1. Install ComfyUI + models

```bash
# On the box:
bash setup_comfyui.sh          # uv → python3.12 → venv → torch(cu124) → ComfyUI → models (~30 GB)
```

Installs the four WAN 2.2 S2V models into `~/comfy/ComfyUI/models/{diffusion_models,
text_encoders,audio_encoders,vae}` from the Comfy-Org repackaged repo, plus
`fastapi`+`uvicorn` (for the launcher).

## 2. Launcher (on-demand ComfyUI)

```bash
# On the box:
mkdir -p ~/comfy/comfy_launcher ~/.config/systemd/user
cp comfy_launcher/launcher.py ~/comfy/comfy_launcher/
cp comfy-launcher.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now comfy-launcher
sudo loginctl enable-linger foo    # keep the user service alive across logouts
curl -s localhost:8189/status      # {"running": false, ...}
```

HTTP contract Atlas depends on:
- `POST /ensure-up` → `{"ready": true}` once ComfyUI answers on `:8188` (starts
  it if down; refreshes the idle timer).
- `GET /status` → `{running, pid, last_used}`.
- Auto-stops ComfyUI after `S2V_IDLE_TIMEOUT` (default 600 s) idle.

Launcher unit test (run in the venv): `~/comfy/venv/bin/python -m pytest
comfy_launcher/test_launcher.py -v` (subprocess stubbed — never touches the GPU).

## 3. Capture the workflow (API format)

`skills/s2v/workflow_s2v.json` in the Atlas repo is the WAN 2.2 S2V graph in
ComfyUI **API format**. It is produced from ComfyUI's bundled template by
driving the frontend's own `app.graphToPrompt()` via headless Chromium — no
manual "Save (API Format)" click needed:

```bash
# On the box, with ComfyUI up (curl -s localhost:8189/ensure-up) and models present:
~/comfy/venv/bin/python -m playwright install chromium   # once
~/comfy/venv/bin/python capture_workflow.py \
  ~/comfy/venv/lib/python3.12/site-packages/comfyui_workflow_templates_json/templates/video_wan2_2_14B_s2v.json \
  /tmp/workflow_s2v_api.json
```

`capture_workflow.py` prints a `class_type → [node ids]` map; that fills the
table below and drives `skills/s2v/s2v_api.py::patch_workflow` (which locates
nodes by `class_type`/title, so it tolerates id changes).

### Workflow node map (skills/s2v/workflow_s2v.json)
_Captured 2026-07-23 from ComfyUI 0.28.0 / templates 0.11.15. `patch_workflow`
locates nodes by class_type (+ title), so ids are informational._

| Purpose             | class_type              | node id(s)      | input key(s)     |
|---------------------|-------------------------|-----------------|------------------|
| Reference image     | LoadImage               | 52              | image            |
| Driving audio       | LoadAudio               | 58              | audio            |
| Positive prompt     | CLIPTextEncode          | 6               | text             |
| Negative prompt     | CLIPTextEncode          | 7               | text (untouched) |
| Frame size          | WanSoundImageToVideo    | 93              | width / height   |
| Speed LoRA (4-step) | LoraLoaderModelOnly     | 107             | lora_name        |
| Audio→video (S2V)   | WanSoundImageToVideo    | 93              | —                |
| Extend stages       | WanSoundImageToVideoExtend | 79:76, 85:184 | —                |
| Mux audio + frames  | CreateVideo             | 82              | audio (from 58)  |

**Length scales with the audio.** Each chunk is 77 frames (~4.8 s at 16 fps);
`s2v_api.set_chunk_count` rebuilds the chain with `ceil(audio_frames / 77)`
WanSoundImageToVideo(Extend) stages so the video covers the whole clip
(capped by `S2V_MAX_AUDIO_SECONDS`, default 60 → ~13 chunks). The per-stage
`length` inputs stay LINKS to the shared "Chunk Length" primitive (77) — never
patched to an int, which would break the graph. The finished video is trimmed
to the exact audio duration. The launcher's idle reaper skips while ComfyUI is
busy (`/queue`) so a long multi-chunk render isn't killed mid-flight.

**VRAM.** WAN 2.2 S2V's 3D attention over a 77-frame chunk is heavy — the
activation spike at the KSampler OOMs the A6000's 48 GB unless headroom is
reserved. Two mitigations, both required for reliable back-to-back jobs:
- The launcher starts ComfyUI with **`--reserve-vram 12`** (`COMFY_EXTRA_ARGS`
  in `comfy_launcher/launcher.py`), forcing more model-weight offload to the
  box's 60 GB system RAM so the KSampler spike has room.
- Atlas calls ComfyUI **`/free`** (free cached VRAM, keep models loaded) before
  each job to defragment the allocator between generations.

Resolution options are **384 and 448** (square). Even with the reserve, 512+
sits too close to the ceiling to be reliable.

**Extra model beyond the four base files:** the template samples in 4 steps via
`models/loras/wan2.2_t2v_lightx2v_4steps_lora_v1.1_high_noise.safetensors`
(LightX2V) — `setup_comfyui.sh` downloads it; without it `/prompt` fails
validation.

## Config on the Atlas side

`src/web/config.py` / `.env`:
`COMFY_LAUNCHER_URL=http://192.168.18.150:8189`,
`COMFY_URL=http://192.168.18.150:8188`,
`S2V_IDLE_TIMEOUT`, `S2V_MAX_AUDIO_SECONDS`, `S2V_DEFAULT_RESOLUTION`.

---

# Image Generation — FLUX.2 [klein] (same box, same ComfyUI)

The Atlas **Image Generation** page (`skills/imagegen`) reuses this box's
ComfyUI + comfy-launcher. It runs **FLUX.2 [klein] 9B** for text-to-image and
single-reference editing.

## Models (fp8, ~18 GB) — `dl_flux2.sh`

```bash
bash ~/comfy/dl_flux2.sh   # -> models/{diffusion_models,text_encoders,vae}/
```

| File | Folder | Source |
|------|--------|--------|
| `flux-2-klein-9b-fp8.safetensors` | diffusion_models | ungated mirror (BFL repo is gated) |
| `qwen_3_8b_fp8mixed.safetensors`  | text_encoders    | `Comfy-Org/vae-text-encorder-for-flux-klein-9b` |
| `flux2-vae.safetensors`           | vae              | `Comfy-Org/flux2-dev` |

## GPU arbitration — pausing llama-server

FLUX.2 needs the whole 48 GB, but the resident **`llama-server` (Qwen3-27B,
:8080)** holds ~26 GB. It is now a **systemd --user unit**
(`llama-server.service`, replacing the old hand-started process) so the launcher
can free it for a job:

- Image jobs call the launcher's `POST /ensure-up` with `{"exclusive_gpu": true}`
  → the launcher runs `systemctl --user stop llama-server` (a SIGSTOP would keep
  the VRAM; only stopping the process frees it) **before** starting ComfyUI.
- When the idle reaper stops ComfyUI, the launcher runs
  `systemctl --user start llama-server`. Overlapping image jobs pause once and
  resume once; a launcher restart with ComfyUI dead but llama stopped self-heals.
- **S2V jobs omit `exclusive_gpu` and are unchanged** (they still share the GPU
  with llama). `/status` now reports `llama_paused`.
- **Fast release.** While llama is paused, ComfyUI is reaped after a short idle
  (`IMAGEGEN_IDLE_TIMEOUT`, default **15 s**) — not the long S2V idle (600 s) —
  and the reaper ticks every 5 s, so Qwen comes back promptly. Back-to-back
  image jobs within the 15 s window still reuse the warm ComfyUI.

Cost: Qwen chat is down ~25–30 s after the *last* image job — 15 s idle grace
plus the ~12 s the 27B takes to reload. Raise `IMAGEGEN_IDLE_TIMEOUT` to keep
ComfyUI warm longer (at the cost of Qwen staying down); lower it toward 0 to
release even faster.

Install:
```bash
cp comfy_launcher/launcher.py ~/comfy/comfy_launcher/
cp llama-server.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now llama-server   # replaces the manual launch
systemctl --user restart comfy-launcher
```

### FLUX.2 node map (skills/imagegen/workflow_flux2_*.json)
`imagegen_api.patch_workflow` locates nodes by class_type (+ title), so ids are
informational.

| Purpose            | class_type            | input key(s)      |
|--------------------|-----------------------|-------------------|
| Diffusion model    | UNETLoader            | unet_name         |
| Text encoder       | CLIPLoader            | clip_name, type=flux2 |
| VAE                | VAELoader             | vae_name          |
| Positive prompt    | CLIPTextEncode        | text              |
| Size               | EmptyFlux2LatentImage / Flux2Scheduler | width / height |
| Seed               | RandomNoise           | noise_seed        |
| Reference (edit)   | LoadImage → VAEEncode → ReferenceLatent | image |
| Output             | VAEDecode → SaveImage | —                 |

The **edit** graph adds the LoadImage → VAEEncode → ReferenceLatent branch; the
**t2i** graph omits it (a LoadImage with no file errors). `imagegen_api` picks
the graph based on whether the job supplied a reference.

Atlas config (`src/web/config.py`): `IMAGEGEN_RESOLUTIONS`,
`IMAGEGEN_DEFAULT_RESOLUTION` (reuses `COMFY_LAUNCHER_URL` / `COMFY_URL`).
