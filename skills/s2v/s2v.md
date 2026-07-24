# Talking Video (S2V)

## Description
Generates a talking / performance video from a reference image + an audio clip
using WAN 2.2 S2V on ComfyUI (running on-demand on the GPU box `manchubox`).
Use when the user wants to make a person/photo speak or move to an audio track.
Distinct from `video_production` (text-to-video via OpenMontage).

## How it works
- `comfy-launcher` (`:8189` on manchubox) starts ComfyUI on demand and stops it
  when idle, so the RTX A6000's VRAM is free when nothing needs it. Atlas calls
  `/ensure-up`, uploads the reference image + audio, submits the WAN 2.2 S2V
  workflow, polls `/history`, then saves the result as chat media.
- Dashboard page: `/s2v` ("Talking Video" under Media). Upload a reference image
  (or reuse a saved subject) + an audio clip, optionally a motion/scene prompt,
  pick a resolution, and submit. Jobs poll to completion and play inline.
- Output length scales with the audio: `s2v_api.set_chunk_count` adds one
  77-frame WanSoundImageToVideo(Extend) stage (~4.8 s at 16 fps) per chunk, so
  the video covers the whole clip, capped at `S2V_MAX_AUDIO_SECONDS` (default
  60). The result is trimmed to the exact audio duration.

## Code
- `skills/s2v/s2v_manager.py` — job store (`data/s2v_jobs/`) + subject store
  (`data/s2v_subjects/`).
- `skills/s2v/s2v_api.py` — ComfyUI client (ensure-up → upload → submit → poll → save).
- `skills/s2v/workflow_s2v.json` — captured WAN 2.2 S2V API-format graph.
- `src/web/routers/s2v.py` — `/api/chatty/s2v-jobs` + `/api/chatty/s2v-subjects`.
- Frontend: `pages/S2V.tsx`, helpers in `chattyApi.ts`.

## Setup
Box provisioning (ComfyUI install, model downloads, the launcher + systemd
service, and the workflow node map) is documented in
`deploy/manchubox/README.md`. Config/env vars live in `src/web/config.py`
(`COMFY_LAUNCHER_URL`, `COMFY_URL`, `S2V_*`) and `.env.example`.
