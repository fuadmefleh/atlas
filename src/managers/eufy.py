"""eufy cameras for Atlas.

A local `eufy-security-ws` container (the `bropat/eufy-security-ws` image) holds
the login to eufy's cloud + P2P. It lists the cameras, delivers
motion/person/ring events, and streams live video over the websocket — which is
how we capture frames and clips. That P2P path works for every camera (the
battery eufyCams and the doorbells alike) and at full sensor resolution; the
HomeBase's own RTSP server is flaky per-camera, so we don't rely on it.

Battery cameras sleep, so there is no 24/7 feed: `start_livestream` wakes a
camera, we grab what we need from the video it sends, then let it sleep. Motion
events already arrive woken. "Live view" keeps a camera awake while a browser
watches and polls fresh frames.

State: data/eufy/eufy.db (events) + data/eufy/{snapshots,clips}/.
"""
import asyncio
import base64
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import time
from contextlib import suppress
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional

import httpx
import numpy as np
import websockets

from src.core import config as core_config

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.getenv("ATLAS_EUFY_DIR") or _REPO_ROOT / "data" / "eufy")
SNAP_DIR = DATA_DIR / "snapshots"
CLIP_DIR = DATA_DIR / "clips"

WS_URL = os.getenv("EUFY_WS_URL", "ws://127.0.0.1:3012")
SCHEMA_VERSION = 21

LIVE_TIMEOUT = 25         # keep a camera awake this long past the last heartbeat
SNAPSHOT_TTL = 8          # reuse a snapshot this fresh instead of re-waking
WAKE_SECONDS = 40         # wait this long for a sleeping camera's first frames
SNAPSHOT_WINDOW = 2.5     # seconds of video to collect for a still (needs a keyframe)
CLIP_SECONDS = 20
MOTION_DEBOUNCE = 45      # ignore repeat motion on one camera within this window
EUFY_SNAPSHOT_HISTORY = int(os.getenv("EUFY_SNAPSHOT_HISTORY", "200"))  # archived snaps kept per camera

# Atlas-side continuous watch (wired cameras only).
WATCH_FPS = 2                    # frames/sec decoded from the live stream
WATCH_SCALE = 320                # decode width (px) for the diff/vision frames
WATCH_DIFF_THRESHOLD = 8.0       # mean grayscale change (0-255) that counts as motion
WATCH_VISION_MIN_INTERVAL = 2    # min seconds between vision calls per camera
WATCH_ALERT_COOLDOWN = 60        # min seconds between alerts of one class per camera
WATCH_STALL_SECONDS = 30         # no frame for this long → restart the pipeline
CONFIRM_WINDOW = 6.0             # a class must repeat within this window to confirm
CONFIRM_FRAMES = 2               # how many sightings confirm a detection
ALERT_CLASSES = {c.strip().upper() for c in
                 os.getenv("EUFY_ALERT_CLASSES", "person,vehicle,package").split(",")
                 if c.strip()}

# Detection events worth a snapshot + alert, mapped to a human label.
DETECTION_EVENTS = {
    "motion detected": "Motion",
    "person detected": "Person",
    "pet detected": "Pet",
    "vehicle detected": "Vehicle",
    "sound detected": "Sound",
    "crying detected": "Crying",
    "stranger person detected": "Unknown person",
    "package delivered": "Package",
    "package taken": "Package taken",
    "rings": "Doorbell ring",
}


# Vision-model classes we act on, plus how to spot them in loose text.
_CLASS_KEYWORDS = [("PERSON", "person"), ("VEHICLE", "vehicle"),
                   ("PACKAGE", "package")]


def parse_classification(content: str) -> tuple[str, str]:
    """Turn a vision-model reply into ``(label, detail)``.

    Prefers a JSON object ``{"label": ..., "detail": ...}``; falls back to a
    keyword scan of the text. Unknown / empty → ``("NONE", <stripped text>)``.
    """
    text = (content or "").strip()
    if not text:
        return ("NONE", "")
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(text[start:end + 1])
            label = str(obj.get("label", "")).strip().upper()
            detail = str(obj.get("detail", "")).strip()
            if label not in {"PERSON", "VEHICLE", "PACKAGE", "NONE"}:
                label = "NONE"
            return (label, detail or text)
        except (ValueError, AttributeError):
            pass
    low = text.lower()
    for label, kw in _CLASS_KEYWORDS:
        if kw in low:
            return (label, text)
    return ("NONE", text)


