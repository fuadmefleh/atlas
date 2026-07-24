import importlib
import io

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    from src.web import config as web_config
    monkeypatch.setattr(web_config, "IMAGEGEN_JOBS_DIR", tmp_path / "imagegen_jobs")
    monkeypatch.setattr(web_config, "IMAGEGEN_SUBJECTS_DIR", tmp_path / "imagegen_subjects")
    monkeypatch.setenv("CHATTY_WEB_API_KEY", "testkey")
    # API_KEY is a module-level constant read once at import; patch it directly
    # too (same pattern as tests/test_s2v_router.py).
    monkeypatch.setattr(web_config, "API_KEY", "testkey")

    import skills.imagegen.imagegen_manager as m
    importlib.reload(m)
    import src.web.routers.imagegen as ig_router
    importlib.reload(ig_router)

    # Never actually call ComfyUI in tests.
    async def fake_generate(*args, **kwargs):
        return {"success": True, "url": "/api/chatty/chat-media/fake.png", "seed": 123}
    monkeypatch.setattr(ig_router._api, "generate_image", fake_generate)

    app = FastAPI()
    app.include_router(ig_router.router)
    return TestClient(app), {"headers": {"X-API-Key": "testkey"}}


def test_create_text_to_image_job(client):
    c, auth = client
    data = {"prompt": "a red fox", "resolution": "1024x1024"}
    r = c.post("/api/chatty/imagegen-jobs", data=data, **auth)
    assert r.status_code == 201, r.text
    assert r.json()["status"] in ("queued", "completed")


def test_create_job_with_reference_image(client):
    c, auth = client
    files = {"image": ("ref.png", io.BytesIO(b"imgdata"), "image/png")}
    data = {"prompt": "same character, on a beach", "resolution": "1024x1024"}
    r = c.post("/api/chatty/imagegen-jobs", files=files, data=data, **auth)
    assert r.status_code == 201, r.text


def test_create_job_requires_prompt(client):
    c, auth = client
    r = c.post("/api/chatty/imagegen-jobs", data={"prompt": "   "}, **auth)
    assert r.status_code == 400


def test_create_job_rejects_unsupported_resolution(client):
    c, auth = client
    data = {"prompt": "x", "resolution": "999x999"}
    r = c.post("/api/chatty/imagegen-jobs", data=data, **auth)
    assert r.status_code == 400


def test_subject_crud_serve_and_use(client):
    c, auth = client
    r = c.post("/api/chatty/imagegen-subjects",
               files={"image": ("a.png", io.BytesIO(b"img"), "image/png")},
               data={"name": "Alice"}, **auth)
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    assert any(s["id"] == sid for s in c.get("/api/chatty/imagegen-subjects", **auth).json())
    # subject image is served
    img = c.get(f"/api/chatty/imagegen-subjects/{sid}/image", **auth)
    assert img.status_code == 200 and img.content == b"img"
    # use subject in a job (no image upload)
    r2 = c.post("/api/chatty/imagegen-jobs",
                data={"prompt": "hi", "subject_id": sid, "resolution": "1024x1024"}, **auth)
    assert r2.status_code == 201, r2.text
    assert c.delete(f"/api/chatty/imagegen-subjects/{sid}", **auth).status_code == 200


def test_list_and_delete_job(client):
    c, auth = client
    c.post("/api/chatty/imagegen-jobs", data={"prompt": "x", "resolution": "1024x1024"}, **auth)
    jobs = c.get("/api/chatty/imagegen-jobs", **auth).json()
    assert len(jobs) == 1
    jid = jobs[0]["id"]
    assert c.delete(f"/api/chatty/imagegen-jobs/{jid}", **auth).status_code == 200
    assert c.get("/api/chatty/imagegen-jobs", **auth).json() == []


def test_get_imagegen_jobs_requires_auth(client):
    c, _auth = client
    resp = c.get("/api/chatty/imagegen-jobs")
    assert resp.status_code in (401, 403)


def test_delete_job_removes_upload_dir(client):
    from src.web import config as web_config

    c, auth = client
    files = {"image": ("r.png", io.BytesIO(b"i"), "image/png")}
    r = c.post("/api/chatty/imagegen-jobs", files=files,
               data={"prompt": "x", "resolution": "1024x1024"}, **auth)
    assert r.status_code == 201, r.text
    jid = r.json()["id"]

    upload_dir = web_config.IMAGEGEN_JOBS_DIR / "uploads" / jid
    assert upload_dir.exists()

    assert c.delete(f"/api/chatty/imagegen-jobs/{jid}", **auth).status_code == 200
    assert not upload_dir.exists()
