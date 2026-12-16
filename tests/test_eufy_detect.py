"""Atlas-side detection: classify/scene parsing, watch helpers, battery filter."""
import asyncio
from io import BytesIO

from PIL import Image

from src.managers import eufy


def _solid_jpeg(color) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (80, 80), color).save(buf, format="JPEG")
    return buf.getvalue()


FIXTURE_BLACK = _solid_jpeg((0, 0, 0))
FIXTURE_WHITE = _solid_jpeg((255, 255, 255))


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ── Task 1: vision classify + scene description ───────────────────────────────

def test_parse_classification_json():
    assert eufy.parse_classification(
        '{"label":"PERSON","detail":"A person walks up."}') == ("PERSON", "A person walks up.")


def test_parse_classification_loose_text():
    # no JSON, keyword fallback picks the label, detail is the trimmed text
    lbl, detail = eufy.parse_classification("There is a vehicle in the driveway.")
    assert lbl == "VEHICLE" and "driveway" in detail


def test_parse_classification_empty_defaults_none():
    assert eufy.parse_classification("")[0] == "NONE"
    assert eufy.parse_classification("nothing notable here")[0] == "NONE"


# ── Task 2: pure watch helpers ────────────────────────────────────────────────

def test_watch_targets_defaults_to_wired():
    cams = {"A": {"battery": 90}, "B": {"battery": None}}
    assert eufy.watch_targets(cams, None) == ["B"]
    assert eufy.watch_targets(cams, ["A"]) == ["A"]


def test_frame_diff_first_frame_and_change():
    a = eufy._gray_small(FIXTURE_BLACK)
    b = eufy._gray_small(FIXTURE_WHITE)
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
    assert t.offer("PERSON", 101.0) is True       # confirmed
    assert t.offer("PERSON", 102.0) is False      # within cooldown


# ── Task 3: continuous watch loop ─────────────────────────────────────────────

import pytest  # noqa: E402


@pytest.fixture
def eufy_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(eufy, "DATA_DIR", tmp_path)
    monkeypatch.setattr(eufy, "SNAP_DIR", tmp_path / "snapshots")
    monkeypatch.setattr(eufy, "CLIP_DIR", tmp_path / "clips")


def test_watch_loop_confirms_before_alert(eufy_tmp, monkeypatch):
    async def main():
        client = eufy.EufyClient()
        client.cameras = {"T1": {"name": "Doorbell", "battery": None}}
        frames = [FIXTURE_BLACK, FIXTURE_WHITE, FIXTURE_BLACK, FIXTURE_WHITE]

        async def fake_source(sn):
            for f in frames:
                yield f
        monkeypatch.setattr(client, "_frame_source", fake_source)

        async def fake_classify(jpeg, name=""):
            return ("PERSON", "A person at the door.")
        monkeypatch.setattr(client, "classify_image", fake_classify)

        async def fake_clip(sn, *a, **k):
            return None
        monkeypatch.setattr(client, "record_clip", fake_clip)

        captions = []

        async def fake_notify(path, caption):
            captions.append(caption)
        monkeypatch.setattr(eufy, "notify_photo", fake_notify)

        ticks = iter([2, 4, 6, 8, 10, 12])
        monkeypatch.setattr(eufy, "_now", lambda: next(ticks))

        await client._watch_once("T1")
        # 4 frames, classified PERSON each; confirmed on the 2nd, cooldown mutes the rest.
        assert len(captions) == 1
        assert "person" in captions[0].lower() and "A person at the door." in captions[0]
    run(main())


# ── Task 4: battery-cam smart filter + who column ─────────────────────────────

def test_who_column_roundtrip(eufy_tmp):
    eufy.record_event("S", "Side", "Person", who="Fuad", ts=1)
    assert eufy.recent_events()[0]["who"] == "Fuad"


def test_decide_alert_trusts_eufy_person():
    assert eufy._decide_alert("Person", [])[0] is True


def test_decide_alert_ambiguous_motion_needs_vision():
    assert eufy._decide_alert("Motion", [("NONE", "")])[0] is False
    ok, kind, detail = eufy._decide_alert("Motion", [("PERSON", "p"), ("PERSON", "p")])
    assert ok is True and kind == "Person"


def test_decide_alert_pet_never_alerts():
    assert eufy._decide_alert("Pet", [("PERSON", "p"), ("PERSON", "p")])[0] is False


# ── Task 6: face recognition in the person alert path ─────────────────────────

def _person_detection_harness(client, monkeypatch, identify_result):
    client.cameras = {"T1": {"name": "Doorbell"}}

    async def fake_capture(sn, secs):
        return b"rawh264"
    monkeypatch.setattr(client, "_capture", fake_capture)
    monkeypatch.setattr(eufy, "_frames_from_h264", lambda raw, count=3: [b"f1", b"f2", b"f3"])

    async def fake_classify(jpeg, name=""):
        return ("PERSON", "At the door.")
    monkeypatch.setattr(client, "classify_image", fake_classify)

    from src.managers import faces

    async def fake_identify(jpeg):
        return identify_result
    monkeypatch.setattr(faces, "identify", fake_identify)

    caps = []

    async def fake_notify(path, caption):
        caps.append(caption)
    monkeypatch.setattr(eufy, "notify_photo", fake_notify)
    return caps


