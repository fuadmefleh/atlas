# S2V (Speech-to-Video / Talking Video) — Design

**Date:** 2026-07-23
**Status:** Approved (design), pending implementation plan
**Author:** Atlas

## Summary

Add a new **"Talking Video (S2V)"** dashboard page to Atlas. A user uploads a
**reference image** (or picks a previously saved subject) plus an **audio clip**,
optionally adds a **motion/scene text prompt**, and submits a job. Atlas drives
**WAN 2.2 S2V** running on **ComfyUI** on the GPU box `manchubox`
(RTX A6000, 48 GB VRAM) and returns a video of that subject performing the audio.

WAN 2.2 S2V animates a still image driven by an audio track (talking-head /
performance). This is a distinct modality from the existing text-to-video
`video_production` feature (external OpenMontage SaaS), so it is built as a
**separate skill** rather than folded into `video_production`, but it deliberately
mirrors that feature's conventions (skill + manager + router + page).

## Decisions (from brainstorming)

- **UX:** dedicated dashboard page (not in-chat, not folded into `video_production`).
- **Audio input:** user uploads an audio file (no TTS-from-text in v1).
- **Image input:** upload a photo **or** pick from **saved subjects** (a small
  reusable gallery of reference images).
- **ComfyUI runtime:** **on-demand** start/stop (to free VRAM for other work on
  the box when idle), **not** always-on.
- **Orchestration:** a **tiny always-on launcher daemon** on the box owns
  ComfyUI's lifecycle behind a clean HTTP API (chosen over SSH-from-Atlas or
  always-on ComfyUI).

## WAN 2.2 S2V requirements (from ComfyUI docs)

- **ComfyUI nightly**, native support — **no custom nodes**.
- Model files (from `huggingface.co/Comfy-Org/Wan_2.2_ComfyUI_Repackaged`), ~30 GB:
  - `models/diffusion_models/wan2.2_s2v_14B_fp8_scaled.safetensors` (fp8 fits 48 GB comfortably)
  - `models/text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors`
  - `models/audio_encoders/wav2vec2_large_english_fp16.safetensors`
  - `models/vae/wan_2.1_vae.safetensors`
- **Inputs:** static image, audio file, optional text prompt (actions/environment).
- **Output length:** driven by audio duration — **77 frames ≈ 4.8 s per
  "extension" at 16 fps**; number of extensions = `ceil(audio_frames / 77)`.
- **Resolution:** configurable via Size Settings (v1 offers a small preset list,
  e.g. 480p / 720p).
- **Submission:** standard ComfyUI HTTP API — `/upload/image` for assets,
  `/prompt` to submit a workflow graph, `/history/{prompt_id}` to poll,
  `/view` to fetch the output.

## Architecture

Two sides: one-time setup on `manchubox`, and the Atlas integration in this repo.

### Side 1 — `manchubox` (GPU box), set up once

- **ComfyUI (nightly)** in a dedicated **python3.12 venv** under `~/comfy/`
  (the box ships Python 3.14, which lacks stable PyTorch/ComfyUI wheels; a 3.12
  venv sidesteps this). Installed but **not** run as an always-on service.
- **WAN 2.2 S2V models** downloaded into the four `models/` subfolders above.
- **`comfy-launcher`** — a small always-on FastAPI service (systemd user service,
  port `:8189`, negligible RAM, **zero VRAM when ComfyUI is stopped**):
  - `POST /ensure-up` → if ComfyUI is down, start it as a subprocess; wait until
    `:8188` responds (readiness poll with timeout); refresh a `last_used`
    timestamp; return `{ "ready": true }` (or an error payload).
  - `GET /status` → `{ running, pid, vram_used, last_used }`.
  - Background loop stops the ComfyUI subprocess after `IDLE_TIMEOUT`
    (default 10 min) with no `/ensure-up` activity.
  - The launcher **owns ComfyUI's lifecycle**; ComfyUI is never exposed as an
    always-on service.
- Setup is captured as an idempotent script + README under `deploy/manchubox/`
  (or `skills/s2v/box/`), so it can be re-run/documented. The launcher's own
  small test (subprocess stubbed) lives alongside it.

### Side 2 — Atlas integration (this repo), mirrors `video_production`

