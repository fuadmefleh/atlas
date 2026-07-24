import pytest

import skills.s2v.s2v_api as api


def _fake_workflow():
    return {
        "6": {"class_type": "CLIPTextEncode",
              "inputs": {"text": ""}, "_meta": {"title": "CLIP Text Encode (Positive Prompt)"}},
        "7": {"class_type": "CLIPTextEncode",
              "inputs": {"text": "bad"}, "_meta": {"title": "CLIP Text Encode (Negative Prompt)"}},
        "52": {"class_type": "LoadImage", "inputs": {"image": "old.png"}},
        "60": {"class_type": "LoadAudio", "inputs": {"audio": "old.wav"}},
        "48": {"class_type": "WanS2VSampler",
               "inputs": {"width": 512, "height": 512, "length": 77}},
    }


def test_extension_count():
    assert api.extension_count(1) == 1       # ceil(16/77)=1
    assert api.extension_count(5) == 2       # ceil(80/77)=2
    assert api.extension_count(0) == 1       # floor


def test_patch_workflow_sets_all_inputs():
    wf = api.patch_workflow(
        _fake_workflow(), image_name="ref.png", audio_name="clip.wav",
        prompt="wave hello", width=832, height=480, total_frames=154,
    )
    assert wf["52"]["inputs"]["image"] == "ref.png"
    assert wf["60"]["inputs"]["audio"] == "clip.wav"
    assert wf["6"]["inputs"]["text"] == "wave hello"       # positive only
    assert wf["7"]["inputs"]["text"] == "bad"              # negative untouched
    assert wf["48"]["inputs"]["width"] == 832
    assert wf["48"]["inputs"]["height"] == 480
    assert wf["48"]["inputs"]["length"] == 154


@pytest.mark.asyncio
async def test_generate_happy_path(monkeypatch, tmp_path):
    img = tmp_path / "a.png"; img.write_bytes(b"img")
    aud = tmp_path / "a.wav"; aud.write_bytes(b"aud")

    monkeypatch.setattr(api, "audio_seconds", lambda p: 5.0)
    monkeypatch.setattr(api, "_load_workflow", _fake_workflow)

    calls = {}

    async def fake_ensure():
        calls["ensured"] = True

    async def fake_upload(session, path):
        return path.name

    async def fake_submit(session, workflow):
        calls["submitted"] = workflow
        return "prompt-123"

    async def fake_poll(session, prompt_id):
        return {"filename": "out.mp4", "subfolder": "", "type": "output"}

    async def fake_fetch(session, fileinfo):
        return b"VIDEOBYTES"

    monkeypatch.setattr(api, "ensure_comfy_up", fake_ensure)
    monkeypatch.setattr(api, "_upload_asset", fake_upload)
    monkeypatch.setattr(api, "_submit", fake_submit)
    monkeypatch.setattr(api, "_poll", fake_poll)
    monkeypatch.setattr(api, "_fetch_output", fake_fetch)

    saved = {}
    monkeypatch.setattr(api, "_save_video", lambda data: saved.setdefault("url", "/api/chatty/chat-media/x.mp4"))

    result = await api.generate_s2v(img, aud, prompt="wave hello", resolution="480p")
    assert result["success"] is True
    assert result["url"].endswith("x.mp4")
    # positive prompt made it into the submitted workflow
    assert calls["submitted"]["6"]["inputs"]["text"] == "wave hello"


@pytest.mark.asyncio
async def test_generate_rejects_long_audio(monkeypatch, tmp_path):
    img = tmp_path / "a.png"; img.write_bytes(b"img")
    aud = tmp_path / "a.wav"; aud.write_bytes(b"aud")
    monkeypatch.setattr(api, "audio_seconds", lambda p: 9999.0)

    async def fake_ensure():
        pass
    monkeypatch.setattr(api, "ensure_comfy_up", fake_ensure)

    result = await api.generate_s2v(img, aud, prompt="x", resolution="480p")
    assert result["success"] is False
    assert "too long" in result["error"].lower()


@pytest.mark.asyncio
async def test_generate_reports_launcher_failure(monkeypatch, tmp_path):
    img = tmp_path / "a.png"; img.write_bytes(b"img")
    aud = tmp_path / "a.wav"; aud.write_bytes(b"aud")

    monkeypatch.setattr(api, "audio_seconds", lambda p: 5.0)

    async def boom():
        raise RuntimeError("launcher unreachable")
    monkeypatch.setattr(api, "ensure_comfy_up", boom)

    result = await api.generate_s2v(img, aud, prompt="x", resolution="480p")
    assert result["success"] is False
    assert "launcher unreachable" in result["error"]


def test_save_video_returns_bare_path(monkeypatch, tmp_path):
    monkeypatch.setattr(api, "_chat_uploads_dir", lambda: tmp_path)

    url = api._save_video(b"data")

    assert url.startswith("/api/chatty/chat-media/")
    assert url.endswith(".mp4")
    assert "?api_key=" not in url
