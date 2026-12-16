# Atlas-side camera monitoring Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Atlas do its own camera detection — continuous watch on the wired doorbell, smarter filtered alerts on the battery cams, each alert naming who it is (face recognition) and what's happening (scene description), with a two-check confirmation step to kill false positives.

**Architecture:** Extend the existing `src/managers/eufy.py` P2P pipeline. A per-wired-camera watch loop decodes the always-open stream to low-res JPEGs, gates on pixel-diff, classifies with the local vision model, and confirms across frames before alerting. Battery cams keep eufy's PIR as the wake trigger but route captures through the same classify + confirm filter. A new `src/managers/faces.py` (reusing the repo's already-installed `face_recognition` library) identifies people; enrollment is a People panel on the Cameras page.

**Tech Stack:** Python/asyncio, FastAPI, ffmpeg (h264→mjpeg), Pillow+numpy (pixel-diff), `face_recognition`/dlib (already in venv), local vision LLM (Qwen at 192.168.18.150), React/Vite frontend, SQLite.

**Spec:** `docs/superpowers/specs/2026-12-15-eufy-atlas-monitoring-design.md`

## Global Constraints

- **Faces never leave this machine.** Recognition is local only; no cloud face API. Scene-description frames go only to the on-LAN local vision model.
- Build on existing patterns in `eufy.py` / `routers/cameras.py`; no new service or container.
- Vision model is shared with chat — a pixel-diff gate + `WATCH_VISION_MIN_INTERVAL` protect it; never one vision call per frame.
- Blocking face/ffmpeg work runs off the event loop (`asyncio.to_thread` / async subprocess) so the ws read loop never stalls.
- All new state under `data/eufy/` (confirmed gitignored). No credentials or biometric data committed.
- Vision call must pass `chat_template_kwargs: {"enable_thinking": False}` and guard null content (existing `describe()` pattern).
- Git commits co-authored `Atlas <noreply@infineray.com>` **and** `Claude Opus 4.8 <noreply@anthropic.com>`; no `Claude-Session` line.
- After backend changes: `pm2 restart chatty-web-server`, verify `curl http://localhost:8016/api/chatty/health` + `pm2 logs`. After frontend changes: `npm run build` in `order_explorer_site/frontend`, `pm2 restart order-explorer-frontend`, verify the bundle filename changed.

## Review Focus

- **ws reconnect mid-watch** (`run()` clears `self._sinks`): the watch loop must be torn down and rebuilt with the connection, not leak a dead sink. → Task 3.
- **Vision model returns null / non-JSON / garbage:** `classify_image` must default to `NONE`, never raise into the pipeline. → Task 1.
- **Doorbell stream stalls / never sends a keyframe:** stall watchdog must kill ffmpeg + restart the pipeline, not hang forever. → Task 3.
- **`face_recognition` unavailable or a frame has no detectable face:** identify must fail soft to "unknown" and still alert. → Task 5/6.
- **Enrollment name with path separators / unicode / empty, and photos with 0 or >1 faces:** sanitize the name, reject bad photos with a clear error, never write outside the person's folder. → Task 5/7.

---

## STEP 1 — Detection (continuous watch + confirmation + scene captions + battery filter)

### Task 1: Vision classify + scene description

**Files:**
- Modify: `src/managers/eufy.py`
- Test: `tests/test_eufy_detect.py` (new)

**Interfaces:**
- Produces: `async classify_image(jpeg: bytes, name: str = "") -> tuple[str, str]` — returns `(label, detail)` where `label ∈ {"PERSON","VEHICLE","PACKAGE","NONE"}` and `detail` is a one-sentence scene description (used as the alert caption). Also a module pure helper `parse_classification(content: str) -> tuple[str, str]`.
- Consumes: `core_config.LOCAL_LLM_BASE_URL`, `LOCAL_LLM_MODEL`.