- **`skills/s2v/`**
  - `s2v_manager.py` — persistent JSON stores, same shape/idioms as
    `skills/video_production/video_manager.py` (uses `src.core.file_lock.locked`):
    - **Jobs** in `data/s2v_jobs/jobs.json` — `create_job / list_jobs / get_job /
      update_job / delete_job`.
    - **Subjects** in `data/s2v_subjects/` — reference image files plus a
      `subjects.json` index (`id`, `name`, `image_filename`, `created_at`);
      `create_subject / list_subjects / get_subject / delete_subject`.
  - `s2v_api.py` — the ComfyUI client. Async flow mirroring `video_api.py`:
    1. `POST {COMFY_LAUNCHER_URL}/ensure-up` and wait for `ready`.
    2. Upload the reference image and audio to ComfyUI via `/upload/image`.
    3. Load `workflow_s2v.json`, inject inputs (image name, audio name, prompt,
       width/height, extension count derived from audio duration).
    4. `POST {COMFY_URL}/prompt`; poll `GET {COMFY_URL}/history/{id}` until the
       output node reports a file (or error).
    5. Fetch the result via `/view`, save the `.mp4` into the chat uploads dir,
       and return a `/api/chatty/chat-media/{filename}?api_key=...` URL — the
       exact serving pattern `video_api.py` already uses.
    - Audio duration measured with `ffprobe` (fallback: a small pure-python
      probe); capped at `S2V_MAX_AUDIO_SECONDS`.
  - `workflow_s2v.json` — the WAN 2.2 S2V graph template with placeholder nodes
    for image / audio / prompt / size / extension count.
  - `s2v.md` — skill doc.
- **`src/web/routers/s2v.py`** (registered in `src/web/app.py`, guarded by
  `require_api_key` like the other routers):
  - `GET  /api/chatty/s2v-jobs` — list jobs.
  - `POST /api/chatty/s2v-jobs` — accept image (uploaded file **or** `subject_id`)
    + audio file + optional prompt + resolution; validate; create the job;
    kick off generation in a `BackgroundTasks` runner (same structure as
    `video_production.py`); return the job record.
  - `GET  /api/chatty/s2v-jobs/{id}` — one job (for polling).
  - `DELETE /api/chatty/s2v-jobs/{id}` — delete a job.
  - `GET/POST/DELETE /api/chatty/s2v-subjects` — manage saved subjects.
- **Config** (`src/web/config.py` + `.env.example`):
  - `COMFY_LAUNCHER_URL` (e.g. `http://192.168.18.150:8189`)
  - `COMFY_URL` (e.g. `http://192.168.18.150:8188`)
  - `S2V_IDLE_TIMEOUT` (default 600 s — used by the box launcher; documented here)
  - `S2V_MAX_AUDIO_SECONDS` (default 60)
  - `S2V_DEFAULT_RESOLUTION` (default `480p`) and the model filenames.

### Side 3 — Frontend (`order_explorer_site/frontend/`)

- `pages/S2V.tsx` — modeled on `pages/VideoProduction.tsx`: reference image
  (upload **or** pick a saved subject), audio upload, optional prompt textarea,
  resolution select, submit button; a job list showing status and an inline
  `<video>` player for completed jobs; a subject-gallery manager
  (add / name / delete).
- Route registered in `App.tsx`; nav entry **"Talking Video"** under **Assistant**
  in `components/layout/nav-config.tsx`; API helpers added to `chattyApi.ts`.
- **Rebuild + restart is mandatory** after frontend changes
  (`npm run build` then `pm2 restart order-explorer-frontend`), verifying the new
  bundle shipped — per `CLAUDE.md`.

## Job lifecycle

Persisted status transitions (page polls `GET /s2v-jobs/{id}`):

```
queued → starting_comfy → uploading → generating → downloading → completed | failed
```

- `starting_comfy` — waiting on launcher `/ensure-up`.
- `generating` — ComfyUI running the graph (dominant time).
- Each terminal `failed` carries a human-readable `error`.

## Error handling

Any of these mark the job `failed` with a readable message surfaced on the page:
launcher unreachable; ComfyUI failed to become ready within timeout; asset upload
error; `/prompt` submission error; a ComfyUI node error reported in `/history`;
generation timeout; audio longer than `S2V_MAX_AUDIO_SECONDS`. Idle-stop failures
on the box are logged by the launcher but never fail a user's job.

## Testing

- `tests/test_s2v_manager.py` — job + subject CRUD against a tmp data dir
  (mirrors existing manager tests).
- `tests/test_s2v_api.py` — launcher + ComfyUI HTTP stubbed; asserts the
  ensure-up → upload → submit → poll → save happy path and each failure branch
  (launcher down, not-ready, node error, timeout, audio-too-long).
- Router test covering upload-vs-subject_id validation and the background-run
  wiring (generation function stubbed).
- Box-side: a small launcher test (start/idle logic with the ComfyUI subprocess
  stubbed).

All model/LLM/GPU work is stubbed in the repo's test suite; no test hits the
real box.

## Out of scope (YAGNI for v1)

TTS-from-text; generating subject images from a prompt; in-chat invocation;
lip-sync quality scoring; multi-GPU / queueing across boxes. Each can layer on
later without reworking this design.

## References

- ComfyUI WAN 2.2 S2V tutorial: https://docs.comfy.org/tutorials/video/wan/wan2-2-s2v
- Models: https://huggingface.co/Comfy-Org/Wan_2.2_ComfyUI_Repackaged
- Existing pattern to mirror: `skills/video_production/`,
  `src/web/routers/video_production.py`, `pages/VideoProduction.tsx`.
