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


def test_identify_fail_soft(monkeypatch):
    monkeypatch.setattr(faces, "available", lambda: False)
    assert run(faces.identify(b"x")) == (None, 1.0)