- [ ] **Step 1: Write failing tests** in `tests/test_eufy_detect.py` for `parse_classification`:
```python
def test_parse_classification_json():
    assert eufy.parse_classification('{"label":"PERSON","detail":"A person walks up."}') == ("PERSON", "A person walks up.")
def test_parse_classification_loose_text():
    # no JSON, keyword fallback picks the label, detail is the trimmed text
    lbl, detail = eufy.parse_classification("There is a vehicle in the driveway.")
    assert lbl == "VEHICLE" and "driveway" in detail
def test_parse_classification_empty_defaults_none():
    assert eufy.parse_classification("")[0] == "NONE"
    assert eufy.parse_classification("nothing notable here")[0] == "NONE"
```
- [ ] **Step 2: Run, verify fail** — `venv/bin/python -m pytest tests/test_eufy_detect.py -v` → FAIL (no `parse_classification`).
- [ ] **Step 3: Implement** `parse_classification` (try `json.loads` on the first `{...}`; else scan lowercased text for "person"/"vehicle"/"package", default `NONE`; `detail` = parsed detail or the stripped input) and `classify_image` (same httpx POST shape as `describe()`, prompt asks for strict JSON `{"label": one of PERSON|VEHICLE|PACKAGE|NONE, "detail": "<one sentence>"}`, `enable_thinking: False`; on any exception or empty content return `("NONE", "")`).
- [ ] **Step 4: Run, verify pass.**
- [ ] **Step 5: Commit** — `feat(eufy): vision classify + scene description helper`.

### Task 2: Pure watch helpers (targets, pixel-diff, mjpeg split, confirm)

**Files:**
- Modify: `src/managers/eufy.py`
- Test: `tests/test_eufy_detect.py`

**Interfaces:**
- Produces:
  - `watch_targets(cameras: dict, override: list[str] | None) -> list[str]` — `override` if given, else serials whose `cameras[sn]["battery"] is None`.
  - `_gray_small(jpeg: bytes, size: int = 64) -> "np.ndarray"` and `frame_diff(a, b) -> float` (mean abs diff, 0–255; `frame_diff(x, None)` → large so the first frame always passes).
  - `iter_jpegs(buf: bytearray) -> list[bytes]` — pops complete JPEGs (`0xFFD8…0xFFD9`) out of `buf` in place, leaving the partial tail.
  - `class ConfirmTracker(window: float, needed: int, cooldown: float)` with `offer(label: str, now: float) -> bool` — True only when `label` seen `needed` times within `window` and `cooldown` has elapsed since the last confirmed alert for that label.
- Consumes: constants `WATCH_DIFF_THRESHOLD=8.0`, `WATCH_VISION_MIN_INTERVAL=8`, `WATCH_ALERT_COOLDOWN=60`, `CONFIRM_WINDOW=3.0`, `CONFIRM_FRAMES=2`, `ALERT_CLASSES` (from `EUFY_ALERT_CLASSES`, default `{"PERSON","VEHICLE","PACKAGE"}`).

- [ ] **Step 1: Write failing tests:**
```python
def test_watch_targets_defaults_to_wired():
    cams = {"A": {"battery": 90}, "B": {"battery": None}}
    assert eufy.watch_targets(cams, None) == ["B"]
    assert eufy.watch_targets(cams, ["A"]) == ["A"]
def test_frame_diff_first_frame_and_change():
    a = eufy._gray_small(FIXTURE_BLACK); b = eufy._gray_small(FIXTURE_WHITE)
    assert eufy.frame_diff(a, None) > eufy.WATCH_DIFF_THRESHOLD
    assert eufy.frame_diff(a, b) > eufy.WATCH_DIFF_THRESHOLD
    assert eufy.frame_diff(a, a) == 0
def test_iter_jpegs_pops_complete_frames():
    buf = bytearray(b"\xff\xd8AAA\xff\xd9\xff\xd8BB")  # one whole + one partial
    out = eufy.iter_jpegs(buf)
    assert out == [b"\xff\xd8AAA\xff\xd9"] and bytes(buf) == b"\xff\xd8BB"
def test_confirm_tracker_needs_two_then_cooldown():
    t = eufy.ConfirmTracker(window=3, needed=2, cooldown=60)
    assert t.offer("PERSON", 100.0) is False      # first sighting
    assert t.offer("PERSON", 101.0) is True        # confirmed
    assert t.offer("PERSON", 102.0) is False       # within cooldown
```
(`FIXTURE_BLACK`/`FIXTURE_WHITE` = tiny solid JPEGs built with Pillow in the test.)
- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** the four helpers + constants. `_gray_small` uses `PIL.Image.open(BytesIO).convert("L").resize((size,size))` → `np.asarray(float)`.
- [ ] **Step 4: Run, verify pass.**
- [ ] **Step 5: Commit** — `feat(eufy): pixel-diff, mjpeg split, confirm, watch-target helpers`.

### Task 3: Continuous watch loop for wired cameras

**Files:**
- Modify: `src/managers/eufy.py` (add `_frame_source`, `_watch_loop`; spawn/cancel in `run()`)
- Test: `tests/test_eufy_detect.py`

