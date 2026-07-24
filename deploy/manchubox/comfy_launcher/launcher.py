"""comfy-launcher: tiny always-on daemon that starts ComfyUI on demand and
stops it when idle, so the RTX A6000's VRAM is free when nothing needs it.

Runs on manchubox on :8189. Atlas calls POST /ensure-up before submitting a
WAN 2.2 S2V job to ComfyUI on :8188.
"""
import asyncio
import json
import os
import signal
import subprocess
import threading
import time
import urllib.request
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import Body, FastAPI

COMFY_DIR = os.environ.get("COMFY_DIR", os.path.expanduser("~/comfy/ComfyUI"))
COMFY_PY = os.environ.get("COMFY_PY", os.path.expanduser("~/comfy/venv/bin/python"))
COMFY_PORT = int(os.environ.get("COMFY_PORT", "8188"))
# Extra ComfyUI args. WAN 2.2 S2V 14B's video-attention activation spike OOMs
# the A6000's 48 GB unless we reserve headroom: --reserve-vram forces more model
# weight offload to the 60 GB system RAM, leaving room for the KSampler spike.
COMFY_EXTRA_ARGS = os.environ.get("COMFY_EXTRA_ARGS", "--reserve-vram 12").split()
IDLE_TIMEOUT = int(os.environ.get("S2V_IDLE_TIMEOUT", "600"))  # seconds
READY_TIMEOUT = int(os.environ.get("COMFY_READY_TIMEOUT", "300"))
REAP_INTERVAL = 30
# While llama-server is paused for an exclusive image job, ComfyUI holds the
# WHOLE GPU and Qwen chat is DOWN — so release it fast once the job finishes
# (short idle) instead of waiting out the long S2V idle above. Back-to-back
# image jobs submitted within this window still reuse the warm ComfyUI. The
# reaper also ticks faster during these sessions so llama comes back promptly.
EXCLUSIVE_IDLE_TIMEOUT = int(os.environ.get("IMAGEGEN_IDLE_TIMEOUT", "15"))
EXCLUSIVE_REAP_INTERVAL = 5

# The resident Qwen3 llama-server permanently holds ~26 GB of the A6000's 48 GB.
# FLUX.2 image jobs need the full GPU, so an /ensure-up with exclusive_gpu=true
# STOPS this systemd --user unit (freeing the VRAM) before starting ComfyUI, and
# the idle reaper STARTS it again once ComfyUI is reaped. SIGSTOP would not do —
# a suspended process keeps its VRAM — so "pause" means stop+start the unit.
# S2V jobs omit exclusive_gpu and run alongside llama unchanged.
LLAMA_UNIT = os.environ.get("LLAMA_UNIT", "llama-server")


@dataclass
class _State:
    running: bool = False
    pid: int | None = None
    last_used: float | None = None
    # True while this launcher has llama-server stopped for an exclusive-GPU
    # (image) job. Guarantees we restart it exactly once, when ComfyUI is reaped.
    llama_paused: bool = False

    def reset(self) -> None:
        self.running = False
        self.pid = None
        self.last_used = None


STATE = _State()
# Serializes start attempts so two overlapping /ensure-up calls can't each
# spawn a ComfyUI process (the second pid would orphan the first, wasting VRAM).
_START_LOCK = threading.Lock()


@asynccontextmanager
async def _lifespan(app: FastAPI):
    # Baseline restore: if the launcher (re)starts and finds ComfyUI down but
    # llama-server stopped, a previous instance was likely killed mid image job.
    # Bring llama back so Qwen chat recovers (safe: nothing holds the GPU).
    if not _comfy_responds() and not _llama_active():
        print("[launcher] startup: ComfyUI down and llama-server inactive — "
              "restoring llama-server", flush=True)
        _systemctl("start")

    async def loop() -> None:
        while True:
            # Tick fast while an exclusive image session holds the GPU so llama
            # is restored quickly; fall back to the slow tick otherwise.
            await asyncio.sleep(
                EXCLUSIVE_REAP_INTERVAL if STATE.llama_paused else REAP_INTERVAL)
            _reap_if_idle()

    task = asyncio.create_task(loop())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="comfy-launcher", lifespan=_lifespan)


def _comfy_responds() -> bool:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{COMFY_PORT}/system_stats", timeout=2
        ) as resp:
            return resp.status == 200
    except Exception:
        return False


def _comfy_busy() -> bool:
    """True if ComfyUI has a running or pending prompt (a job in flight).

    Guards the idle reaper: a long S2V job (many chunks) can run for minutes
    without a fresh /ensure-up, and must not be killed mid-generation.
    """
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{COMFY_PORT}/queue", timeout=2
        ) as resp:
            data = json.loads(resp.read())
        return bool(data.get("queue_running") or data.get("queue_pending"))
    except Exception:
        return False


COMFY_LOG = os.environ.get("COMFY_LOG", os.path.expanduser("~/comfy/comfyui.log"))


