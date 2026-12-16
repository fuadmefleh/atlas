"""Home camera tools for LLM function calling (eufy, via src.managers.eufy)."""
import json
import sys
from pathlib import Path

project_root = str(Path(__file__).parent.parent.parent)
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from src.core.skill_tool import SkillTool  # noqa: E402
from src.managers import eufy  # noqa: E402


def _match(name: str):
    """Resolve a spoken camera name to (serial, info), or (None, None)."""
    if eufy.client is None or not eufy.client.connected:
        return None, None
    name = (name or "").strip().lower()
    cams = eufy.client.cameras
    for sn, c in cams.items():
        if c.get("name", "").lower() == name:
            return sn, c
    for sn, c in cams.items():
        if name and name in c.get("name", "").lower():
            return sn, c
    return None, None


class ListHomeCameras(SkillTool):
    name = "list_home_cameras"
    description = ("List the user's home security cameras with battery level, charging state, "
                   "and whether motion detection is on. Use for 'what cameras do I have' or battery questions.")
    parameters = {"type": "object", "properties": {}, "required": []}

    async def execute(self) -> str:
        if eufy.client is None or not eufy.client.connected:
            return json.dumps({"error": "The camera service isn't connected right now."})
        cams = [{
            "name": c["name"], "model": c["model"],
            "battery_percent": c["battery"], "charging": bool(c["charging"]),
            "motion_detection_on": c["motion_detection"], "enabled": c["enabled"],
        } for c in eufy.client.list_cameras()]
        return json.dumps({"cameras": cams})


class LookAtCamera(SkillTool):
    name = "look_at_camera"
    description = ("Grab a fresh snapshot from one home camera and describe what it currently shows "
                   "(people, vehicles, animals, packages). Use to check a camera, the front door, the "
                   "driveway, or what's happening outside. Takes a few seconds to wake the camera.")
    parameters = {
        "type": "object",
        "properties": {
            "camera_name": {
                "type": "string",
                "description": "Which camera: e.g. 'Backyard', 'Side', 'Doorbell' (front), 'Side Doorbell'.",
            },
        },
        "required": ["camera_name"],
    }

    async def execute(self, camera_name: str) -> str:
        if eufy.client is None or not eufy.client.connected:
            return json.dumps({"error": "The camera service isn't connected right now."})
        sn, info = _match(camera_name)
        if not sn:
            names = [c["name"] for c in eufy.client.cameras.values()]
            return json.dumps({"error": f"No camera matched '{camera_name}'.", "available": names})
        try:
            description = await eufy.client.describe(sn)
            return json.dumps({"camera": info["name"], "description": description})
        except eufy.EufyError as e:
            return json.dumps({"camera": info["name"], "error": str(e)})