**Interfaces:**
- Consumes: Task 1 `classify_image`, Task 2 helpers; existing `self._sinks`, `_capture`, `_maybe_stop`, `record_event`, `notify_photo`.
- Produces:
  - `async _frame_source(self, sn) -> AsyncIterator[bytes]` — starts livestream, runs `ffmpeg -f h264 -i pipe:0 -vf fps=WATCH_FPS,scale=WATCH_SCALE:-1 -f image2pipe -vcodec mjpeg pipe:1`, pumps a sink queue → stdin, yields JPEGs via `iter_jpegs`; raises on stall (`WATCH_STALL_SECONDS` with no frame).
  - `async _watch_loop(self, sn)` — outer `while True`: run the pipeline; on exception log, `_maybe_stop(sn)`, `sleep(5)`, retry. Inner: for each frame, if `frame_diff ≥ WATCH_DIFF_THRESHOLD` and `≥ WATCH_VISION_MIN_INTERVAL` since last vision call → `classify_image`; if `label ∈ ALERT_CLASSES` and `ConfirmTracker.offer` True → capture a snapshot frame + short clip, `record_event`, `notify_photo(detail-caption)`.
  - `run()`: after `_build_registry`, `self._watchers = [create_task(self._watch_loop(sn)) for sn in watch_targets(self.cameras, _watch_override())]`; cancel them in the same `finally` as `reader`/`watchdog`. Gated off when `ATLAS_EUFY_WATCH=off`.

- [ ] **Step 1: Write failing test** — monkeypatch `_frame_source` to an async generator yielding canned JPEGs (black, black, white, white), monkeypatch `classify_image` to return `("PERSON","A person at the door.")` for the white frames, monkeypatch `notify_photo`/`_capture`/`record_event`. Assert exactly one alert fires (confirmation + cooldown), with caption containing the detail.
```python
def test_watch_loop_confirms_before_alert(monkeypatch): ...
```
- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** `_frame_source`, `_watch_loop`, the `run()` wiring, `_watch_override()` (reads `EUFY_WATCH_SERIALS`), and constants `WATCH_FPS=2`, `WATCH_SCALE=320`, `WATCH_STALL_SECONDS=30`. Keep `_watch_loop` consuming `self._frame_source(sn)` so the test's monkeypatch is the only seam.
- [ ] **Step 4: Run, verify pass**, plus existing `tests/test_eufy.py` still green.
- [ ] **Step 5: Commit** — `feat(eufy): continuous watch loop for wired cameras`.

### Task 4: Battery-cam smart filter + `who` column

**Files:**
- Modify: `src/managers/eufy.py` (`record_event`, `recent_events`, `_connect` schema, `_on_detection`, add `_decide_alert`)
- Test: `tests/test_eufy_detect.py`

**Interfaces:**
- Produces:
  - events table gains `who TEXT NOT NULL DEFAULT ''`; `_connect()` runs an idempotent `ALTER TABLE events ADD COLUMN who` guarded by a PRAGMA check. `record_event(..., who="")` new kw-arg.
  - `_decide_alert(eufy_label: str, frame_results: list[tuple[str,str]]) -> tuple[bool, str, str]` — returns `(alert, class_label, detail)`. Rule: if `eufy_label` maps to a wanted class (Person/Unknown person/Vehicle/Package) or a ring → alert directly; if ambiguous (Motion/Sound) → alert iff ≥`CONFIRM_FRAMES` of `frame_results` are in `ALERT_CLASSES` (pick the modal class + its detail); Pet/Crying/Package taken → no alert. Pure, testable.
  - `_frames_from_h264(raw: bytes, count: int = 3) -> list[bytes]` — ffmpeg samples up to `count` JPEGs from a clip buffer.
  - `_on_detection` rewritten: capture clip (unchanged), derive frames, `classify_image` each (ambiguous case), `_decide_alert`; always `record_event` (feed), `notify_photo` only when `alert`.
- Consumes: Task 1 `classify_image`, Task 2 `ALERT_CLASSES`.

