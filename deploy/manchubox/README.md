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
_Filled from the capture run. The S2V node is `WanSoundImageToVideo`._

| Purpose             | class_type            | node id(s) | input key(s)     |
|---------------------|-----------------------|------------|------------------|
| Reference image     | LoadImage             | _TBD_      | image            |
| Driving audio       | LoadAudio             | _TBD_      | audio            |
| Positive prompt     | CLIPTextEncode        | _TBD_      | text             |
| S2V frame size      | WanSoundImageToVideo  | _TBD_      | width / height   |
| S2V length          | WanSoundImageToVideo  | _TBD_      | length           |

## Config on the Atlas side

`src/web/config.py` / `.env`:
`COMFY_LAUNCHER_URL=http://192.168.18.150:8189`,
`COMFY_URL=http://192.168.18.150:8188`,
`S2V_IDLE_TIMEOUT`, `S2V_MAX_AUDIO_SECONDS`, `S2V_DEFAULT_RESOLUTION`.
