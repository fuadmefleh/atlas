# Atlas-side camera monitoring (reduce missed detections)

**Date:** 2026-12-15
**Status:** awaiting approval

## Intent / why

The eufy onboard PIR motion detection misses too much. The user wants Atlas
to do the detection instead. This is only physically possible where a camera
is always powered: battery/solar cams sleep, and the only way Atlas sees a
frame is by waking them (draining battery), so Atlas cannot replace onboard
detection on them without flattening them.

Decision from brainstorming:

- **Front Doorbell (T8200, wired, `battery == null`):** Atlas watches it
  continuously and does its own detection. This is the camera where "misses
  too much" actually gets solved, and it is free because the doorbell is mains
  powered.
- **Backyard / Side / Side Doorbell (battery/solar):** no wake-polling (user's
  explicit choice — not worth the battery). Keep eufy's PIR as the wake
  trigger, but make the resulting alerts smarter so they stop being noisy.
- **Alert on:** Person, Vehicle, Package. (Doorbell *ring* also alerts — an
  explicit human action, not a detection class; my call.)

Added in a second round (grew the scope from a backend tweak to a project):

- **Cut false positives harder:** a detection must confirm across two checks
  (a second frame / a real face/vehicle present), not one lucky frame, before
  it alerts.
- **Facial recognition:** on every person detection, identify *who* it is
  against a gallery of enrolled people. Known → name them in the alert;
  unknown → flag as a stranger. Both still alert (user's choice).
- **Enrollment via the Cameras page** (user's choice): a UI to add a person
  with photos and remove them — not just a drop folder.
- **Scene analysis in the alert:** the caption is a sentence describing what is
  happening, from the local vision model, not just the class name.

## Goals

- The wired Doorbell catches people/vehicles/packages that onboard PIR misses,
  via Atlas's own continuous analysis.
- Battery-cam alerts only fire for person/vehicle/package, killing the
  "a branch moved" / "sound" noise, at zero extra battery cost.
- Reuse the existing `eufy.py` capture + Telegram + events pipeline; no new
  service, no new container.
- A person detection says *who* it is when the face is enrolled, and flags a
  stranger when it is not, with recognition running entirely on this box.
- Alerts carry a one-line description of what is actually happening.
- Enrolling / removing people is done from the Cameras page.

## Non-goals / anti-goals

- No continuous watching or wake-polling of battery cams (would drain them).
- Not a recording/NVR system — still snapshot + short clip per event.
- Don't hammer the shared local vision model (Qwen at 192.168.18.150, also
  serving chat): a pixel-diff gate + a global min-interval protect it.
- No per-camera UI tuning in this pass (env-configurable constants are enough).
- **Faces never leave this machine.** Face images and embeddings are biometric
  data; recognition runs locally (no cloud face API, ever). Scene-description
  frames go only to the on-LAN local vision model, nowhere external.
- Not suppressing alerts for known people — they still alert, just named.
- Not building face *tracking* / re-ID across time; just per-frame match.

## Constraints

- Battery cams (`battery` numeric) sleep; wired cams report `battery == null`.
- Vision model is shared; it must not be called on every frame.
- The ws connection drops/reconnects (`run()` clears `self._sinks` on
  reconnect), so any persistent stream must be torn down and rebuilt with the
  connection lifecycle.
- H.264 over the P2P stream needs SPS/PPS + a keyframe before a frame decodes;
  `start_livestream` provides them.

## Approaches considered (for the wired Doorbell)

1. **Persistent decode + pixel-diff gate + vision-on-change (chosen).**
   Keep the doorbell's P2P stream always open; a long-running ffmpeg decodes
   it to ~2 fps low-res JPEGs; Python does a cheap grayscale pixel-diff; when a
   frame changed enough (and a global min-interval has elapsed) Atlas runs the
   vision model once to classify person/vehicle/package; alert with per-class
   cooldown. Trade-off: one persistent ffmpeg + stream to babysit (stall
   watchdog restarts it), modest constant CPU. Best coverage for the money.
2. **Fixed-cadence vision** — grab a frame every N s and ask the model, no gate.
   Rejected: at every-5s that's ~720 vision calls/hour against the shared
   model, and it still misses things between frames.
3. **eufy events + vision filter only (no continuous watch)** — treat the
   doorbell like the battery cams. Rejected: that *is* the onboard-PIR approach
   the user says misses too much.

Battery cams have one sensible approach given the user's "smarter alerts only"
choice: filter the existing event-driven captures through classification.

### Approaches considered (face recognition)

1. **Reuse the repo's `face_recognition` (dlib) library (chosen).** It is
   **already installed in the project venv** (dlib compiled) and already used by
   `skills/facial_recognition/`. 128-d encodings, `compare_faces` /
   `face_distance` for matching. Runs on CPU locally, nothing leaves the box, no
   new dependency, no model download. Trade-off: dlib detection is a touch
   slower/less robust on hard angles than ArcFace — fine for our occasional
   confirmed-person frames.
2. **InsightFace (ArcFace) via onnxruntime.** Rejected: more accurate, but adds
   a new dependency + a ~300 MB first-run download and a *second* face stack
   alongside the one the repo already ships.
3. **Ask the vision LLM "is this the same person as <reference>?"** Rejected:
   multimodal LLMs are unreliable at identity matching and would burn the shared
   GPU per face.
4. **Cloud face API (AWS Rekognition / Azure Face).** Rejected outright:
   biometric data must not leave the machine.

## How it works

### Wired-camera continuous watch (new)
- **Target selection:** cameras with `battery is None`; env `EUFY_WATCH_SERIALS`
  (comma-separated) overrides. Today this is just `T8200N002118059E` (Doorbell).
- **Lifecycle:** after `start_listening` + `_build_registry` succeed in
  `run()`, spawn a `_watch_loop(sn)` task per target alongside `reader`/
  `watchdog`; cancel them on disconnect (same `finally`) so reconnect rebuilds.
- **Pipeline (`_watch_loop`):**
  - Register a sink queue for `sn` (reuse `self._sinks`); `start_livestream`.
  - Run `ffmpeg -f h264 -i pipe:0 -vf fps=WATCH_FPS,scale=320:-1 -f image2pipe
    -vcodec mjpeg pipe:1` as an async subprocess. One task pumps queue → stdin;
    the loop reads whole JPEGs (SOI…EOI) from stdout.
  - For each frame: downscale→grayscale→mean-abs-diff vs previous (Pillow). If
    diff ≥ `WATCH_DIFF_THRESHOLD` and `now - last_vision ≥ WATCH_VISION_MIN_INTERVAL`,
    call `classify()`.
  - If class ∈ alert set and `now - last_alert[class] ≥ WATCH_ALERT_COOLDOWN`:
    reuse the already-open stream to grab a snapshot frame + a short clip,
    `record_event`, `notify_photo`.
  - **Stall watchdog:** if no frame for `WATCH_STALL_SECONDS`, kill ffmpeg,
    `stop_livestream`, loop restarts the whole pipeline.
  - On any exception: log, `_maybe_stop`, sleep a few seconds, retry.

### Battery-cam smart filter (modify `_on_detection`)
- eufy labels that are already a wanted class (Person, Unknown person, Vehicle,
  Package) or a ring → alert directly (no vision).
- Ambiguous labels (Motion, Sound) → capture (as today), run `classify()` on
  the snapshot frame; alert only if person/vehicle/package, else record the
  event silently (still shows in the activity feed), no Telegram.
- Out-of-scope labels (Pet, Crying, Package taken) → record only, no alert.
- The clip/snapshot capture is unchanged; only whether we *notify* changes.

### Classification helper (new `classify()`)
- Like `describe()` but asks for a label: prompt returns
  `{"label": PERSON|VEHICLE|PACKAGE|NONE, "detail": "<short>"}`,
  `enable_thinking: False`. Parse JSON, fall back to keyword scan of the text,
  default NONE. Returns `(label, detail)`; `detail` is the "what's going on"
  scene line used in the alert caption.

### Confirmation (false-positive guard) — new
Before any alert fires, the detection must pass a second check, not a single
frame:
- **Continuous doorbell:** the class must appear on two frames within a short
  window (`CONFIRM_WINDOW`, ~3s), or a face/vehicle be positively present.
- **Battery cams:** sample 2–3 frames spread across the captured clip and
  require the wanted class on at least two of them.
- A person detection that yields a confirmed face is auto-confirmed (a real
  face is strong evidence). This is the main lever against shadows, headlight
  sweeps and rain.

### Face recognition — new (`src/managers/faces.py`)
- **Library:** `face_recognition` (dlib), already in the venv and used by
  `skills/facial_recognition/`; lazy-imported, fails soft if missing.
- **Gallery:** `data/eufy/faces/<person>/*.jpg` source photos (one folder per
  person, so the UI can show thumbnails and delete individual photos); 128-d
  encodings cached in `data/eufy/faces/encodings.pkl` (lists of encoding + name),
  rebuilt when a person's photos change.
- **Match:** detect + encode faces in a frame, `face_distance` vs the gallery;
  best distance ≤ `FACE_MATCH_TOLERANCE` (default 0.5, lower = stricter) → that
  name, else "unknown".
- **Use:** in the person path (continuous + battery), run face match on the
  confirmed frame. Caption becomes e.g. "👤 Fuad at the Doorbell — <scene>" or
  "⚠️ Unknown person at the Doorbell — <scene>". Recognized name recorded on
  the event row (new `who` column).
- Blocking inference runs in a thread (`asyncio.to_thread`) so it never stalls
  the ws read loop.

### Enrollment UI — new (Cameras page)
- **Backend** (`routers/cameras.py`): `GET /cameras/people` (list name + photo
  count + thumbnail), `POST /cameras/people/{name}` (multipart image upload →
  save under the person's folder, re-embed), `POST /cameras/people/{name}/from-event/{event_id}`
  (enroll using a past detection snapshot), `DELETE /cameras/people/{name}`,
  `DELETE /cameras/people/{name}/face/{idx}`. Writes go through
  `require_api_key` (header), reads/images through `require_api_key_flexible`.
- **Frontend** (`Cameras.tsx`): a "People" panel — grid of enrolled people with
  their reference thumbnails, an "Add person" form (name + drag/drop or file
  photos), delete. A recent person-detection in the feed gets an
  "Add to a person" affordance that enrolls that face.

### Config / env (all optional, sensible defaults)
- `EUFY_WATCH_SERIALS` — override continuous-watch targets (default: battery-null cams).
- `EUFY_ALERT_CLASSES` — default `person,vehicle,package`.
- Constants in `eufy.py`: `WATCH_FPS=2`, `WATCH_DIFF_THRESHOLD` (tuned, ~8/255),
  `WATCH_VISION_MIN_INTERVAL=8`, `WATCH_ALERT_COOLDOWN=60`, `WATCH_STALL_SECONDS=30`.
- `ATLAS_EUFY_WATCH=off` disables only the continuous watch (battery filter stays).
- `ATLAS_EUFY_FACES=off` disables face recognition (names drop out; everything
  else still works — useful before the model is downloaded or on low resources).
- `FACE_MATCH_TOLERANCE` (default 0.5), `CONFIRM_WINDOW=3`, `CONFIRM_FRAMES=2`.

## What's left to the builder

- Exact diff threshold / fps tuning (start at the defaults above; verify on the
  real doorbell stream).
- MJPEG frame-splitting detail and subprocess stdin back-pressure handling.
- Whether to add a Pillow dependency or reuse an ffmpeg scene-change filter for
  the diff (builder's call; Pillow diff is simpler and already testable).
- `FACE_MATCH_TOLERANCE` tuning on real enrolled photos; min face size to bother
  encoding; how many reference photos per person.
- Face match runs only on confirmed person frames (not every frame), so CPU
  cost stays low; `asyncio.to_thread` keeps it off the event loop.

## Testing

- `classify()` parsing: clean JSON, loose text, empty/thinking-null → NONE.
- Battery filter: Person→alert; Motion+vision(person)→alert;
  Motion+vision(none)→record-only; Pet→record-only; ring→alert.
- Diff gate: unchanged frames → no vision call; changed frame → classify called.
- Watch-target selection: battery-null selected, numeric-battery excluded; env override.
- Per-class alert cooldown suppresses repeats.
- Stall → pipeline restart path.
- Confirmation: single-frame class → no alert; class on two frames → alert.
- Face match: embedding close to a gallery entry → that name; far → unknown;
  no face in frame → unknown person (still alerts).
- Face gallery CRUD: add person + photo, re-embed, list, delete person/face.
- Faces module fails soft when the model is unavailable (recognition off,
  no crash, rest of the pipeline works).
- Keep all existing eufy tests green.

## Reload / rollout

- Backend: `pm2 restart chatty-web-server`, verify health + `pm2 logs`.
- Frontend (enrollment UI): `npm run build` + `pm2 restart order-explorer-frontend`,
  verify the bundle filename changed (per CLAUDE.md).
- No install step: `face_recognition` is already in the venv. Faces fail soft to
  "unknown" if the library is somehow unavailable.
- Suggested build order: (1) confirmation + scene description + battery filter +
  doorbell continuous watch; (2) face recognition + enrollment UI. Shippable
  in two steps if preferred.