- [ ] **Step 1: Write failing tests:**
```python
def test_who_column_roundtrip():
    eufy.record_event("S","Side","Person", who="Fuad", ts=1); assert eufy.recent_events()[0]["who"]=="Fuad"
def test_decide_alert_trusts_eufy_person():
    assert eufy._decide_alert("Person", [])[0] is True
def test_decide_alert_ambiguous_motion_needs_vision():
    assert eufy._decide_alert("Motion", [("NONE","")])[0] is False
    assert eufy._decide_alert("Motion", [("PERSON","p"),("PERSON","p")])[0] is True
def test_decide_alert_pet_never_alerts():
    assert eufy._decide_alert("Pet", [("PERSON","p"),("PERSON","p")])[0] is False
```
- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** the schema migration, `_decide_alert`, `_frames_from_h264`, and the `_on_detection` rewrite. (Face lookup is added in Task 6; leave `who=""` here.)
- [ ] **Step 4: Run, verify pass**, existing eufy tests green.
- [ ] **Step 5: Commit** — `feat(eufy): classify-filtered battery-cam alerts + who column`.

---

## STEP 2 — Face recognition + enrollment UI

### Task 5: `faces.py` gallery + matcher

**Files:**
- Create: `src/managers/faces.py`
- Test: `tests/test_faces.py` (new)

**Interfaces:**
- Produces:
  - `FACES_DIR` (= `eufy.DATA_DIR/"faces"`), `ENC_FILE` (`FACES_DIR/"encodings.pkl"`), `FACE_MATCH_TOLERANCE` (env, default 0.5).
  - `available() -> bool` — `face_recognition` importable and `ATLAS_EUFY_FACES != "off"`.
  - `_safe_person(name: str) -> str` — strip to `[A-Za-z0-9 _-]`, collapse spaces, reject empty (raise `ValueError`).
  - `_best_match(known_encs, known_names, enc, tolerance) -> tuple[str|None, float]` — pure numpy nearest by Euclidean distance; name if ≤ tolerance else `(None, dist)`.
  - `add_photo(person: str, jpeg: bytes) -> dict` — save under `FACES_DIR/<safe>/<uuid>.jpg` only if exactly one face; rebuild cache; `{ "ok": bool, "faces": int, "error"?: str }`.
  - `list_people() -> list[dict]` — `[{ "name", "photos": [filename...], "count" }]`.
  - `delete_person(person)`, `delete_photo(person, filename)` (filename `_SAFE`-checked).
  - `async identify(jpeg: bytes) -> tuple[str|None, float]` — `asyncio.to_thread` the dlib work; `(None, 1.0)` when unavailable / no face / no gallery.
- Consumes: `eufy.DATA_DIR`.

- [ ] **Step 1: Write failing tests** (no dlib needed — test the pure + filesystem parts):
```python
def test_safe_person_sanitizes_and_rejects():
    assert faces._safe_person(" Fu/ad ") == "Fuad"
    assert "/" not in faces._safe_person("../etc") and ".." not in faces._safe_person("../etc")
    with pytest.raises(ValueError): faces._safe_person("///")   # nothing left after stripping
def test_best_match_within_and_outside_tolerance():
    import numpy as np
    known=[np.zeros(128)], names=["Fuad"]
    assert faces._best_match(known, names, np.zeros(128), 0.5)[0] == "Fuad"
    assert faces._best_match(known, names, np.ones(128), 0.5)[0] is None
def test_list_and_delete_people(tmp_faces):   # fixture points FACES_DIR at tmp
    (faces.FACES_DIR/"Fuad").mkdir(parents=True); (faces.FACES_DIR/"Fuad"/"a.jpg").write_bytes(b"x")
    assert faces.list_people() == [{"name":"Fuad","photos":["a.jpg"],"count":1}]
    faces.delete_person("Fuad"); assert faces.list_people() == []
def test_identify_fail_soft(monkeypatch):
    monkeypatch.setattr(faces, "available", lambda: False)
    assert run(faces.identify(b"x")) == (None, 1.0)
```
- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** `faces.py`. `add_photo`/`identify` lazy-`import face_recognition`; cache = pickle of `{"encodings":[...], "names":[...]}`, rebuilt from the per-person folders, invalidated by folder mtime.
- [ ] **Step 4: Run, verify pass.**
- [ ] **Step 5: Commit** — `feat(faces): local face gallery + matcher (reuses face_recognition)`.

### Task 6: Wire faces into the person alert path

**Files:**
- Modify: `src/managers/eufy.py` (`_watch_loop` person branch, `_on_detection`)
- Test: `tests/test_eufy_detect.py`

**Interfaces:**
- Consumes: `faces.identify`.
- Produces: when an alert's class is `PERSON`, call `await faces.identify(frame)`; caption prefix `👤 {name}` if matched else `⚠️ Unknown person`, append scene detail; pass `who=name or ""` to `record_event`. Non-person classes unchanged.

