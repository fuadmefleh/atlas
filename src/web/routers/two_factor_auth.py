"""Login + two-factor management (see src/web/two_factor.py for the policy)."""
from typing import Optional

import segno
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel

from src.web import two_factor
from src.web.auth import login as auth_login, require_api_key

router = APIRouter(prefix="/api/chatty/auth", tags=["auth"])


class LoginBody(BaseModel):
    api_key: str
    code: str = ""


class CodeBody(BaseModel):
    code: str


def _qr_data_uri(text: str) -> str:
    # A standalone SVG (with xmlns), so it renders as an <img src>.
    return segno.make(text, error="m").svg_data_uri(scale=6, dark="#111111", light="#ffffff", border=2)


def _current_session(x_api_key: str) -> Optional[int]:
    return two_factor.session_id(x_api_key) if x_api_key else None


# ── public ───────────────────────────────────────────────────────────────────

@router.get("/status")
def auth_status():
    """Lets the login screen know whether to ask for a code."""
    return {"two_factor": two_factor.is_enabled()}


@router.post("/login")
def auth_login_route(body: LoginBody, request: Request):
    token = auth_login(request, body.api_key.strip(), body.code.strip())
    return {"token": token, "expires_in_days": two_factor.SESSION_DAYS}


# ── signed in ────────────────────────────────────────────────────────────────

@router.post("/logout", dependencies=[Depends(require_api_key)])
def auth_logout(x_api_key: str = Header(default="")):
    sid = _current_session(x_api_key)
    if sid is not None:
        two_factor.revoke_session(sid)
    return {"ok": True}


@router.get("/2fa", dependencies=[Depends(require_api_key)])
def two_factor_overview(x_api_key: str = Header(default="")):
    return {
        **two_factor.status(),
        "session_days": two_factor.SESSION_DAYS,
        "current_session_id": _current_session(x_api_key),
        "sessions": two_factor.list_sessions(),
    }


@router.post("/2fa/setup", dependencies=[Depends(require_api_key)])
def two_factor_setup():
    try:
        setup = two_factor.begin_setup()
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {**setup, "qr": _qr_data_uri(setup["otpauth_uri"])}


@router.post("/2fa/enable", dependencies=[Depends(require_api_key)])
def two_factor_enable(body: CodeBody, request: Request):
    from src.web import config
    from src.web.auth import _client_ip
    try:
        codes = two_factor.confirm_setup(body.code)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    # The browser that enrolled may be using the bare key from outside, which
    # stops working right now: hand it a session so it stays signed in.
    token = two_factor.create_session(_client_ip(request), request.headers.get("user-agent", ""),
                                      config.API_KEY or "")
    return {"recovery_codes": codes, "token": token}


@router.post("/2fa/disable", dependencies=[Depends(require_api_key)])
def two_factor_disable(body: CodeBody):
    try:
        two_factor.disable(body.code)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True}


@router.delete("/sessions/{sid}", dependencies=[Depends(require_api_key)])
def revoke_session(sid: int):
    if not two_factor.revoke_session(sid):
        raise HTTPException(status_code=404, detail="No such session")
    return {"ok": True}


@router.post("/sessions/revoke-others", dependencies=[Depends(require_api_key)])
def revoke_other_sessions(x_api_key: str = Header(default="")):
    return {"revoked": two_factor.revoke_all_sessions(except_id=_current_session(x_api_key))}
