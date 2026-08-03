import pytest

import skills.imagegen.imagegen_api as api


def _fake_workflow():
    # Mirrors the real FLUX.2 graph shape: a positive CLIPTextEncode, an
    # EmptyFlux2LatentImage and a Flux2Scheduler (both carrying literal
    # width/height), a RandomNoise seed, and an optional LoadImage.
    return {
        "1": {"class_type": "CLIPTextEncode",
              "inputs": {"text": ""}, "_meta": {"title": "CLIP Text Encode (Positive)"}},
        "2": {"class_type": "EmptyFlux2LatentImage",
              "inputs": {"width": 1024, "height": 1024, "batch_size": 1}},
        "3": {"class_type": "Flux2Scheduler",
              "inputs": {"steps": 20, "width": 1024, "height": 1024}},
        "4": {"class_type": "RandomNoise", "inputs": {"noise_seed": 0}},
        "5": {"class_type": "LoadImage", "inputs": {"image": "old.png"}},
    }


def test_patch_workflow_sets_all_inputs():
    wf = api.patch_workflow(
        _fake_workflow(), prompt="a red fox", width=1536, height=1024,
        seed=42, image_name="ref.png",
    )
    assert wf["1"]["inputs"]["text"] == "a red fox"
    assert wf["2"]["inputs"]["width"] == 1536 and wf["2"]["inputs"]["height"] == 1024
    assert wf["3"]["inputs"]["width"] == 1536 and wf["3"]["inputs"]["height"] == 1024
    assert wf["4"]["inputs"]["noise_seed"] == 42
    assert wf["5"]["inputs"]["image"] == "ref.png"


def test_patch_workflow_blank_prompt_keeps_template_default():
    wf = _fake_workflow()
    wf["1"]["inputs"]["text"] = "template default"
    wf = api.patch_workflow(wf, prompt="", width=1024, height=1024, seed=1)
    assert wf["1"]["inputs"]["text"] == "template default"


def test_patch_workflow_without_reference_leaves_loadimage():
    wf = api.patch_workflow(
        _fake_workflow(), prompt="x", width=1024, height=1024, seed=1)
    # No image_name supplied -> LoadImage untouched.
    assert wf["5"]["inputs"]["image"] == "old.png"


@pytest.mark.asyncio
async def test_generate_happy_path_text_to_image(monkeypatch):
    seen = {}
    monkeypatch.setattr(api, "_load_workflow",
                        lambda edit: seen.update(edit=edit) or _fake_workflow())

    async def fake_ensure(*, exclusive_gpu=False):
        seen["ensured"] = True
        seen["exclusive_gpu"] = exclusive_gpu
    async def fake_upload(session, path):
        return path.name
    async def fake_submit(session, workflow):
        seen["submitted"] = workflow
        return "prompt-123"
    async def fake_poll(session, prompt_id):
        return {"filename": "out.png", "subfolder": "", "type": "output"}
    async def fake_fetch(session, fileinfo):
        return b"PNGBYTES"

    monkeypatch.setattr(api, "ensure_comfy_up", fake_ensure)
    monkeypatch.setattr(api, "_upload_asset", fake_upload)
    monkeypatch.setattr(api, "_submit", fake_submit)
    monkeypatch.setattr(api, "_poll", fake_poll)
    monkeypatch.setattr(api, "_fetch_output", fake_fetch)
    monkeypatch.setattr(api, "_save_image", lambda data: "/api/chatty/chat-media/x.png")

    result = await api.generate_image(prompt="a red fox", resolution="1024x1024", seed=99)
    assert result["success"] is True
    assert result["url"].endswith("x.png")
    assert result["seed"] == 99
    assert seen["edit"] is False  # no reference -> text-to-image workflow
    assert seen["submitted"]["1"]["inputs"]["text"] == "a red fox"


@pytest.mark.asyncio
async def test_generate_with_reference_uses_edit_workflow(monkeypatch, tmp_path):
    ref = tmp_path / "ref.png"; ref.write_bytes(b"img")
    seen = {}
    monkeypatch.setattr(api, "_load_workflow",
                        lambda edit: seen.update(edit=edit) or _fake_workflow())

    async def fake_ensure(*, exclusive_gpu=False):
        pass
    async def fake_upload(session, path):
        return path.name
    async def fake_submit(session, workflow):
        return "p"
    async def fake_poll(session, prompt_id):
        return {"filename": "out.png", "subfolder": "", "type": "output"}
    async def fake_fetch(session, fileinfo):
        return b"PNG"

    monkeypatch.setattr(api, "ensure_comfy_up", fake_ensure)
    monkeypatch.setattr(api, "_upload_asset", fake_upload)
    monkeypatch.setattr(api, "_submit", fake_submit)
    monkeypatch.setattr(api, "_poll", fake_poll)
    monkeypatch.setattr(api, "_fetch_output", fake_fetch)
    monkeypatch.setattr(api, "_save_image", lambda data: "/api/chatty/chat-media/x.png")

    result = await api.generate_image(
        prompt="same character", resolution="1024x1024", reference_path=ref)
    assert result["success"] is True
    assert seen["edit"] is True  # reference supplied -> edit workflow


@pytest.mark.asyncio
async def test_generate_reports_launcher_failure(monkeypatch):
    async def boom(*, exclusive_gpu=False):
        raise RuntimeError("launcher unreachable")
    monkeypatch.setattr(api, "ensure_comfy_up", boom)

    result = await api.generate_image(prompt="x", resolution="1024x1024")
    assert result["success"] is False
    assert "launcher unreachable" in result["error"]


def test_save_image_returns_bare_path(monkeypatch, tmp_path):
    monkeypatch.setattr(api, "_chat_uploads_dir", lambda: tmp_path)
    url = api._save_image(b"data")
    assert url.startswith("/api/chatty/chat-media/")
    assert url.endswith(".png")
    assert "?api_key=" not in url


# ── GPU arbitration: only large renders claim the whole card ─────────────────
# Every render used to send exclusive_gpu=true, which stops the resident LLM.
# That killed any in-flight coding-agent turn and cost a 60-90s reload, and it
# dated from when the resident model filled the card. It no longer does: vLLM is
# pinned at gpu-memory-utilization 0.60 so image jobs can run beside it, and a
# real 1024x1024 render was measured coexisting with it (31.7 GB used of 49.1,
# no pause, no restart).


def test_a_standard_render_does_not_claim_the_gpu():
    from skills.imagegen import imagegen_api as api

    assert api._needs_exclusive_gpu(1024, 1024) is False


@pytest.mark.parametrize("size", [(1536, 1024), (1024, 1536)])
def test_every_offered_resolution_coexists(size):
    """1.5 MP is the largest size offered and was measured coexisting with the
    LLM: peak 36.1 GB of 49.1, 13.0 GB still free. None of them needs the card."""
    from skills.imagegen import imagegen_api as api

    assert api._needs_exclusive_gpu(*size) is False


def test_a_resolution_beyond_anything_offered_still_claims_the_gpu():
    """The guard is for a larger size added later, not for today's sizes."""
    from skills.imagegen import imagegen_api as api

    assert api._needs_exclusive_gpu(2048, 2048) is True


def test_ensure_comfy_up_does_not_claim_the_gpu_by_default():
    """The default has to be the cheap one: a caller that forgets the argument
    should coexist, not restart the LLM."""
    import inspect

    from skills.imagegen import imagegen_api as api

    assert inspect.signature(api.ensure_comfy_up).parameters["exclusive_gpu"].default is False