def _now() -> float:
    """Wall clock, wrapped so tests can control time in the watch loop."""
    return time.time()


def _watch_override() -> Optional[List[str]]:
    raw = os.getenv("EUFY_WATCH_SERIALS", "").strip()
    return [s.strip() for s in raw.split(",") if s.strip()] or None


# How eufy's own (human) detection labels map onto our alert policy.
_DIRECT_ALERT_LABELS = {"Person", "Unknown person", "Vehicle", "Package", "Doorbell ring"}
_AMBIGUOUS_LABELS = {"Motion", "Sound"}      # trust only if vision confirms


def _decide_alert(eufy_label: str, frame_results: List[tuple]) -> tuple:
    """Decide whether a battery-cam detection should alert.

    Returns ``(alert, kind, detail)``. A label eufy already classified as a
    wanted class (or a ring) alerts directly; an ambiguous "Motion"/"Sound"
    alerts only if at least ``CONFIRM_FRAMES`` sampled frames classify as a
    wanted class; anything else (Pet, Crying, …) never alerts.
    """
    if eufy_label in _DIRECT_ALERT_LABELS:
        return (True, eufy_label, "")
    if eufy_label in _AMBIGUOUS_LABELS:
        hits = [(lbl, det) for (lbl, det) in frame_results if lbl in ALERT_CLASSES]
        if len(hits) >= CONFIRM_FRAMES:
            from collections import Counter
            modal = Counter(lbl for lbl, _ in hits).most_common(1)[0][0]
            detail = next((det for lbl, det in hits if lbl == modal), "")
            return (True, modal.capitalize(), detail)
    return (False, eufy_label, "")


def _is_person(kind: str) -> bool:
    return "PERSON" in kind.upper()


def _first_frame(raw: bytes, snap) -> bytes:
    """A single JPEG frame for face lookup: the written snapshot if present,
    else the first frame decoded from the clip."""
    if snap is not None and snap.exists():
        try:
            return snap.read_bytes()
        except OSError:
            pass
    frames = _frames_from_h264(raw, 1)
    return frames[0] if frames else b""


def _person_caption(name: Optional[str], cam: str, detail: str) -> str:
    who = f"👤 {name}" if name else "⚠️ Unknown person"
    base = f"{who} — {cam}"
    return f"{base}: {detail}" if detail else base


def _frames_from_h264(raw: bytes, count: int = 3) -> List[bytes]:
    """Sample up to ``count`` JPEG frames from a captured H.264 clip buffer."""
    if not raw:
        return []
    try:
        p = subprocess.run(
            ["ffmpeg", "-y", "-f", "h264", "-i", "pipe:0", "-vf", "fps=1",
             "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"],
            input=raw, capture_output=True, timeout=30)
    except subprocess.TimeoutExpired:
        return []
    return iter_jpegs(bytearray(p.stdout))[:count]


def watch_targets(cameras: Dict[str, Any], override: Optional[List[str]]) -> List[str]:
    """Which cameras Atlas watches continuously: the override if given, else the
    wired ones (battery is None)."""
    if override:
        return list(override)
    return [sn for sn, c in cameras.items() if c.get("battery") is None]


def _gray_small(jpeg: bytes, size: int = 64) -> np.ndarray:
    """Decode a JPEG to a small grayscale float array for cheap diffing."""
    from io import BytesIO

    from PIL import Image
    img = Image.open(BytesIO(jpeg)).convert("L").resize((size, size))
    return np.asarray(img, dtype=float)


def frame_diff(a: np.ndarray, b: Optional[np.ndarray]) -> float:
    """Mean absolute grayscale difference (0-255). No previous frame → large,
    so the first frame of a stream always passes the gate."""
    if b is None:
        return 255.0
    return float(np.mean(np.abs(a - b)))


