"""Local face gallery + matcher (the pure + filesystem parts; no dlib needed)."""
import asyncio

import numpy as np
import pytest

from src.managers import faces


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.fixture
def tmp_faces(tmp_path, monkeypatch):
    monkeypatch.setattr(faces, "FACES_DIR", tmp_path / "faces")


def test_safe_person_sanitizes_and_rejects():
    assert faces._safe_person(" Fu/ad ") == "Fuad"
    assert "/" not in faces._safe_person("../etc") and ".." not in faces._safe_person("../etc")
    with pytest.raises(ValueError):
        faces._safe_person("///")   # nothing left after stripping


def test_best_match_within_and_outside_tolerance():
    known = [np.zeros(128)]
    names = ["Fuad"]
    assert faces._best_match(known, names, np.zeros(128), 0.5)[0] == "Fuad"
    assert faces._best_match(known, names, np.ones(128), 0.5)[0] is None


def test_list_and_delete_people(tmp_faces):
    (faces.FACES_DIR / "Fuad").mkdir(parents=True)
    (faces.FACES_DIR / "Fuad" / "a.jpg").write_bytes(b"x")
    assert faces.list_people() == [{"name": "Fuad", "photos": ["a.jpg"], "count": 1}]
    faces.delete_person("Fuad")
    assert faces.list_people() == []


def test_rename_person_moves_folder(tmp_faces):
    (faces.FACES_DIR / "Fuad").mkdir(parents=True)
    (faces.FACES_DIR / "Fuad" / "a.jpg").write_bytes(b"x")
    assert faces.rename_person("Fuad", "Fuad M")["ok"] is True
    assert [p["name"] for p in faces.list_people()] == ["Fuad M"]
    assert (faces.FACES_DIR / "Fuad M" / "a.jpg").read_bytes() == b"x"


def test_rename_person_to_existing_errors(tmp_faces):
    for n in ("A", "B"):
        (faces.FACES_DIR / n).mkdir(parents=True)
    assert faces.rename_person("A", "B")["ok"] is False
    assert sorted(p["name"] for p in faces.list_people()) == ["A", "B"]


def test_rename_person_empty_name_errors(tmp_faces):
    (faces.FACES_DIR / "A").mkdir(parents=True)
    assert faces.rename_person("A", "///")["ok"] is False


def test_identify_fail_soft(monkeypatch):
    monkeypatch.setattr(faces, "available", lambda: False)
    assert run(faces.identify(b"x")) == (None, 1.0)


# ── crop-to-face on promote (Task 1) ─────────────────────────────────────────

def _solid_jpeg(color=(123, 123, 123), w=200, h=200) -> bytes:
    from io import BytesIO
    from PIL import Image
    buf = BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="JPEG")
    return buf.getvalue()


def test_largest_face_picks_biggest():
    small = (0, 10, 10, 0)       # (top, right, bottom, left) → 10x10
    big = (0, 100, 100, 0)       # 100x100
    assert faces._largest_face([small, big]) == big
    assert faces._largest_face([big, small]) == big


def test_crop_to_box_clamps_to_bounds():
    from io import BytesIO
    from PIL import Image
    jpeg = _solid_jpeg((10, 20, 30), 200, 200)
    out = faces._crop_to_box(jpeg, (0, 400, 400, -50), 0.5)  # box exceeds image
    w, h = Image.open(BytesIO(out)).size
    assert 0 < w <= 200 and 0 < h <= 200


def test_crop_to_box_expands_by_margin():
    from io import BytesIO
    from PIL import Image
    jpeg = _solid_jpeg((10, 20, 30), 200, 200)
    # a 40x40 face centered; margin 0.5 → +20px each side → ~80x80, clamped
    out = faces._crop_to_box(jpeg, (80, 120, 120, 80), 0.5)
    w, h = Image.open(BytesIO(out)).size
    assert w > 40 and h > 40


def test_add_photo_crop_saves_crop(tmp_faces, monkeypatch):
    import face_recognition
    monkeypatch.setattr(faces, "available", lambda: True)
    monkeypatch.setattr(face_recognition, "load_image_file", lambda x: "IMG")
    monkeypatch.setattr(face_recognition, "face_locations", lambda img: [(0, 50, 50, 0)])
    monkeypatch.setattr(faces, "_crop_to_box", lambda jpeg, box, margin: b"CROPPED")
    monkeypatch.setattr(faces, "_rebuild_cache", lambda: None)
    r = faces.add_photo("Fuad", b"orig", crop=True)
    assert r["ok"] is True
    saved = list((faces.FACES_DIR / "Fuad").iterdir())
    assert len(saved) == 1 and saved[0].read_bytes() == b"CROPPED"


def test_add_photo_crop_no_face_errors(tmp_faces, monkeypatch):
    import face_recognition
    monkeypatch.setattr(faces, "available", lambda: True)
    monkeypatch.setattr(face_recognition, "load_image_file", lambda x: "IMG")
    monkeypatch.setattr(face_recognition, "face_locations", lambda img: [])
    r = faces.add_photo("Fuad", b"x", crop=True)
    assert r["ok"] is False and r["faces"] == 0


def test_add_photo_no_crop_still_requires_one_face(tmp_faces, monkeypatch):
    import face_recognition
    monkeypatch.setattr(faces, "available", lambda: True)
    monkeypatch.setattr(face_recognition, "load_image_file", lambda x: "IMG")
    monkeypatch.setattr(face_recognition, "face_locations", lambda img: [(0, 1, 1, 0), (2, 3, 3, 2)])
    r = faces.add_photo("Fuad", b"x")   # crop defaults False
    assert r["ok"] is False and r["faces"] == 2
