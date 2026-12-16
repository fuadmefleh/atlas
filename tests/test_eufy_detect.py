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
