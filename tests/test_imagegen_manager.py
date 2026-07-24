import importlib

import pytest


@pytest.fixture
def mgr(tmp_path, monkeypatch):
    from src.web import config as web_config
    monkeypatch.setattr(web_config, "IMAGEGEN_JOBS_DIR", tmp_path / "imagegen_jobs")
    monkeypatch.setattr(web_config, "IMAGEGEN_SUBJECTS_DIR", tmp_path / "imagegen_subjects")
    import skills.imagegen.imagegen_manager as m
    importlib.reload(m)
    return m


def test_create_and_get_job(mgr):
    job = mgr.create_job(prompt="a red fox", resolution="1024x1024", seed=7)
    assert job["status"] == "queued"
    assert job["resolution"] == "1024x1024"
    assert job["seed"] == 7
    assert job["url"] is None
    fetched = mgr.get_job(job["id"])
    assert fetched["prompt"] == "a red fox"


def test_update_job(mgr):
    job = mgr.create_job(prompt="x", resolution="1024x1024")
    updated = mgr.update_job(job["id"], status="completed", url="/api/chatty/chat-media/a.png")
    assert updated["status"] == "completed"
    assert updated["url"].endswith("a.png")


def test_list_jobs_recent_first(mgr):
    a = mgr.create_job(prompt="a", resolution="1024x1024")
    b = mgr.create_job(prompt="b", resolution="1024x1024")
    ids = [j["id"] for j in mgr.list_jobs()]
    assert ids[0] == b["id"] and ids[1] == a["id"]


def test_delete_job(mgr):
    job = mgr.create_job(prompt="x", resolution="1024x1024")
    assert mgr.delete_job(job["id"]) is True
    assert mgr.get_job(job["id"]) is None
    assert mgr.delete_job("nope") is False


def test_create_and_list_subject(mgr):
    subj = mgr.create_subject(name="Alice", image_bytes=b"\x89PNG_fake", ext="png")
    assert subj["name"] == "Alice"
    assert subj["image_filename"].endswith(".png")
    assert [s["id"] for s in mgr.list_subjects()] == [subj["id"]]


def test_subject_image_path_and_delete(mgr):
    subj = mgr.create_subject(name="Bob", image_bytes=b"data", ext="jpg")
    p = mgr.subject_image_path(subj["id"])
    assert p.exists() and p.read_bytes() == b"data"
    assert mgr.delete_subject(subj["id"]) is True
    assert mgr.get_subject(subj["id"]) is None
    assert not p.exists()
    assert mgr.subject_image_path("missing") is None