def iter_jpegs(buf: bytearray) -> List[bytes]:
    """Pop every complete JPEG (SOI 0xFFD8 … EOI 0xFFD9) out of ``buf`` in place,
    leaving any partial trailing frame in the buffer."""
    out: List[bytes] = []
    while True:
        start = buf.find(b"\xff\xd8")
        if start < 0:
            break
        end = buf.find(b"\xff\xd9", start + 2)
        if end < 0:
            del buf[:start]      # drop leading junk, keep the partial frame
            break
        out.append(bytes(buf[start:end + 2]))
        del buf[:end + 2]
    return out


class ConfirmTracker:
    """Requires a class to be seen ``needed`` times within ``window`` seconds
    before it alerts, then suppresses repeats for ``cooldown`` seconds."""

    def __init__(self, window: float = CONFIRM_WINDOW, needed: int = CONFIRM_FRAMES,
                 cooldown: float = WATCH_ALERT_COOLDOWN) -> None:
        self.window = window
        self.needed = needed
        self.cooldown = cooldown
        self._seen: Dict[str, List[float]] = {}
        self._last_alert: Dict[str, float] = {}

    def offer(self, label: str, now: float) -> bool:
        if now - self._last_alert.get(label, -1e9) < self.cooldown:
            return False
        seen = [t for t in self._seen.get(label, []) if now - t < self.window]
        seen.append(now)
        self._seen[label] = seen
        if len(seen) >= self.needed:
            self._last_alert[label] = now
            self._seen[label] = []
            return True
        return False


# ── storage ──────────────────────────────────────────────────────────────────

