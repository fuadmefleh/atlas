"""Face-enrollment endpoints on the cameras router."""
import importlib
import io

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    from src.web import config as web_config
    monkeypatch.setenv("CHATTY_WEB_API_KEY", "testkey")
    monkeypatch.setattr(web_config, "API_KEY", "testkey")

    from src.managers import faces
    import src.web.routers.cameras as cam_router
    importlib.reload(cam_router)
    monkeypatch.setattr(faces, "FACES_DIR", tmp_path / "faces")

    app = FastAPI()
    app.include_router(cam_router.router)
    return TestClient(app), {"headers": {"X-API-Key": "testkey"}}, faces


def test_list_people_shape(client, monkeypatch):
    c, auth, faces = client
    monkeypatch.setattr(faces, "list_people", lambda: [{"name": "Fuad", "photos": ["a.jpg"], "count": 1}])
    monkeypatch.setattr(faces, "available", lambda: True)
    r = c.get("/api/chatty/cameras/people", **auth)
    assert r.status_code == 200, r.text
    assert r.json() == {"people": [{"name": "Fuad", "photos": ["a.jpg"], "count": 1}], "available": True}


def test_add_person_photo_calls_faces(client, monkeypatch):
    c, auth, faces = client
    calls = {}

    def fake_add(name, data):
        calls["name"] = name
        calls["len"] = len(data)
        return {"ok": True, "faces": 1}
    monkeypatch.setattr(faces, "add_photo", fake_add)
    files = {"file": ("f.jpg", io.BytesIO(b"imgbytes"), "image/jpeg")}
    r = c.post("/api/chatty/cameras/people/Fuad", files=files, **auth)
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert calls == {"name": "Fuad", "len": 8}


def test_rename_endpoint_calls_through(client, monkeypatch):
    c, auth, faces = client
    seen = {}
    monkeypatch.setattr(faces, "rename_person",
                        lambda o, n: seen.update(old=o, new=n) or {"ok": True})
    r = c.post("/api/chatty/cameras/people/Fuad/rename", json={"new_name": "Fuad M"}, **auth)
    assert r.status_code == 200, r.text
    assert seen == {"old": "Fuad", "new": "Fuad M"}


def test_rename_endpoint_error_400(client, monkeypatch):
    c, auth, faces = client
    monkeypatch.setattr(faces, "rename_person",
                        lambda o, n: {"ok": False, "error": "name already exists"})
    r = c.post("/api/chatty/cameras/people/A/rename", json={"new_name": "B"}, **auth)
    assert r.status_code == 400
    assert "already exists" in r.json()["detail"]


def test_add_person_photo_bad_image_400(client, monkeypatch):
    c, auth, faces = client
    monkeypatch.setattr(faces, "add_photo",
                        lambda name, data: {"ok": False, "faces": 0, "error": "need exactly one face"})
    files = {"file": ("f.jpg", io.BytesIO(b"x"), "image/jpeg")}
    r = c.post("/api/chatty/cameras/people/Fuad", files=files, **auth)
    assert r.status_code == 400
    assert "one face" in r.json()["detail"]


def test_delete_person_calls_faces(client, monkeypatch):
    c, auth, faces = client
    deleted = []
    monkeypatch.setattr(faces, "delete_person", lambda name: deleted.append(name))
    r = c.delete("/api/chatty/cameras/people/Fuad", **auth)
    assert r.status_code == 200 and deleted == ["Fuad"]


def test_media_face_bad_filename_400(client):
    c, auth, _ = client
    r = c.get("/api/chatty/cameras/media/face/Fuad/bad%20name.jpg", **auth)
    assert r.status_code == 400


def test_people_requires_auth(client):
    c, _, _ = client
    assert c.get("/api/chatty/cameras/people").status_code in (401, 403)


def test_clip_served_inline_not_as_download(client, monkeypatch, tmp_path):
    c, auth, _ = client
    from src.managers import eufy
    monkeypatch.setattr(eufy, "CLIP_DIR", tmp_path / "clips")
    eufy.CLIP_DIR.mkdir(parents=True)
    (eufy.CLIP_DIR / "T1-123.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")
    r = c.get("/api/chatty/cameras/media/clip/T1-123.mp4", **auth)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("video/mp4")
    # Must play in-page, not trigger a download.
    assert "attachment" not in r.headers.get("content-disposition", "")
