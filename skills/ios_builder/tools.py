"""iOS app builder: Claude Code on the Mac mini writes the app, fastlane ships
it to TestFlight. Jobs take minutes, so tools start them and return; the user
checks progress with ios_job_status."""
import json

from src.core.skill_tool import SkillTool
from skills.ios_builder import mac_client as mac


def _ok(**kw) -> str:
    return json.dumps({"success": True, **kw})


def _err(msg: str, **kw) -> str:
    return json.dumps({"success": False, "error": msg, **kw})


async def _busy() -> str | None:
    running = await mac.ctl("running")
    if running:
        return _err(
            f"The Mac is already working on job {running['job_id']} ({running.get('app')}: "
            f"{running.get('message')}). Only one iOS job runs at a time - wait for it or cancel it.",
            running_job=running["job_id"],
        )
    return None


def _app_record_instructions(name: str, bundle_id: str, scheme: str) -> dict:
    return {
        "where": "https://appstoreconnect.apple.com/apps -> + -> New App",
        "platform": "iOS",
        "name": f"{name} (must be unique on the App Store; add a suffix if taken)",
        "bundle_id": bundle_id,
        "sku": scheme.lower(),
    }


class IosBuildAppTool(SkillTool):
    name = "ios_build_app"
    description = (
        "Build a new iOS app, or change an existing one, on the Mac mini and upload it to "
        "TestFlight. Claude Code writes the SwiftUI code from the request, then it's compiled, "
        "signed and uploaded. Takes ~5-20 minutes; returns immediately with a job id. "
        "Use the same app_name to modify an app built earlier."
    )
    parameters = {
        "type": "object",
        "properties": {
            "app_name": {"type": "string", "description": "App name, e.g. 'Habit Tracker'. Reuse an existing app's name to update it."},
            "request": {"type": "string", "description": "Everything the user wants: features, screens, look and feel. Pass the user's wording in full plus any details from the conversation."},
        },
        "required": ["app_name", "request"],
    }

    async def execute(self, app_name: str, request: str) -> str:
        try:
            if busy := await _busy():
                return busy
            existing = mac.find_app(await mac.ctl("apps"), app_name)
            if existing:
                job_id = await mac.start_job("build", existing["dir"], request)
                return _ok(job_id=job_id, app=existing["name"], new_app=False,
                           message="Claude Code is updating the app on the Mac; it will upload a new "
                                   "TestFlight build when done. The user gets a Telegram message when "
                                   "the job finishes; ios_job_status shows progress meanwhile.")
            scheme = mac.scheme_for(app_name)
            bundle_id = mac.bundle_id_for(scheme)
            job_id = await mac.start_job("build", scheme, request, display_name=app_name.strip(), bundle_id=bundle_id)
            return _ok(
                job_id=job_id, app=app_name, new_app=True, bundle_id=bundle_id,
                message=("Claude Code is building the app on the Mac. This is a NEW app: Apple's API can't "
                         "create App Store Connect records, so ask the user to create one now (details below) "
                         "while the code is written. If it isn't there when the build finishes, the job stops "
                         "at 'needs_app_record' and ios_ship_app uploads it afterwards. The user gets a "
                         "Telegram message when the job finishes."),
                app_store_connect_record=_app_record_instructions(app_name, bundle_id, scheme),
            )
        except mac.MacError as e:
            return _err(str(e))


class IosJobStatusTool(SkillTool):
    name = "ios_job_status"
    description = (
        "Check an iOS build job on the Mac mini: state (running / needs_app_record / uploaded / "
        "failed / cancelled / crashed), current step, Claude Code's recent activity and its final "
        "summary. Defaults to the most recent job."
    )
    parameters = {
        "type": "object",
        "properties": {"job_id": {"type": "string", "description": "Job id; omit for the latest job."}},
        "required": [],
    }

    async def execute(self, job_id: str = "") -> str:
        try:
            st = await (mac.ctl("status", job_id) if job_id else mac.ctl("status"))
        except mac.MacError as e:
            return _err(str(e))
        if "error" in st:
            return _err(st["error"])
        if st.get("state") == "needs_app_record":
            try:
                app = mac.find_app(await mac.ctl("apps"), st.get("app", ""))
                if app:
                    st["app_store_connect_record"] = _app_record_instructions(app["name"], app["bundle_id"], app["scheme"])
                    st["next_step"] = "Once the user has created the record, call ios_ship_app."
            except mac.MacError:
                pass
        if st.get("state") == "uploaded":
            st["next_step"] = ("Tell the user the build number; it shows up in the TestFlight app after "
                               "Apple finishes processing (~5-30 min).")
        return _ok(**st)


class IosShipAppTool(SkillTool):
    name = "ios_ship_app"
    description = (
        "Upload an existing iOS app to TestFlight as it stands, without code changes - e.g. after "
        "the user created its App Store Connect record, or to retry a failed upload."
    )
    parameters = {
        "type": "object",
        "properties": {"app_name": {"type": "string", "description": "Name of an app built earlier."}},
        "required": ["app_name"],
    }

    async def execute(self, app_name: str) -> str:
        try:
            if busy := await _busy():
                return busy
            app = mac.find_app(await mac.ctl("apps"), app_name)
            if not app:
                return _err(f"No app called '{app_name}' on the Mac. Use ios_list_apps to see them.")
            job_id = await mac.start_job("ship", app["dir"])
            return _ok(job_id=job_id, app=app["name"],
                       message="Uploading to TestFlight (~2-5 min). Check with ios_job_status.")
        except mac.MacError as e:
            return _err(str(e))


class IosListAppsTool(SkillTool):
    name = "ios_list_apps"
    description = "List the iOS apps Atlas has built on the Mac mini, with bundle IDs and their latest job/build."
    parameters = {"type": "object", "properties": {}, "required": []}

    async def execute(self) -> str:
        try:
            apps = await mac.ctl("apps")
            running = await mac.ctl("running")
        except mac.MacError as e:
            return _err(str(e))
        return _ok(apps=apps, running_job=running and {k: running.get(k) for k in ("job_id", "app", "step", "message")})


class IosCancelJobTool(SkillTool):
    name = "ios_cancel_job"
    description = "Cancel the running iOS build job on the Mac mini."
    parameters = {
        "type": "object",
        "properties": {"job_id": {"type": "string", "description": "Job id; omit for the running job."}},
        "required": [],
    }

    async def execute(self, job_id: str = "") -> str:
        try:
            if not job_id:
                running = await mac.ctl("running")
                if not running:
                    return _err("No iOS job is running.")
                job_id = running["job_id"]
            result = await mac.ctl("cancel", job_id)
        except mac.MacError as e:
            return _err(str(e))
        return _ok(job_id=job_id, **result) if result.get("cancelled") else _err(result.get("error", "not cancelled"))
