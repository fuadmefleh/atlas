import importlib
import io

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    from src.web import config as web_config
    monkeypatch.setattr(web_config, "S2V_JOBS_DIR", tmp_path / "s2v_jobs")
    monkeypatch.setattr(web_config, "S2V_SUBJECTS_DIR", tmp_path / "s2v_subjects")
    monkeypatch.setenv("CHATTY_WEB_API_KEY", "testkey")
    # src.web.config.API_KEY is a plain module-level constant computed once at
    # import time (`os.getenv(...)`), so the setenv above alone never reaches
    # it. Patch it directly too, same as tests/test_video_production_webapp.py
    # does for its own api_key fixture.
    monkeypatch.setattr(web_config, "API_KEY", "testkey")

    import skills.s2v.s2v_manager as m
    importlib.reload(m)
    import src.web.routers.s2v as s2v_router
    importlib.reload(s2v_router)

    # Never actually call ComfyUI in tests.
    async def fake_generate(*args, **kwargs):
        return {"success": True, "url": "/api/chatty/chat-media/fake.mp4?api_key=testkey"}
    monkeypatch.setattr(s2v_router._s2v_api, "generate_s2v", fake_generate)

    app = FastAPI()
    app.include_router(s2v_router.router)
    return TestClient(app), {"headers": {"X-API-Key": "testkey"}}


def test_create_job_with_uploaded_image(client):
    c, auth = client
    files = {
        "image": ("ref.png", io.BytesIO(b"imgdata"), "image/png"),
        "audio": ("clip.wav", io.BytesIO(b"auddata"), "audio/wav"),
    }
    data = {"prompt": "wave hello", "resolution": "480p"}
    r = c.post("/api/chatty/s2v-jobs", files=files, data=data, **auth)
    assert r.status_code == 201, r.text
    assert r.json()["status"] in ("queued", "completed")


def test_create_job_requires_image_or_subject(client):
    c, auth = client
    files = {"audio": ("clip.wav", io.BytesIO(b"auddata"), "audio/wav")}
    r = c.post("/api/chatty/s2v-jobs", files=files, data={"prompt": "x"}, **auth)
    assert r.status_code == 400


def test_subject_crud_and_use(client):
    c, auth = client
    # create subject
    r = c.post("/api/chatty/s2v-subjects",
               files={"image": ("a.png", io.BytesIO(b"img"), "image/png")},
               data={"name": "Alice"}, **auth)
    assert r.status_code == 201, r.text
    sid = r.json()["id"]
    # list
    assert any(s["id"] == sid for s in c.get("/api/chatty/s2v-subjects", **auth).json())
    # use subject in a job (no image upload)
    r2 = c.post("/api/chatty/s2v-jobs",
                files={"audio": ("clip.wav", io.BytesIO(b"aud"), "audio/wav")},
                data={"prompt": "hi", "subject_id": sid, "resolution": "480p"}, **auth)
    assert r2.status_code == 201, r2.text
    # delete subject
    assert c.delete(f"/api/chatty/s2v-subjects/{sid}", **auth).status_code == 200


def test_list_and_delete_job(client):
    c, auth = client
    c.post("/api/chatty/s2v-jobs",
           files={"image": ("r.png", io.BytesIO(b"i"), "image/png"),
                  "audio": ("c.wav", io.BytesIO(b"a"), "audio/wav")},
           data={"prompt": "x", "resolution": "480p"}, **auth)
    jobs = c.get("/api/chatty/s2v-jobs", **auth).json()
    assert len(jobs) == 1
    jid = jobs[0]["id"]
    assert c.delete(f"/api/chatty/s2v-jobs/{jid}", **auth).status_code == 200
    assert c.get("/api/chatty/s2v-jobs", **auth).json() == []


def test_create_job_rejects_unsupported_resolution(client):
    c, auth = client
    files = {
        "image": ("ref.png", io.BytesIO(b"imgdata"), "image/png"),
        "audio": ("clip.wav", io.BytesIO(b"auddata"), "audio/wav"),
    }
    data = {"prompt": "wave hello", "resolution": "999p"}
    r = c.post("/api/chatty/s2v-jobs", files=files, data=data, **auth)
    assert r.status_code == 400


def test_get_s2v_jobs_requires_auth(client):
    c, _auth = client
    resp = c.get("/api/chatty/s2v-jobs")
    assert resp.status_code in (401, 403)


def test_delete_job_removes_upload_dir(client):
    from src.web import config as web_config

    c, auth = client
    files = {
        "image": ("r.png", io.BytesIO(b"i"), "image/png"),
        "audio": ("c.wav", io.BytesIO(b"a"), "audio/wav"),
    }
    r = c.post("/api/chatty/s2v-jobs", files=files, data={"prompt": "x", "resolution": "480p"}, **auth)
    assert r.status_code == 201, r.text
    jid = r.json()["id"]

    upload_dir = web_config.S2V_JOBS_DIR / "uploads" / jid
    assert upload_dir.exists()

    assert c.delete(f"/api/chatty/s2v-jobs/{jid}", **auth).status_code == 200
    assert not upload_dir.exists()
