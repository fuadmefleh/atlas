"""eufy camera manager: event routing, registry, capture, and the DB."""
import asyncio

import pytest

from src.managers import eufy


@pytest.fixture(autouse=True)
def eufy_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(eufy, "DATA_DIR", tmp_path)
    monkeypatch.setattr(eufy, "SNAP_DIR", tmp_path / "snapshots")
    monkeypatch.setattr(eufy, "CLIP_DIR", tmp_path / "clips")


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_events_db_roundtrip():
    eufy.record_event("SN1", "Backyard", "Motion", snapshot="SN1.jpg", clip="c.mp4", ts=100)
    eufy.record_event("SN2", "Doorbell", "Person", ts=200)
    rows = eufy.recent_events()
    assert [r["kind"] for r in rows] == ["Person", "Motion"]       # newest first
    assert eufy.recent_events(serial="SN1")[0]["clip"] == "c.mp4"


def test_build_registry_from_properties():
    client = eufy.EufyClient()
    props = {
        "T1": {"name": "Backyard", "model": "T8113-Z", "stationSerialNumber": "H1",
               "battery": 98, "chargingStatus": 1, "wifiRssi": -39, "enabled": True, "motionDetection": False},
        "T2": {"name": "Doorbell", "model": "T8200", "stationSerialNumber": "H2",
               "battery": None, "enabled": True, "motionDetection": True},
    }

    async def fake_command(command, **kw):
        return {"result": {"properties": props[kw["serialNumber"]]}}
    client.command = fake_command
    run(client._build_registry({"devices": ["T1", "T2"]}))
    assert client.cameras["T1"]["battery"] == 98
    assert client.cameras["T1"]["motion_detection"] is False
    assert client.cameras["T2"]["battery"] is None
    names = [c["name"] for c in client.list_cameras()]
    assert names == ["Backyard", "Doorbell"]                        # sorted by name


def test_property_change_updates_registry():
    client = eufy.EufyClient()
    client.cameras = {"T1": {"name": "Side", "battery": 50}}
    client._on_event({"source": "device", "event": "property changed",
                      "serialNumber": "T1", "name": "battery", "value": 42})
    assert client.cameras["T1"]["battery"] == 42


def test_video_data_only_reaches_a_registered_sink():
    client = eufy.EufyClient()
    q: asyncio.Queue = asyncio.Queue()
    client._sinks["T1"] = [q]
    client._on_event({"source": "device", "event": "livestream video data",
                      "serialNumber": "T1", "buffer": {"data": list(b"xyz")}})
    # Different camera, no sink: dropped, not an error.
    client._on_event({"source": "device", "event": "livestream video data",
                      "serialNumber": "T2", "buffer": {"data": list(b"zzz")}})
    assert q.get_nowait() == b"xyz" and q.empty()


def test_detection_debounced_and_dispatched(monkeypatch):
    async def main():
        client = eufy.EufyClient()
        client.cameras = {"T1": {"name": "Side"}}
        fired = []

        async def fake_detection(sn, label):
            fired.append((sn, label))
        monkeypatch.setattr(client, "_on_detection", fake_detection)

        ev = {"source": "device", "event": "motion detected", "serialNumber": "T1", "state": True}
        client._on_event(ev)
        client._on_event(ev)          # within debounce window: ignored
        await asyncio.sleep(0.02)     # let the created task run
        assert fired == [("T1", "Motion")]
        # state False never alerts
        client._last_motion.clear()
        client._on_event({**ev, "state": False})
        await asyncio.sleep(0.02)
        assert len(fired) == 1
    run(main())


def test_capture_collects_streamed_video_then_stops():
    async def main():
        client = eufy.EufyClient()
        client.cameras = {"T1": {"name": "Side"}}
        commands = []

        async def fake_command(command, **kw):
            commands.append(command)
            return {"success": True, "result": {}}
        client.command = fake_command

        async def feed():
            await asyncio.sleep(0.02)
            for part in (b"aaa", b"bbb", b"ccc"):
                client._on_event({"source": "device", "event": "livestream video data",
                                  "serialNumber": "T1", "buffer": {"data": list(part)}})
                await asyncio.sleep(0.01)

        raw, _ = await asyncio.gather(client._capture("T1", record_seconds=0.08), feed())
        assert raw.startswith(b"aaa") and b"bbb" in raw
        assert commands[0] == "device.start_livestream"
        assert "device.stop_livestream" in commands          # released afterwards
        assert client._sinks["T1"] == []                     # sink cleaned up
    run(main())


def test_capture_keeps_stream_during_live(monkeypatch):
    async def main():
        client = eufy.EufyClient()
        import time as _t
        client.cameras = {"T1": {"name": "Side"}}
        client._live_until["T1"] = _t.time() + 1000  # pretend a browser is watching
        commands = []

        async def fake_command(command, **kw):
            commands.append(command)
            return {"success": True, "result": {}}
        client.command = fake_command

        async def feed():
            await asyncio.sleep(0.02)
            client._on_event({"source": "device", "event": "livestream video data",
                              "serialNumber": "T1", "buffer": {"data": list(b"aaa")}})

        await asyncio.gather(client._capture("T1", record_seconds=0.05), feed())
        assert "device.stop_livestream" not in commands      # live hold keeps it awake
    run(main())


def test_capture_unknown_camera_raises():
    client = eufy.EufyClient()
    with pytest.raises(eufy.EufyError):
        run(client._capture("nope", 0.01))
