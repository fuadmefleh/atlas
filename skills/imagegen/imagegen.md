# Image Generation (FLUX.2 [klein])

Text-to-image (and single-reference image editing) on the manchubox GPU, via
on-demand ComfyUI. Sibling of `skills/s2v` (Talking Video) — same ComfyUI +
comfy-launcher plumbing, different model.

## What it does

Dashboard page **Image Generation** (`/imagegen`, under Media). A user enters a
prompt, optionally attaches **one** reference image (upload or a saved subject)
to edit / restyle / keep a character consistent, picks a resolution and an
optional seed, and gets back **one** image. Generation runs in the background.

## Pieces

- `imagegen_manager.py` — JSON-backed job + reference-subject stores
  (`data/imagegen_jobs/`, `data/imagegen_subjects/`).
- `imagegen_api.py` — ComfyUI client: ensure-up (exclusive GPU) → optional
  reference upload → patch workflow → submit → poll → download PNG → save into
  the chat uploads dir (served at `/api/chatty/chat-media/<file>`).
- `src/web/routers/imagegen.py` — REST (`/api/chatty/imagegen-jobs`,
  `/api/chatty/imagegen-subjects`), background generation.
- `workflow_flux2_t2i.json` / `workflow_flux2_edit.json` — FLUX.2 graphs in
  ComfyUI **API format**. The edit graph adds LoadImage → VAEEncode →
  ReferenceLatent so a reference image steers the output; the t2i graph omits it
  (a LoadImage with no file would error).

## Model (on manchubox, fp8)

- `models/diffusion_models/flux-2-klein-9b-fp8.safetensors` (klein-9b distilled)
- `models/text_encoders/qwen_3_8b_fp8mixed.safetensors` (Qwen3-8B text encoder)
- `models/vae/flux2-vae.safetensors`

Download: `deploy/manchubox/dl_flux2.sh`. Node map + graph: `deploy/manchubox/README.md`.

## GPU arbitration (the important bit)

FLUX.2 needs the whole 48 GB A6000, but a resident `llama-server` (Qwen3-27B)
permanently holds ~26 GB. So `imagegen_api.ensure_comfy_up()` calls the launcher
with `{"exclusive_gpu": true}`, which **stops the `llama-server` systemd --user
unit** to free the VRAM before starting ComfyUI, and **restarts it** when the
idle reaper stops ComfyUI. To get Qwen back ASAP, paused sessions use a short
idle (`IMAGEGEN_IDLE_TIMEOUT`, default 15 s, reaper ticks every 5 s) instead of
S2V's 600 s — Qwen returns ~25–30 s after the last image job (15 s grace + ~12 s
27B reload). S2V does NOT send `exclusive_gpu` and is unchanged. See
[[s2v-talking-video]] and `deploy/manchubox/`.

## Constraints / gotchas

- Resolutions are ~1 MP (`1024x1024`, `1024x1536`, `1536x1024`); with llama
  paused there's ample VRAM, so no S2V-style tight-fit tuning.
- Blank prompt is rejected by the router (FLUX.2 needs a prompt).
- The `seed` is echoed back on the completed job so a result can be reproduced.