- [ ] **Step 1: Write failing test** — monkeypatch `faces.identify` → `("Fuad", 0.3)`; drive a confirmed PERSON through the battery path (`_on_detection` via faked `_capture`/`_frames_from_h264`/`classify_image`); assert `notify_photo` caption contains "Fuad" and the event row's `who == "Fuad"`. A second test with `identify → (None, 0.9)` asserts caption contains "Unknown person".
- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** the wiring in both the watch and battery person branches (factor a small `_person_caption(name, detail)` helper to share).
- [ ] **Step 4: Run, verify pass**, all eufy tests green.
- [ ] **Step 5: Commit** — `feat(eufy): name people in person alerts via face recognition`.

### Task 7: Enrollment API endpoints

**Files:**
- Modify: `src/web/routers/cameras.py`
- Test: `tests/test_cameras_people.py` (new, FastAPI `TestClient`)

**Interfaces:**
- Consumes: `faces` module, existing `require_api_key` (header, for writes) and `require_api_key_flexible` (router default, for reads/media).
- Produces endpoints under `/api/chatty/cameras`:
  - `GET /people` → `{ "people": faces.list_people(), "available": faces.available() }`.
  - `GET /media/face/{person}/{filename}` → `FileResponse` (both `_SAFE`-checked).
  - `POST /people/{name}` (multipart `file: UploadFile`, `Depends(require_api_key)`) → `faces.add_photo`; 400 on `{ok:false}`.
  - `POST /people/{name}/from-event/{event_id}` (`require_api_key`) → look up the event's snapshot in `SNAP_DIR`, enroll it.
  - `DELETE /people/{name}` and `DELETE /people/{name}/face/{filename}` (`require_api_key`).

- [ ] **Step 1: Write failing tests** — monkeypatch `faces.list_people`/`add_photo`/`delete_person`; assert `GET /people` shape, `POST` multipart calls `add_photo` and 400s on failure, `DELETE` calls through, bad filename on media → 400. Use the project's existing TestClient/auth fixture pattern.
- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** the endpoints.
- [ ] **Step 4: Run, verify pass.**
- [ ] **Step 5: Commit** — `feat(cameras): face-enrollment API (people CRUD)`.

### Task 8: Cameras-page People panel

**Files:**
- Modify: `order_explorer_site/frontend/src/chattyApi.ts`, `order_explorer_site/frontend/src/pages/Cameras.tsx`
- Test: manual (frontend build + screenshot)

**Interfaces:**
- Consumes: Task 7 endpoints.
- Produces: `chattyApi.ts` — `Person` interface, `listPeople()`, `addPersonPhoto(name, File)` (FormData), `enrollFromEvent(name, eventId)`, `deletePerson(name)`, `deletePersonPhoto(name, filename)`, `faceThumbUrl(name, filename)` (with `?api_key=`). `Cameras.tsx` — a "People" panel: enrolled people with reference thumbnails + delete, an "Add person" form (name + photo file), and an "Add to a person" action on person-events in the feed; the feed shows `who` when present.

- [ ] **Step 1: Implement** the API fns + the People panel UI (follow the existing `Cameras.tsx` card/badge styling).
- [ ] **Step 2: Build** — `cd order_explorer_site/frontend && npm run build`.
- [ ] **Step 3: Verify bundle changed** — `grep -o 'src="[^"]*\.js"' <(curl -s http://localhost:5173/)` and grep the new `dist/assets/*.js` for a People-panel string.
- [ ] **Step 4: Restart + verify** — `pm2 restart order-explorer-frontend`; load the Cameras page, confirm the People panel renders.
- [ ] **Step 5: Commit** — `feat(cameras-ui): People enrollment panel`.

---

## Final verification (after Task 8)

- [ ] `venv/bin/python -m pytest tests/ -q` — full suite green (incl. new `test_eufy_detect.py`, `test_faces.py`, `test_cameras_people.py`).
- [ ] `venv/bin/ruff check .` clean.
- [ ] `pm2 restart chatty-web-server`; `curl http://localhost:8016/api/chatty/health` ok; `pm2 logs chatty-web-server --lines 20 --nostream` shows the watcher connected for the Doorbell, no tracebacks.
- [ ] Enroll a face from the Cameras page; trigger a person event; confirm the Telegram alert names them + describes the scene; confirm a non-person motion does **not** alert.