def _connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATA_DIR / "eufy.db", timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            serial TEXT NOT NULL,
            camera TEXT NOT NULL,
            kind TEXT NOT NULL,
            snapshot TEXT NOT NULL DEFAULT '',
            clip TEXT NOT NULL DEFAULT ''
        )"""
    )
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(events)")}
    if "who" not in cols:
        conn.execute("ALTER TABLE events ADD COLUMN who TEXT NOT NULL DEFAULT ''")
    return conn


def record_event(serial: str, camera: str, kind: str, snapshot: str = "", clip: str = "",
                 ts: Optional[float] = None, who: str = "") -> int:
    conn = _connect()
    try:
        cur = conn.execute(
            "INSERT INTO events (ts, serial, camera, kind, snapshot, clip, who) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (ts or time.time(), serial, camera, kind, snapshot, clip, who))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def recent_events(limit: int = 50, serial: Optional[str] = None) -> List[Dict[str, Any]]:
    conn = _connect()
    try:
        if serial:
            rows = conn.execute("SELECT * FROM events WHERE serial = ? ORDER BY ts DESC LIMIT ?",
                                (serial, limit)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM events ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


# ── Telegram ─────────────────────────────────────────────────────────────────

async def _telegram(method: str, data: Dict[str, Any], files: Optional[Dict[str, Any]] = None) -> None:
    token = core_config.TELEGRAM_BOT_TOKEN
    chat = os.getenv("WEB_USER_ID", "")
    if not token or not chat:
        logger.info("eufy alert (no Telegram): %s", data.get("caption") or data.get("text"))
        return
    data = {"chat_id": chat, **data}
    async with httpx.AsyncClient(timeout=30) as c:
        await c.post(f"https://api.telegram.org/bot{token}/{method}", data=data, files=files)


async def notify_photo(path: Optional[Path], caption: str) -> None:
    if path and path.exists():
        with path.open("rb") as f:
            await _telegram("sendPhoto", {"caption": caption[:1000]}, {"photo": (path.name, f, "image/jpeg")})
    else:
        await _telegram("sendMessage", {"text": caption[:4000]})


# ── eufy-security-ws client ──────────────────────────────────────────────────

class EufyError(RuntimeError):
    pass


class EufyClient:
    """Persistent websocket connection to eufy-security-ws."""

    def __init__(self) -> None:
        self.ws = None
        self.cameras: Dict[str, Dict[str, Any]] = {}
        self._futures: Dict[str, asyncio.Future] = {}
        self._mid = 0
        self._send_lock = asyncio.Lock()
        self._cam_locks: Dict[str, asyncio.Lock] = {}
        self._sinks: Dict[str, List[asyncio.Queue]] = {}   # sn -> video-data queues
        self._live_until: Dict[str, float] = {}
        self._last_motion: Dict[str, float] = {}
        self.connected = False
        self.last_error = ""

    # -- read side -------------------------------------------------------------

    def list_cameras(self) -> List[Dict[str, Any]]:
        now = time.time()
        out = []
        for sn, c in sorted(self.cameras.items(), key=lambda kv: kv[1].get("name", "")):
            snap = SNAP_DIR / f"{sn}.jpg"
            out.append({**c, "serial": sn,
                        "live": self._live_until.get(sn, 0) > now,
                        "snapshot_ts": snap.stat().st_mtime if snap.exists() else None})
        return out

    def _lock(self, sn: str) -> asyncio.Lock:
        return self._cam_locks.setdefault(sn, asyncio.Lock())

    # -- command plumbing ------------------------------------------------------

    async def command(self, command: str, timeout: float = 20, **kw) -> Dict[str, Any]:
        if self.ws is None:
            raise EufyError("not connected to eufy-security-ws")
        self._mid += 1
        mid = f"a{self._mid}"
        fut = asyncio.get_event_loop().create_future()
        self._futures[mid] = fut
        async with self._send_lock:
            await self.ws.send(json.dumps({"messageId": mid, "command": command, **kw}))
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._futures.pop(mid, None)

    # -- connection loop -------------------------------------------------------

    async def run(self) -> None:
        while True:
            try:
                async with websockets.connect(WS_URL, max_size=None, ping_interval=20) as ws:
                    self.ws = ws
                    await ws.recv()  # version banner
                    reader = asyncio.create_task(self._read_loop(ws))
                    watchdog = asyncio.create_task(self._live_watchdog())
                    watchers: List[asyncio.Task] = []
                    try:
                        await self.command("set_api_schema", schemaVersion=SCHEMA_VERSION)
                        state = (await self.command("start_listening", timeout=40))["result"]["state"]
                        await self._build_registry(state)
                        self.connected = True
                        self.last_error = ""
                        logger.info("eufy: connected, %d cameras", len(self.cameras))
                        if os.getenv("ATLAS_EUFY_WATCH", "on") != "off":
                            targets = watch_targets(self.cameras, _watch_override())
                            watchers = [asyncio.create_task(self._watch_loop(sn)) for sn in targets]
                            if targets:
                                logger.info("eufy: watching %d wired camera(s): %s",
                                            len(targets), ", ".join(targets))
                        await reader
                    finally:
                        reader.cancel()
                        watchdog.cancel()
                        for w in watchers:
                            w.cancel()
            except Exception as e:  # noqa: BLE001 — reconnect on anything
                self.connected = False
                self.last_error = str(e) or e.__class__.__name__
                logger.warning("eufy ws down (%s); retrying in 10s", self.last_error)
            finally:
                self.ws = None
                self._sinks.clear()
                self._live_until.clear()
            await asyncio.sleep(10)

    async def _read_loop(self, ws) -> None:
        async for raw in ws:
            self._dispatch(json.loads(raw))

    async def _live_watchdog(self) -> None:
        """Stop any live hold that has expired, so an abandoned browser (one that
        never sent 'stop') can't leave a battery camera streaming forever."""
        while True:
            await asyncio.sleep(10)
            now = time.time()
            for sn, until in list(self._live_until.items()):
                if until <= now:
                    self._live_until.pop(sn, None)
                    if not self._sinks.get(sn):
                        try:
                            await self.command("device.stop_livestream", serialNumber=sn)
                        except Exception:  # noqa: BLE001
                            pass

    async def _build_registry(self, state: Dict[str, Any]) -> None:
        props: Dict[str, Dict[str, Any]] = {}
        for sn in state.get("devices", []):
            try:
                props[sn] = (await self.command("device.get_properties", serialNumber=sn))["result"]["properties"]
            except Exception as e:  # noqa: BLE001
                logger.warning("eufy: properties for %s failed: %s", sn, e)
        self.cameras = {sn: {
            "name": p.get("name") or sn,
            "model": p.get("model", ""),
            "station": p.get("stationSerialNumber", ""),
            "battery": p.get("battery"),
            "charging": p.get("chargingStatus"),
            "wifi_rssi": p.get("wifiRssi"),
            "enabled": p.get("enabled", True),
            "motion_detection": p.get("motionDetection"),
        } for sn, p in props.items()}

    def _dispatch(self, msg: Dict[str, Any]) -> None:
        if msg.get("type") == "result" and msg.get("messageId") in self._futures:
            fut = self._futures.get(msg["messageId"])
            if fut and not fut.done():
                if msg.get("success"):
                    fut.set_result(msg)
                else:
                    fut.set_exception(EufyError(msg.get("errorCode", "command failed")))
            return
        if msg.get("type") == "event":
            self._on_event(msg.get("event", {}))

    def _on_event(self, ev: Dict[str, Any]) -> None:
        if ev.get("source") != "device":
            return
        sn = ev.get("serialNumber", "")
        name = ev.get("event", "")
        if name == "livestream video data":
            sinks = self._sinks.get(sn)
            if sinks:
                chunk = bytes(ev.get("buffer", {}).get("data", []))
                for q in sinks:
                    q.put_nowait(chunk)
            return
        if name == "property changed" and sn in self.cameras:
            key = {"battery": "battery", "chargingStatus": "charging", "enabled": "enabled",
                   "motionDetection": "motion_detection", "wifiRssi": "wifi_rssi"}.get(ev.get("name", ""))
            if key:
                self.cameras[sn][key] = ev.get("value")
            return
        if name in DETECTION_EVENTS and ev.get("state") and sn in self.cameras:
            now = time.time()
            if now - self._last_motion.get(sn, 0) < MOTION_DEBOUNCE:
                return
            self._last_motion[sn] = now
            asyncio.create_task(self._on_detection(sn, DETECTION_EVENTS[name]))

    async def _on_detection(self, sn: str, label: str) -> None:
        name = self.cameras.get(sn, {}).get("name", sn)
        try:
            raw = await self._capture(sn, CLIP_SECONDS)
            snap = _write_frame(raw, SNAP_DIR / f"{sn}.jpg")
            clip = _write_clip(raw, CLIP_DIR / f"{sn}-{int(time.time())}.mp4")
            frame_results: List[tuple] = []
            if label in _AMBIGUOUS_LABELS:
                # ffmpeg decode is blocking → keep it off the event loop.
                for frame in await asyncio.to_thread(_frames_from_h264, raw, CONFIRM_FRAMES + 1):
                    frame_results.append(await self.classify_image(frame, name))
            alert, kind, detail = _decide_alert(label, frame_results)
            who = ""
            caption = f"📷 {kind} — {name}: {detail}" if detail else f"📷 {kind} — {name}"
            if alert:
                frame = await asyncio.to_thread(_first_frame, raw, snap)
                if not detail:
                    # A directly-trusted eufy label skipped vision; still describe the scene.
                    _, detail = await self.classify_image(frame, name)
                if _is_person(kind):
                    from src.managers import faces
                    matched, _ = await faces.identify(frame)
                    who = matched or ""
                    caption = _person_caption(matched, name, detail)
                else:
                    caption = f"📷 {kind} — {name}: {detail}" if detail else f"📷 {kind} — {name}"
            archived = _archive_snapshot(sn, snap)
            record_event(sn, name, kind if alert else label,
                         snapshot=archived or (snap.name if snap else ""),
                         clip=clip.name if clip else "", who=who)
            if alert:
                await notify_photo(snap, caption)
        except Exception:  # noqa: BLE001
            logger.exception("eufy: handling %s on %s failed", label, name)
            record_event(sn, name, label)
            await _telegram("sendMessage", {"text": f"📷 {label} — {name} (capture failed)"})

    # -- capture ---------------------------------------------------------------

    async def _capture(self, sn: str, record_seconds: float) -> bytes:
        """Wake the camera (if needed) and return `record_seconds` of H.264."""
        if sn not in self.cameras:
            raise EufyError("unknown camera")
        q: asyncio.Queue = asyncio.Queue()
        self._sinks.setdefault(sn, []).append(q)
        try:
            try:
                await self.command("device.start_livestream", serialNumber=sn)
            except EufyError as e:
                if "already" not in str(e).lower():
                    raise
            buf = bytearray()
            wake_deadline = time.time() + WAKE_SECONDS
            # Wait for the first frame data (the camera waking up).
            while not buf:
                remaining = wake_deadline - time.time()
                if remaining <= 0:
                    raise EufyError(f"{self.cameras[sn]['name']} did not wake in time")
                try:
                    buf += await asyncio.wait_for(q.get(), timeout=remaining)
                except asyncio.TimeoutError:
                    raise EufyError(f"{self.cameras[sn]['name']} did not wake in time")
            # Then collect for the requested window.
            stop = time.time() + record_seconds
            while time.time() < stop:
                try:
                    buf += await asyncio.wait_for(q.get(), timeout=stop - time.time())
                except asyncio.TimeoutError:
                    break
            return bytes(buf)
        finally:
            self._sinks[sn].remove(q)
            await self._maybe_stop(sn)

    async def _maybe_stop(self, sn: str) -> None:
        if not self._sinks.get(sn) and self._live_until.get(sn, 0) <= time.time():
            try:
                await self.command("device.stop_livestream", serialNumber=sn)
            except Exception:  # noqa: BLE001
                pass

    async def snapshot(self, sn: str, max_age: float = SNAPSHOT_TTL) -> Optional[Path]:
        if sn not in self.cameras:
            raise EufyError("unknown camera")
        out = SNAP_DIR / f"{sn}.jpg"
        if out.exists() and time.time() - out.stat().st_mtime < max_age:
            return out
        async with self._lock(sn):
            if out.exists() and time.time() - out.stat().st_mtime < max_age:
                return out
            raw = await self._capture(sn, SNAPSHOT_WINDOW)
            return _write_frame(raw, out)

    async def record_clip(self, sn: str, seconds: int = CLIP_SECONDS) -> Optional[Path]:
        async with self._lock(sn):
            raw = await self._capture(sn, seconds)
            _write_frame(raw, SNAP_DIR / f"{sn}.jpg")
            return _write_clip(raw, CLIP_DIR / f"{sn}-{int(time.time())}.mp4")

    async def go_live(self, sn: str) -> None:
        """Keep a camera awake for a watching browser; heartbeat to extend."""
        if sn not in self.cameras:
            raise EufyError("unknown camera")
        self._live_until[sn] = time.time() + LIVE_TIMEOUT
        try:
            await self.command("device.start_livestream", serialNumber=sn)
        except EufyError as e:
            if "already" not in str(e).lower():
                self._live_until.pop(sn, None)
                raise

    async def end_live(self, sn: str) -> None:
        self._live_until.pop(sn, None)
        await self._maybe_stop(sn)

    # -- continuous watch (wired cameras) --------------------------------------

    async def _frame_source(self, sn: str) -> AsyncIterator[bytes]:
        """Keep the camera's P2P stream open and yield decoded JPEG frames.

        Runs ffmpeg as a persistent decoder fed by a sink queue; raises if the
        stream stalls for ``WATCH_STALL_SECONDS`` so the caller can restart it.
        """
        q: asyncio.Queue = asyncio.Queue()
        self._sinks.setdefault(sn, []).append(q)
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-fflags", "nobuffer", "-f", "h264", "-i", "pipe:0",
            "-vf", f"fps={WATCH_FPS},scale={WATCH_SCALE}:-1",
            "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)

        async def pump() -> None:
            try:
                while True:
                    chunk = await q.get()
                    proc.stdin.write(chunk)
                    await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, RuntimeError):
                pass

        pump_task = asyncio.create_task(pump())
        try:
            try:
                await self.command("device.start_livestream", serialNumber=sn)
            except EufyError as e:
                if "already" not in str(e).lower():
                    raise
            buf = bytearray()
            while True:
                try:
                    data = await asyncio.wait_for(proc.stdout.read(65536), WATCH_STALL_SECONDS)
                except asyncio.TimeoutError:
                    raise EufyError(f"{sn} watch stream stalled")
                if not data:
                    break
                buf.extend(data)
                for jpeg in iter_jpegs(buf):
                    yield jpeg
        finally:
            pump_task.cancel()
            await asyncio.gather(pump_task, return_exceptions=True)
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            with suppress(Exception):
                await proc.wait()      # reap the child so restarts don't pile up zombies
            sinks = self._sinks.get(sn)
            if sinks and q in sinks:
                sinks.remove(q)
            await self._maybe_stop(sn)

    async def _watch_once(self, sn: str) -> None:
        """One pass over the frame source: diff-gate → classify → confirm → alert."""
        prev = None
        last_vision = -1e9
        tracker = ConfirmTracker()
        name = self.cameras.get(sn, {}).get("name", sn)
        async for jpeg in self._frame_source(sn):
            gray = _gray_small(jpeg)
            now = _now()
            if frame_diff(gray, prev) >= WATCH_DIFF_THRESHOLD and \
                    now - last_vision >= WATCH_VISION_MIN_INTERVAL:
                last_vision = now
                label, detail = await self.classify_image(jpeg, name)
                if label in ALERT_CLASSES and tracker.offer(label, now):
                    await self._watch_alert(sn, jpeg, label, detail)
            prev = gray

    async def _watch_loop(self, sn: str) -> None:
        """Supervise `_watch_once`, restarting the pipeline on any failure."""
        while True:
            try:
                await self._watch_once(sn)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 — keep the watcher alive
                logger.warning("eufy: watch loop for %s failed (%s); restarting", sn, e)
            await self._maybe_stop(sn)
            await asyncio.sleep(5)

    async def _watch_alert(self, sn: str, jpeg: bytes, label: str, detail: str) -> None:
        name = self.cameras.get(sn, {}).get("name", sn)
        snap = SNAP_DIR / f"{sn}.jpg"
        try:
            snap.parent.mkdir(parents=True, exist_ok=True)
            snap.write_bytes(jpeg)
        except OSError:
            snap = None
        clip_name = ""
        try:
            clip = await self.record_clip(sn)
            clip_name = clip.name if clip else ""
        except Exception:  # noqa: BLE001 — a missing clip must not drop the alert
            logger.debug("eufy: watch clip for %s failed", sn)
        kind = label.capitalize()
        who = ""
        if _is_person(kind):
            from src.managers import faces
            matched, _ = await faces.identify(jpeg)
            who = matched or ""
            caption = _person_caption(matched, name, detail)
        else:
            caption = f"📷 {kind} — {name}: {detail}" if detail else f"📷 {kind} — {name}"
        archived = _archive_snapshot(sn, snap)
        record_event(sn, name, kind, snapshot=archived or (snap.name if snap else ""),
                     clip=clip_name, who=who)
        await notify_photo(snap, caption)

    async def classify_image(self, jpeg: bytes, name: str = "") -> tuple[str, str]:
        """Classify a JPEG frame and describe the scene.

        Returns ``(label, detail)`` with label ∈ PERSON/VEHICLE/PACKAGE/NONE and
        detail a one-sentence description for the alert. Fails soft to
        ``("NONE", "")`` on any error or empty reply — never raises into the
        detection pipeline.
        """
        if not jpeg:
            return ("NONE", "")
        b64 = base64.b64encode(jpeg).decode()
        where = f" from my '{name}' security camera" if name else ""
        prompt = (
            f"This is a frame{where}. Decide whether it clearly shows a PERSON, "
            "a VEHICLE, or a PACKAGE/delivery. Reply with ONLY a JSON object: "
            '{"label": one of PERSON|VEHICLE|PACKAGE|NONE, '
            '"detail": "<one sentence describing what is happening>"}. '
            "Use NONE if none is clearly present (shadows, lighting, weather, animals).")
        try:
            async with httpx.AsyncClient(timeout=90) as c:
                r = await c.post(
                    f"{core_config.LOCAL_LLM_BASE_URL.rstrip('/')}/chat/completions",
                    json={"model": core_config.LOCAL_LLM_MODEL, "max_tokens": 300,
                          "chat_template_kwargs": {"enable_thinking": False},
                          "messages": [{"role": "user", "content": [
                              {"type": "text", "text": prompt},
                              {"type": "image_url",
                               "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                          ]}]})
                r.raise_for_status()
                content = (r.json()["choices"][0]["message"].get("content") or "").strip()
        except Exception:  # noqa: BLE001 — classification must never break detection
            logger.exception("eufy: classify_image failed")
            return ("NONE", "")
        if not content:
            return ("NONE", "")
        return parse_classification(content)

    async def describe(self, sn: str) -> str:
        """Grab a fresh frame and ask the local vision model what it sees."""
        snap = await self.snapshot(sn, max_age=SNAPSHOT_TTL)
        if not snap:
            raise EufyError("couldn't get a snapshot")
        b64 = base64.b64encode(snap.read_bytes()).decode()
        name = self.cameras[sn].get("name", sn)
        async with httpx.AsyncClient(timeout=90) as c:
            r = await c.post(
                f"{core_config.LOCAL_LLM_BASE_URL.rstrip('/')}/chat/completions",
                json={"model": core_config.LOCAL_LLM_MODEL, "max_tokens": 300,
                      # Qwen defaults to "thinking", which spends the whole budget
                      # reasoning and returns null content; turn it off.
                      "chat_template_kwargs": {"enable_thinking": False},
                      "messages": [{"role": "user", "content": [
                          {"type": "text", "text": f"This is the live view from my '{name}' security camera. "
                           "Describe what you see in 1-3 sentences: people, vehicles, animals, or anything notable."},
                          {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                      ]}]})
            r.raise_for_status()
            content = (r.json()["choices"][0]["message"].get("content") or "").strip()
            if not content:
                raise EufyError("the vision model returned nothing")
            return content


# ffmpeg helpers (blocking is fine; the buffers are already in memory) ----------

def _prune_snapshots(sn: str, keep: int) -> None:
    """Keep only the ``keep`` newest archived ``{sn}-*.jpg`` snapshots."""
    try:
        archived = sorted(SNAP_DIR.glob(f"{sn}-*.jpg"),
                          key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return
    for p in archived[keep:]:
        with suppress(OSError):
            p.unlink()


def _archive_snapshot(sn: str, snap_path: Optional[Path]) -> Optional[str]:
    """Copy a detection's snapshot to a timestamped archive name, pruning the
    camera's history to EUFY_SNAPSHOT_HISTORY. Returns the archived filename."""
    if not snap_path:
        return None
    try:
        dest = SNAP_DIR / f"{sn}-{int(time.time() * 1000)}.jpg"
        shutil.copyfile(snap_path, dest)
    except OSError:
        return None
    _prune_snapshots(sn, EUFY_SNAPSHOT_HISTORY)
    return dest.name


def _write_frame(h264: bytes, out: Path) -> Optional[Path]:
    if not h264:
        return None
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        p = subprocess.run(["ffmpeg", "-y", "-f", "h264", "-i", "pipe:0", "-frames:v", "1", "-q:v", "3", str(out)],
                           input=h264, capture_output=True, timeout=30)
    except subprocess.TimeoutExpired:
        return None
    return out if p.returncode == 0 and out.exists() and out.stat().st_size > 0 else None


def _write_clip(h264: bytes, out: Path) -> Optional[Path]:
    if not h264:
        return None
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        p = subprocess.run(["ffmpeg", "-y", "-r", "15", "-f", "h264", "-i", "pipe:0", "-c:v", "copy",
                            "-movflags", "+faststart", str(out)],
                           input=h264, capture_output=True, timeout=60)
    except subprocess.TimeoutExpired:
        return None
    return out if p.returncode == 0 and out.exists() and out.stat().st_size > 0 else None


# Module-level singleton, created by the web app's lifespan.
client: Optional[EufyClient] = None


async def scheduler_loop() -> None:
    global client
    if os.getenv("ATLAS_EUFY", "on") == "off" or not os.getenv("EUFY_ACCOUNT_EMAIL"):
        logger.info("eufy integration disabled")
        return
    client = EufyClient()
    await client.run()