def _systemctl(action: str) -> bool:
    """Run `systemctl --user <action> LLAMA_UNIT`. Returns True on success.

    `stop` blocks until the unit is down (VRAM freed) before we return; `start`
    returns as soon as the unit is launched (the 27B still takes ~10-30 s to
    reload into VRAM, but nothing here needs to wait for that).
    """
    try:
        r = subprocess.run(
            ["systemctl", "--user", action, LLAMA_UNIT],
            capture_output=True, text=True, timeout=120,
        )
        if r.returncode != 0:
            print(f"[launcher] systemctl --user {action} {LLAMA_UNIT} failed: "
                  f"{r.stderr.strip()}", flush=True)
        return r.returncode == 0
    except Exception as exc:  # noqa: BLE001
        print(f"[launcher] systemctl --user {action} {LLAMA_UNIT} error: {exc}",
              flush=True)
        return False


def _llama_active() -> bool:
    try:
        r = subprocess.run(
            ["systemctl", "--user", "is-active", LLAMA_UNIT],
            capture_output=True, text=True, timeout=10,
        )
        return r.stdout.strip() == "active"
    except Exception:
        return False


def _pause_llama() -> None:
    """Free the GPU for an exclusive (image) job by stopping llama-server."""
    if STATE.llama_paused:
        return
    print("[launcher] pausing llama-server for exclusive-GPU job", flush=True)
    _systemctl("stop")
    STATE.llama_paused = True


def _resume_llama() -> None:
    """Restore llama-server after ComfyUI releases the GPU."""
    if not STATE.llama_paused:
        return
    print("[launcher] resuming llama-server", flush=True)
    _systemctl("start")
    STATE.llama_paused = False


def _start_comfy_process() -> int:
    # Log ComfyUI output to a file (not /dev/null) so OOMs and node errors are
    # diagnosable after the fact.
    log = open(COMFY_LOG, "ab")
    proc = subprocess.Popen(
        [COMFY_PY, os.path.join(COMFY_DIR, "main.py"),
         "--listen", "0.0.0.0", "--port", str(COMFY_PORT), *COMFY_EXTRA_ARGS],
        cwd=COMFY_DIR,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    return proc.pid


def _stop_comfy_process() -> None:
    if STATE.pid:
        try:
            os.killpg(os.getpgid(STATE.pid), signal.SIGTERM)
        except ProcessLookupError:
            pass


@app.post("/ensure-up")
def ensure_up(payload: dict | None = Body(default=None)) -> dict:
    STATE.last_used = time.time()
    # Image (FLUX.2) jobs pass {"exclusive_gpu": true} to claim the whole GPU;
    # free llama-server's ~26 GB before we (re)start ComfyUI. S2V omits it.
    if payload and payload.get("exclusive_gpu"):
        _pause_llama()
    # Trust the actual port check, not just STATE: if ComfyUI answers we're done
    # (and we resync STATE in case it drifted).
    if _comfy_responds():
        STATE.running = True
        return {"ready": True}
    # Not responding — (re)start it, even if STATE still thinks it's running.
    # ComfyUI may have crashed or been killed outside the launcher's control;
    # keying only off STATE.running would wedge us polling a dead server.
    with _START_LOCK:
        # Another request may have started it while we waited for the lock.
        if _comfy_responds():
            STATE.running = True
            return {"ready": True}
        STATE.pid = _start_comfy_process()
        STATE.running = True
        deadline = time.time() + READY_TIMEOUT
        while time.time() < deadline:
            if _comfy_responds():
                return {"ready": True}
            time.sleep(2)
        STATE.running = False
        return {"ready": False, "error": "ComfyUI did not become ready in time"}


@app.get("/status")
def status() -> dict:
    last = STATE.last_used
    return {
        "running": STATE.running,
        "pid": STATE.pid,
        "last_used": (
            time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(last)) if last else None
        ),
        "llama_paused": STATE.llama_paused,
    }


def _reap_if_idle(now: float | None = None) -> None:
    now = time.time() if now is None else now
    if not STATE.running:
        # ComfyUI is down. If we paused llama for a job that has since crashed
        # or the launcher restarted mid-job, restore it so the box's baseline
        # (Qwen chat) comes back. Safe: ComfyUI isn't holding the GPU.
        if STATE.llama_paused:
            _resume_llama()
        return
    # A job in flight keeps ComfyUI alive; the idle countdown restarts from the
    # moment the job finishes, not from when it was submitted.
    if _comfy_busy():
        STATE.last_used = now
        return
    # A paused (image) session releases the GPU fast; everything else keeps the
    # long S2V idle so a warm ComfyUI is reused across nearby jobs.
    idle_timeout = EXCLUSIVE_IDLE_TIMEOUT if STATE.llama_paused else IDLE_TIMEOUT
    if STATE.last_used is not None and (now - STATE.last_used) > idle_timeout:
        _stop_comfy_process()
        STATE.running = False
        STATE.pid = None
        # ComfyUI has released the GPU — bring llama-server back if we paused it.
        _resume_llama()
