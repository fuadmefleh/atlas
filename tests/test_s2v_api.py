import pytest

import skills.s2v.s2v_api as api


def _fake_workflow():
    # Mirrors the real captured graph: the WanSoundImageToVideo node has literal
    # width/height but its `length` is a LINK to a shared Chunk-Length primitive.
    return {
        "6": {"class_type": "CLIPTextEncode",
              "inputs": {"text": ""}, "_meta": {"title": "CLIP Text Encode (Positive Prompt)"}},
        "7": {"class_type": "CLIPTextEncode",
              "inputs": {"text": "bad"}, "_meta": {"title": "CLIP Text Encode (Negative Prompt)"}},
        "52": {"class_type": "LoadImage", "inputs": {"image": "old.png"}},
        "60": {"class_type": "LoadAudio", "inputs": {"audio": "old.wav"}},
        "93": {"class_type": "WanSoundImageToVideo",
               "inputs": {"width": 640, "height": 640, "length": ["104", 0]}},
    }


def test_patch_workflow_sets_inputs_and_preserves_length_link():
    wf = api.patch_workflow(
        _fake_workflow(), image_name="ref.png", audio_name="clip.wav",
        prompt="wave hello", width=832, height=480,
    )
    assert wf["52"]["inputs"]["image"] == "ref.png"
    assert wf["60"]["inputs"]["audio"] == "clip.wav"
    assert wf["6"]["inputs"]["text"] == "wave hello"       # positive only
    assert wf["7"]["inputs"]["text"] == "bad"              # negative untouched
    assert wf["93"]["inputs"]["width"] == 832
    assert wf["93"]["inputs"]["height"] == 480
    # The length LINK must be left intact (clobbering it with an int breaks the graph).
    assert wf["93"]["inputs"]["length"] == ["104", 0]


def _chained_workflow():
    # Minimal stand-in for the real graph's chunk chain + final assembly.
    return {
        "3": {"class_type": "KSampler", "inputs": {"seed": 20}},
        "94": {"class_type": "LatentCut", "inputs": {"samples": ["85:182", 0]}},
        "95": {"class_type": "LatentConcat",
               "inputs": {"samples1": ["94", 0], "samples2": ["85:182", 0]}},
        "79:76": {"class_type": "WanSoundImageToVideoExtend", "inputs": {}},
        "79:77": {"class_type": "KSampler", "inputs": {}},
        "85:184": {"class_type": "WanSoundImageToVideoExtend", "inputs": {}},
    }


def test_chunk_count():
    assert api.chunk_count(1) == 1        # ceil(16/77)
    assert api.chunk_count(5) == 2        # ceil(80/77)
    assert api.chunk_count(42) == 9       # ceil(672/77)


def test_set_chunk_count_single_chunk_drops_extends():
    wf = api.set_chunk_count(_chained_workflow(), 1)
    # All subgraph extend nodes removed; only chunk-0 KSampler remains for latents.
    assert not any(":" in k for k in wf)
    # Final assembly points back at the chunk-0 sampled latent.
    assert wf["94"]["inputs"]["samples"] == ["3", 0]
    assert wf["95"]["inputs"]["samples2"] == ["3", 0]


def test_set_chunk_count_builds_extra_chunks():
    wf = api.set_chunk_count(_chained_workflow(), 4)
    extends = [n for n in wf.values() if n["class_type"] == "WanSoundImageToVideoExtend"]
    concats = [n for n in wf.values() if n["class_type"] == "LatentConcat"]
    assert len(extends) == 3          # 4 chunks => 3 extend stages
    # 3 running-concats from the chain + the final assembly concat (95).
    assert len(concats) == 3 + 1
    # First extend consumes the chunk-0 latent; the final assembly consumes the
    # last running concat (not the removed template node).
    assert wf["1000"]["inputs"]["video_latent"] == ["3", 0]
    last = wf["94"]["inputs"]["samples"]
    assert last != ["85:182", 0] and wf[last[0]]["class_type"] == "LatentConcat"


def test_use_tiled_vae_decode_converts_node():
    wf = {"80": {"class_type": "VAEDecode",
                 "inputs": {"samples": ["95", 0], "vae": ["39", 0]}}}
    api.use_tiled_vae_decode(wf)
    assert wf["80"]["class_type"] == "VAEDecodeTiled"
    # tiling params added; original links preserved.
    assert wf["80"]["inputs"]["temporal_size"] == 32
    assert wf["80"]["inputs"]["samples"] == ["95", 0]
    assert wf["80"]["inputs"]["vae"] == ["39", 0]


def test_patch_workflow_blank_prompt_keeps_template_default():
    wf = _fake_workflow()
    wf["6"]["inputs"]["text"] = "template default motion prompt"
    wf = api.patch_workflow(
        wf, image_name="ref.png", audio_name="clip.wav",
        prompt="", width=512, height=512,
    )
    # A blank prompt must NOT overwrite the template's descriptive default.
    assert wf["6"]["inputs"]["text"] == "template default motion prompt"


@pytest.mark.asyncio
async def test_generate_happy_path(monkeypatch, tmp_path):
    img = tmp_path / "a.png"; img.write_bytes(b"img")
    aud = tmp_path / "a.wav"; aud.write_bytes(b"aud")

    monkeypatch.setattr(api, "audio_seconds", lambda p: 5.0)
    monkeypatch.setattr(api, "_load_workflow", _fake_workflow)
    # Chunk-chain rebuild is covered by its own tests; keep this flow-level test
    # on the minimal fake graph.
    monkeypatch.setattr(api, "set_chunk_count", lambda wf, n: wf)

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

    # Skip the real ffmpeg trim in the unit test.
    monkeypatch.setattr(api, "_trim_video_bytes", lambda data, seconds: data)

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
