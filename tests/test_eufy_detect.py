"""Atlas-side detection: classify/scene parsing, watch helpers, battery filter."""
import asyncio

from src.managers import eufy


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
