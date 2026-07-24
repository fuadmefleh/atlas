import importlib.util
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_spec = importlib.util.spec_from_file_location(
    "launcher", Path(__file__).parent / "launcher.py"
)
launcher = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(launcher)


@pytest.fixture
def client(monkeypatch):
    # `up` models whether ComfyUI's port actually answers: starting flips it up,
    # stopping flips it down — so ensure-up's real port-check drives the tests.
    # `llama_active` models the systemd unit; the fake _systemctl flips it so the
    # pause/resume logic is exercised without touching the real GPU or systemd.
    state = {"started": 0, "stopped": 0, "up": False,
             "llama_active": True, "llama_start": 0, "llama_stop": 0}

    def fake_start():
        state["started"] += 1
        state["up"] = True
        return 4242  # fake pid

    def fake_stop():
        state["stopped"] += 1
        state["up"] = False

    def fake_systemctl(action):
        if action == "stop":
            state["llama_stop"] += 1
            state["llama_active"] = False
        elif action == "start":
            state["llama_start"] += 1
            state["llama_active"] = True
        return True

    monkeypatch.setattr(launcher, "_start_comfy_process", fake_start)
    monkeypatch.setattr(launcher, "_stop_comfy_process", fake_stop)
    monkeypatch.setattr(launcher, "_comfy_responds", lambda: state["up"])
    monkeypatch.setattr(launcher, "_comfy_busy", lambda: state.get("busy", False))
    monkeypatch.setattr(launcher, "_systemctl", fake_systemctl)
    monkeypatch.setattr(launcher, "_llama_active", lambda: state["llama_active"])
    launcher.STATE.reset()
    launcher.STATE.llama_paused = False
    return TestClient(launcher.app), state


def test_ensure_up_starts_when_down(client):
    c, state = client
    r = c.post("/ensure-up")
    assert r.status_code == 200
    assert r.json() == {"ready": True}
    assert state["started"] == 1


def test_ensure_up_noop_when_already_running(client):
    c, state = client
    c.post("/ensure-up")
    c.post("/ensure-up")
    assert state["started"] == 1  # comfy already answering -> not restarted


def test_ensure_up_restarts_after_external_death(client):
    c, state = client
    c.post("/ensure-up")            # started once, comfy up
    state["up"] = False            # ComfyUI crashed / killed outside the launcher
    r = c.post("/ensure-up")
    assert r.json() == {"ready": True}
    assert state["started"] == 2   # self-healed: restarted despite stale STATE


def test_status_reports_running(client):
    c, _ = client
    c.post("/ensure-up")
    body = c.get("/status").json()
    assert body["running"] is True
    assert body["pid"] == 4242


def test_idle_reaper_stops_after_timeout(client, monkeypatch):
    c, state = client
    c.post("/ensure-up")
    # Force last_used far in the past, then run one reaper pass.
    launcher.STATE.last_used = 0.0
    launcher._reap_if_idle(now=launcher.IDLE_TIMEOUT + 100)
    assert state["stopped"] == 1
    assert launcher.STATE.running is False


def test_idle_reaper_skips_while_busy(client):
    c, state = client
    c.post("/ensure-up")
    state["busy"] = True           # a long job is mid-flight
    launcher.STATE.last_used = 0.0  # would otherwise be well past the timeout
    launcher._reap_if_idle(now=launcher.IDLE_TIMEOUT + 100)
    assert state["stopped"] == 0    # not killed mid-generation
    assert launcher.STATE.running is True


# ── GPU arbitration: exclusive_gpu pauses/resumes llama-server ───────────────

def test_non_exclusive_leaves_llama_up(client):
    c, state = client
    c.post("/ensure-up")            # S2V-style: no exclusive_gpu
    assert state["llama_stop"] == 0
    assert state["llama_active"] is True
    assert launcher.STATE.llama_paused is False


def test_exclusive_gpu_pauses_llama(client):
    c, state = client
    r = c.post("/ensure-up", json={"exclusive_gpu": True})
    assert r.json() == {"ready": True}
    assert state["llama_stop"] == 1
    assert state["llama_active"] is False
    assert launcher.STATE.llama_paused is True


def test_reaper_resumes_llama_after_job(client):
    c, state = client
    c.post("/ensure-up", json={"exclusive_gpu": True})
    launcher.STATE.last_used = 0.0
    launcher._reap_if_idle(now=launcher.IDLE_TIMEOUT + 100)
    assert state["stopped"] == 1     # ComfyUI stopped
    assert state["llama_start"] == 1  # llama restored
    assert state["llama_active"] is True
    assert launcher.STATE.llama_paused is False


def test_overlapping_exclusive_jobs_resume_once(client):
    c, state = client
    c.post("/ensure-up", json={"exclusive_gpu": True})  # pauses llama, starts comfy
    c.post("/ensure-up", json={"exclusive_gpu": True})  # comfy already up
    assert state["llama_stop"] == 1  # paused exactly once
    launcher.STATE.last_used = 0.0
    launcher._reap_if_idle(now=launcher.IDLE_TIMEOUT + 100)
    assert state["llama_start"] == 1  # resumed exactly once


def test_exclusive_session_reaps_fast_after_short_idle(client):
    c, state = client
    c.post("/ensure-up", json={"exclusive_gpu": True})
    # Just past the short exclusive idle, but far below the long S2V idle.
    launcher.STATE.last_used = 100.0
    launcher._reap_if_idle(now=100.0 + launcher.EXCLUSIVE_IDLE_TIMEOUT + 1)
    assert state["stopped"] == 1
    assert state["llama_start"] == 1  # Qwen restored promptly


def test_exclusive_session_not_reaped_before_short_idle(client):
    c, state = client
    c.post("/ensure-up", json={"exclusive_gpu": True})
    launcher.STATE.last_used = 100.0
    launcher._reap_if_idle(now=100.0 + launcher.EXCLUSIVE_IDLE_TIMEOUT - 1)
    assert state["stopped"] == 0     # still within the grace window
    assert state["llama_start"] == 0


def test_non_exclusive_keeps_long_idle(client):
    c, state = client
    c.post("/ensure-up")             # S2V-style, llama not paused
    # Well past the short exclusive idle but below the long S2V idle: must NOT reap.
    launcher.STATE.last_used = 100.0
    launcher._reap_if_idle(now=100.0 + launcher.EXCLUSIVE_IDLE_TIMEOUT + 50)
    assert state["stopped"] == 0
    assert launcher.STATE.running is True


def test_reaper_resumes_llama_if_comfy_died_midjob(client):
    c, state = client
    c.post("/ensure-up", json={"exclusive_gpu": True})
    # ComfyUI crashed outside the launcher; STATE still thinks it paused llama.
    state["up"] = False
    launcher.STATE.running = False
    launcher._reap_if_idle(now=launcher.IDLE_TIMEOUT + 100)
    assert state["llama_start"] == 1
    assert launcher.STATE.llama_paused is False