def test_on_detection_names_known_person(eufy_tmp, monkeypatch):
    async def main():
        client = eufy.EufyClient()
        caps = _person_detection_harness(client, monkeypatch, ("Fuad", 0.3))
        await client._on_detection("T1", "Motion")
        assert caps and "Fuad" in caps[0]
        assert eufy.recent_events()[0]["who"] == "Fuad"
    run(main())


def test_on_detection_flags_unknown_person(eufy_tmp, monkeypatch):
    async def main():
        client = eufy.EufyClient()
        caps = _person_detection_harness(client, monkeypatch, (None, 0.9))
        await client._on_detection("T1", "Motion")
        assert caps and "Unknown person" in caps[0]
        assert eufy.recent_events()[0]["who"] == ""
    run(main())


# ── Review fixes: event-loop offload, ffmpeg reaping, scene detail on direct labels

def test_on_detection_offloads_ffmpeg(eufy_tmp, monkeypatch):
    import threading

    async def main():
        client = eufy.EufyClient()
        client.cameras = {"T1": {"name": "Doorbell"}}

        async def fake_capture(sn, secs):
            return b"raw"
        monkeypatch.setattr(client, "_capture", fake_capture)

        threads = []

        def spy_frames(raw, count=3):
            threads.append(threading.current_thread())
            return [b"f1", b"f2", b"f3"]
        monkeypatch.setattr(eufy, "_frames_from_h264", spy_frames)

        async def fake_classify(j, name=""):
            return ("PERSON", "scene")
        monkeypatch.setattr(client, "classify_image", fake_classify)

        from src.managers import faces

        async def fake_id(j):
            return (None, 1.0)
        monkeypatch.setattr(faces, "identify", fake_id)

        async def fake_notify(p, c):
            pass
        monkeypatch.setattr(eufy, "notify_photo", fake_notify)

        await client._on_detection("T1", "Motion")
        # ffmpeg decoding must run off the event-loop thread.
        assert threads and all(t is not threading.main_thread() for t in threads)
    run(main())


def test_frame_source_reaps_ffmpeg(monkeypatch):
    async def main():
        client = eufy.EufyClient()
        client.cameras = {"T1": {"name": "Doorbell"}}

        async def fake_command(command, **kw):
            return {"success": True, "result": {}}
        monkeypatch.setattr(client, "command", fake_command)

        state = {}

        class FakeStdin:
            def write(self, b):
                pass

            async def drain(self):
                pass

        class FakeStdout:
            async def read(self, n):
                return b""

        class FakeProc:
            def __init__(self):
                self.stdin, self.stdout = FakeStdin(), FakeStdout()
                self.waited = False

            def kill(self):
                pass

            async def wait(self):
                self.waited = True
                return 0

        async def fake_exec(*a, **k):
            state["proc"] = FakeProc()
            return state["proc"]
        monkeypatch.setattr(eufy.asyncio, "create_subprocess_exec", fake_exec)

        async for _ in client._frame_source("T1"):
            pass
        assert state["proc"].waited is True   # ffmpeg child reaped, not just killed
    run(main())


def test_direct_person_label_gets_scene_detail(eufy_tmp, monkeypatch):
    async def main():
        client = eufy.EufyClient()
        client.cameras = {"T1": {"name": "Doorbell"}}

        async def fake_capture(sn, secs):
            return b"raw"
        monkeypatch.setattr(client, "_capture", fake_capture)
        monkeypatch.setattr(eufy, "_frames_from_h264", lambda raw, count=3: [b"f1"])

        async def fake_classify(j, name=""):
            return ("PERSON", "A person is at the door.")
        monkeypatch.setattr(client, "classify_image", fake_classify)

        from src.managers import faces

        async def fake_id(j):
            return ("Fuad", 0.3)
        monkeypatch.setattr(faces, "identify", fake_id)

        caps = []

        async def fake_notify(p, c):
            caps.append(c)
        monkeypatch.setattr(eufy, "notify_photo", fake_notify)

        await client._on_detection("T1", "Person")   # direct eufy label, no ambiguous frames
        assert caps and "A person is at the door." in caps[0] and "Fuad" in caps[0]
    run(main())


# ── per-detection snapshot archive (Task 3) ──────────────────────────────────

def test_prune_snapshots_keeps_newest(eufy_tmp):
    import os
    eufy.SNAP_DIR.mkdir(parents=True, exist_ok=True)
    (eufy.SNAP_DIR / "T1.jpg").write_bytes(b"live")        # live snapshot: must survive
    (eufy.SNAP_DIR / "T2-1.jpg").write_bytes(b"other-cam") # other camera: must survive
    for i in range(5):
        p = eufy.SNAP_DIR / f"T1-{i}.jpg"
        p.write_bytes(b"x")
        os.utime(p, (i, i))
    eufy._prune_snapshots("T1", keep=2)
    names = sorted(f.name for f in eufy.SNAP_DIR.iterdir())
    assert "T1.jpg" in names and "T2-1.jpg" in names
    assert sorted(n for n in names if n.startswith("T1-")) == ["T1-3.jpg", "T1-4.jpg"]


def test_archive_snapshot_copies_and_returns_name(eufy_tmp):
    eufy.SNAP_DIR.mkdir(parents=True, exist_ok=True)
    live = eufy.SNAP_DIR / "T1.jpg"
    live.write_bytes(b"frame")
    name = eufy._archive_snapshot("T1", live)
    assert name and name.startswith("T1-") and name.endswith(".jpg")
    assert (eufy.SNAP_DIR / name).read_bytes() == b"frame"
    assert eufy._archive_snapshot("T1", None) is None
