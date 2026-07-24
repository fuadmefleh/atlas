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
    state = {"started": 0, "stopped": 0, "up": False}

    def fake_start():
        state["started"] += 1
        state["up"] = True
        return 4242  # fake pid

    def fake_stop():
        state["stopped"] += 1
        state["up"] = False

    monkeypatch.setattr(launcher, "_start_comfy_process", fake_start)
    monkeypatch.setattr(launcher, "_stop_comfy_process", fake_stop)
    monkeypatch.setattr(launcher, "_comfy_responds", lambda: state["up"])
    monkeypatch.setattr(launcher, "_comfy_busy", lambda: state.get("busy", False))
    launcher.STATE.reset()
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
