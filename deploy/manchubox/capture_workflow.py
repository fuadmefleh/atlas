"""Capture a ComfyUI template in API format (the /prompt format) without a
human clicking "Save (API Format)".

Runs a headless Chromium (Playwright) against a LIVE ComfyUI, loads a UI/
litegraph workflow JSON into the running frontend, and calls the frontend's
own ``app.graphToPrompt()`` — the exact conversion the Save-API button uses,
so subgraphs, primitives, and widget→input mapping are all handled correctly.

Run ON the box, with ComfyUI already up on :8188 and the WAN 2.2 S2V models
downloaded (so the model combo widgets resolve to real filenames):

    ~/comfy/venv/bin/python capture_workflow.py \
        ~/comfy/venv/lib/python3.12/site-packages/comfyui_workflow_templates_json/templates/video_wan2_2_14B_s2v.json \
        /tmp/workflow_s2v_api.json
"""
import asyncio
import json
import sys

from playwright.async_api import async_playwright

COMFY = "http://127.0.0.1:8188"


async def main(template_path: str, out_path: str) -> None:
    with open(template_path) as f:
        ui_workflow = json.load(f)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, args=["--no-sandbox"])
        page = await browser.new_page()
        await page.goto(COMFY, wait_until="networkidle")
        # Wait until the ComfyUI app object and the two functions we need exist.
        await page.wait_for_function(
            "() => !!(window.app && window.app.graphToPrompt "
            "&& window.app.loadGraphData)",
            timeout=90_000,
        )
        api = await page.evaluate(
            """async (ui) => {
                await window.app.loadGraphData(ui);
                const p = await window.app.graphToPrompt();
                return p.output;
            }""",
            ui_workflow,
        )
        await browser.close()

    if not api:
        raise SystemExit("graphToPrompt returned empty output")
    with open(out_path, "w") as f:
        json.dump(api, f, indent=2)
    print(f"wrote {out_path}: {len(api)} nodes")
    # Print a class_type -> [node ids] map to fill in the README node map.
    by_type: dict[str, list[str]] = {}
    for nid, node in api.items():
        by_type.setdefault(node.get("class_type", "?"), []).append(nid)
    for ct in sorted(by_type):
        print(f"  {ct}: {by_type[ct]}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
