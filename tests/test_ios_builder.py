import asyncio
import json

from skills.ios_builder import mac_client as mac
from skills.ios_builder import tools


def run(coro):
    # Private loop: asyncio.run() would clear the thread's current loop, which
    # breaks later tests that still call asyncio.get_event_loop().
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_scheme_and_bundle_id():
    assert mac.scheme_for("Habit tracker 2!") == "HabitTracker2"
    assert mac.scheme_for("3D viewer") == "App3DViewer"
    assert mac.bundle_id_for("HabitTracker") == "com.fuadmefleh.habittracker"


def test_find_app_matches_dir_scheme_or_name():
    apps = [{"dir": "AtlasSandbox", "scheme": "AtlasSandbox", "name": "Atlas Sandbox"}]
    assert mac.find_app(apps, "atlas sandbox") is apps[0]
    assert mac.find_app(apps, "AtlasSandbox") is apps[0]
    assert mac.find_app(apps, "Other") is None


def test_start_job_sends_password_on_stdin_not_argv(monkeypatch):
    seen = {}

    async def fake_ssh(cmd, stdin=None, timeout=60):
        seen.update(cmd=cmd, stdin=stdin)
        return 0, "started\n", ""

    monkeypatch.setenv("MAC_MINI_PASSWORD", "s3cret")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setenv("WEB_USER_ID", "42")
    monkeypatch.setattr(mac, "ssh", fake_ssh)
    job_id = run(mac.start_job("build", "HabitTracker", "make it blue", "Habit's App", "com.fuadmefleh.habittracker"))
    assert job_id.endswith("-HabitTracker")
    assert "s3cret" not in seen["cmd"] and "tok" not in seen["cmd"]
    assert seen["stdin"] == "s3cret\ntok\n42\nmake it blue"
    assert "'Habit'\"'\"'s App'" in seen["cmd"]  # display name shell-quoted


def _fake_ctl(responses):
    async def ctl(*args):
        return responses[args[0]]
    return ctl


def test_build_new_app_returns_record_instructions(monkeypatch):
    monkeypatch.setattr(mac, "ctl", _fake_ctl({"running": None, "apps": []}))
    started = {}

    async def fake_start(mode, app_dir, request="", display_name="", bundle_id=""):
        started.update(mode=mode, app_dir=app_dir, display_name=display_name, bundle_id=bundle_id)
        return "job1"

    monkeypatch.setattr(mac, "start_job", fake_start)
    out = json.loads(run(tools.IosBuildAppTool().execute(app_name="Water Log", request="track water")))
    assert out["success"] and out["new_app"]
    assert started == {"mode": "build", "app_dir": "WaterLog", "display_name": "Water Log",
                       "bundle_id": "com.fuadmefleh.waterlog"}
    assert out["app_store_connect_record"]["bundle_id"] == "com.fuadmefleh.waterlog"


def test_build_refuses_while_another_job_runs(monkeypatch):
    monkeypatch.setattr(mac, "ctl", _fake_ctl({"running": {"job_id": "j0", "app": "X", "message": "coding"}}))
    out = json.loads(run(tools.IosBuildAppTool().execute(app_name="Y", request="z")))
    assert not out["success"] and out["running_job"] == "j0"


def test_status_adds_record_details_when_needed(monkeypatch):
    app = {"dir": "WaterLog", "scheme": "WaterLog", "name": "Water Log", "bundle_id": "com.fuadmefleh.waterlog"}
    monkeypatch.setattr(mac, "ctl", _fake_ctl({
        "status": {"job_id": "j1", "app": "WaterLog", "state": "needs_app_record"},
        "apps": [app],
    }))
    out = json.loads(run(tools.IosJobStatusTool().execute()))
    assert out["app_store_connect_record"]["sku"] == "waterlog"
    assert "ios_ship_app" in out["next_step"]
