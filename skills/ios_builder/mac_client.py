"""SSH bridge to the Mac mini that builds iOS apps (see mac/ for the Mac side).

Jobs run detached on the Mac (mac/atlas-job), so they survive Atlas restarts;
everything here is a short SSH round-trip that starts a job or reads its state
through mac/atlas-ctl.
"""
import asyncio
import json
import os
import re
import shlex
import time
from typing import Any, Optional, Tuple

from src.core import config as _core_config  # noqa: F401  (loads .env)

REMOTE_ROOT = "~/atlas-ios"
BUNDLE_PREFIX = "com.fuadmefleh."
SSH_TIMEOUT = 60


class MacError(RuntimeError):
    pass


def _target() -> str:
    host = os.getenv("MAC_MINI_HOST")
    user = os.getenv("MAC_MINI_USER")
    if not host or not user:
        raise MacError("MAC_MINI_HOST / MAC_MINI_USER are not set in .env")
    return f"{user}@{host}"


async def ssh(command: str, stdin: Optional[str] = None, timeout: int = SSH_TIMEOUT) -> Tuple[int, str, str]:
    """Run a command on the Mac. Key-based auth only (BatchMode): never prompts."""
    proc = await asyncio.create_subprocess_exec(
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", _target(), command,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(
            proc.communicate(stdin.encode() if stdin is not None else None), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        raise MacError("The Mac mini did not respond in time")
    return proc.returncode, out.decode(errors="replace"), err.decode(errors="replace")


async def ctl(*args: str) -> Any:
    """Call mac/atlas-ctl and parse its JSON answer."""
    cmd = f"{REMOTE_ROOT}/bin/atlas-ctl " + " ".join(shlex.quote(a) for a in args)
    rc, out, err = await ssh(cmd)
    if rc != 0:
        raise MacError(f"atlas-ctl {args[0]} failed: {(err or out).strip()[-300:]}")
    return json.loads(out)


def scheme_for(app_name: str) -> str:
    """'Habit tracker 2!' -> 'HabitTracker2' (valid Swift/Xcode identifier)."""
    words = re.findall(r"[A-Za-z0-9]+", app_name)
    scheme = "".join(w[:1].upper() + w[1:] for w in words)
    if not scheme or not scheme[0].isalpha():
        scheme = "App" + scheme
    return scheme[:40]


def bundle_id_for(scheme: str) -> str:
    return BUNDLE_PREFIX + scheme.lower()


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def find_app(apps: list, app_name: str) -> Optional[dict]:
    """Match a user-given name against existing apps' dir, scheme or display name."""
    key = _norm(app_name)
    for a in apps:
        if key in (_norm(a.get("dir", "")), _norm(a.get("scheme", "")), _norm(a.get("name", ""))):
            return a
    return None


async def start_job(mode: str, app_dir: str, request: str = "",
                    display_name: str = "", bundle_id: str = "") -> str:
    """Start mac/atlas-job detached and return its job id.

    Secrets travel on stdin, never in the command line, and land only in the
    job process's environment: the keychain password (needed to sign over
    SSH) and the Telegram bot token + the user's chat id, so the job can
    message the user when it ends even if Atlas restarted meanwhile.
    """
    password = os.getenv("MAC_MINI_PASSWORD", "")
    tg_token = os.getenv("TELEGRAM_BOT_TOKEN", "")
    tg_chat = os.getenv("WEB_USER_ID", "")  # web user id == the user's Telegram chat id
    job_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{app_dir}"
    jd = f"{REMOTE_ROOT}/jobs/{job_id}"
    args = " ".join(shlex.quote(a) for a in [job_id, mode, app_dir] + ([display_name, bundle_id] if mode == "build" else []))
    cmd = (
        f"read -r KP; read -r TGT; read -r TGC; mkdir -p {jd} && cat > {jd}/request.txt && "
        f"KEYCHAIN_PASSWORD=\"$KP\" ATLAS_TG_TOKEN=\"$TGT\" ATLAS_TG_CHAT=\"$TGC\" "
        f"nohup {REMOTE_ROOT}/bin/atlas-job {args} "
        f"</dev/null >{jd}/runner.log 2>&1 & echo started"
    )
    rc, out, err = await ssh(cmd, stdin=f"{password}\n{tg_token}\n{tg_chat}\n{request}")
    if rc != 0 or "started" not in out:
        raise MacError(f"Could not start the job on the Mac: {(err or out).strip()[-300:]}")
    return job_id
