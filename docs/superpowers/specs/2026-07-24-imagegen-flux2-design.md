# Image Generation (FLUX.2 [klein]) — Design

**Date:** 2026-07-24
**Status:** Approved (design)
**Author:** Atlas

## Summary

Add a new **"Image Generation"** dashboard page to Atlas. A user enters a **text
prompt**, optionally attaches **one reference image** (or picks a saved subject)
for editing/restyling/character-consistency, picks a resolution, and submits a
job. Atlas drives **FLUX.2 [klein] 9B** running on **ComfyUI** on the GPU box
`manchubox` (RTX A6000, 48 GB VRAM) and returns **one generated image**.

This mirrors the existing **S2V (Talking Video)** feature 1:1 — a separate
`skills/imagegen/` skill (manager + api + workflow JSON) driven by a
`src/web/routers/imagegen.py` router, against the same on-demand ComfyUI behind
`comfy-launcher`. The genuinely new piece is **GPU arbitration**: FLUX.2 does not
fit in the ~20 GB left over while `llama-server` is resident, so image jobs
**auto-pause `llama-server`** to reclaim the full ~48 GB and restore it afterward.

## Decisions (from brainstorming)

- **Scope:** text-to-image **plus** single-reference-image editing/consistency.
- **Output:** **one** image per job (like S2V's one-output model).
- **Reference input:** **one** image — upload **or** pick a saved subject.
- **VRAM strategy:** **auto-pause `llama-server`** during a job (accepted trade-off:
  ~10–30 s of Qwen chat downtime per image session while the 27B reloads), rather
  than fragile quantized-to-fit-in-20 GB offload. Frees ~26 GB → full 48 GB.
- **ComfyUI runtime:** reuse the existing **on-demand** `comfy-launcher`.

## FLUX.2 [klein] requirements

- **ComfyUI** native FLUX.2 support (box is on a recent build; verify/update the
  FLUX.2 nodes during provisioning — no custom nodes expected).
- Model files (fp8 scaled — with llama paused the full 48 GB is available, so no
  GGUF/offload gymnastics). Exact filenames pinned during `dl_flux2.sh` setup:
  - `models/diffusion_models/` — FLUX.2 [klein] transformer (fp8 scaled)
  - `models/text_encoders/` — FLUX.2 Mistral-based text/vision encoder (fp8)
  - `models/vae/` — FLUX.2 VAE
- ~35–45 GB download; 132 GB free on the box — fine.

## Architecture

### 1. Box provisioning (`deploy/manchubox/`)

- **`dl_flux2.sh`** — downloads the FLUX.2 [klein] model set into ComfyUI.
- **Workflow capture** — reuse `capture_workflow.py` to grab the API-format graph
  → `skills/imagegen/workflow_flux2.json`. A single workflow with an **optional
  reference-image branch** (LoadImage → reference conditioning) wired only when a
  reference is supplied; text-to-image path when it is not.

### 2. GPU arbitration (the new part)

- **`llama-server` becomes a managed `systemd --user` service**
  (`deploy/manchubox/llama-server.service`) running its exact captured argv
  (Qwen3-27B, port 8080, ctx 262144, …). Required because `SIGSTOP` would **not**
  free VRAM — a suspended process keeps its GPU allocation — so "pause" must mean
  **kill + relaunch**, which a service makes robust and reboot-safe. Replaces the
  current hand-started terminal process.
- **comfy-launcher extension** (`comfy_launcher/launcher.py`):
  - `POST /ensure-up` accepts `{"exclusive_gpu": true}`. When set, the launcher
    **stops the llama unit** (`systemctl --user stop llama-server`) and records
    `STATE.llama_paused = True` **before** starting ComfyUI.
  - S2V continues to send the default (no `exclusive_gpu`) — **S2V behavior is
    unchanged**.
  - The **idle-reaper**, when it actually stops ComfyUI (respecting the existing
    "skip while `/queue` busy" guard), checks `llama_paused`; if set it
    **restarts** the llama unit and clears the flag.
  - This ref-counts correctly across overlapping jobs: llama stays down for the
    whole ComfyUI session and comes back exactly once, when ComfyUI is reaped.
  - `/status` reports `llama_paused` for observability.

### 3. Atlas backend (mirrors S2V)

- **`skills/imagegen/imagegen_manager.py`** — JSON-backed job store + saved
  single-reference "subjects" (structural copy of `s2v_manager.py`).
  Job fields: `id, prompt, resolution, subject_id, seed, status, url, error,
  created_at, updated_at`.
- **`skills/imagegen/imagegen_api.py`** — ComfyUI client:
  `ensure_up(exclusive_gpu=True)` → upload reference image (if any) → `patch_workflow`
  (positive prompt, width/height, seed, optional reference image node) → submit
  `/prompt` → poll `/history` → download the output PNG → save under the job dir.
- **`src/web/routers/imagegen.py`** — REST, `prefix="/api/chatty"`, api-key auth:
  - `GET/POST/GET{id}/DELETE{id} /imagegen-jobs` (+ background generation task)
  - `GET/POST/DELETE /imagegen-subjects` (+ subject image serving)
  - Registered in `src/web/app.py`.
- **`src/web/config.py`** — new section reusing `COMFY_LAUNCHER_URL`/`COMFY_URL`:
  - `IMAGEGEN_RESOLUTIONS = {"1024x1024": (1024,1024), "1024x1536": (1024,1536), "1536x1024": (1536,1024)}`
  - `IMAGEGEN_DEFAULT_RESOLUTION = "1024x1024"`
  - `IMAGEGEN_JOBS_DIR = data/imagegen_jobs`, `IMAGEGEN_SUBJECTS_DIR = data/imagegen_subjects`
- **Job states:** `queued → starting_comfy → uploading → generating → downloading → completed/failed`.

### 4. Frontend (`order_explorer_site/frontend/`)

- New page **`pages/ImageGen.tsx`** ("Image Generation", under **Media** nav),
  mirroring `S2V.tsx`: prompt textarea, resolution picker, optional reference
  upload / saved-subject picker, seed (optional), **Generate**, and a history
  gallery showing the result image with download.
- API helpers in `chattyApi.ts`; route in `App.tsx`; nav entry.
- Rebuild `dist/` + `pm2 restart order-explorer-frontend` per CLAUDE.md.

### 5. Docs / memory

- `skills/imagegen/imagegen.md` skill doc.
- Update `deploy/manchubox/README.md` (FLUX.2 model map, llama-service, GPU
  arbitration).
- Add an `imagegen` project memory; cross-link `[[s2v-talking-video]]`.

## Error handling

- Reference-image validation mirrors S2V (allowed image content-types → ext).
- If ComfyUI never becomes ready, or `/prompt` validation fails, or no output
  image appears → job `failed` with the error string; uploads cleaned up on
  delete (mirror S2V's `_remove_job_uploads`).
- **llama restore is best-effort but guaranteed by the reaper**: even if an image
  job crashes mid-flight, the reaper restores llama once ComfyUI goes idle/stops.
  Launcher start-up also restores llama if it finds `llama_paused` with ComfyUI
  dead (self-heal).

## Testing

- Launcher unit tests (extend `comfy_launcher/test_launcher.py`): `exclusive_gpu`
  pauses llama; reaper restores it; overlapping jobs restore exactly once.
- Backend: manager CRUD round-trip; router job lifecycle with a mocked
  `imagegen_api`.
- End-to-end on manchubox: t2i job and a reference-edit job, verifying llama is
  down during generation and back up after, peak VRAM, and a saved PNG.

## Non-goals (YAGNI)

- Multi-image batches, multiple reference images (>1), inpainting/masking,
  upscaling, per-job "keep llama up" toggle. Kept out of v1.
