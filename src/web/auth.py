"""API-key auth dependency, with per-IP brute-force lockout."""
import time

from fastapi import Header, HTTPException, Query, Request

from src.web import access_log, config, state, two_factor

# Per-IP lockout to make the API key impractical to brute force: too many
# wrong guesses in a short window locks that IP out for a cooldown period,
# regardless of whether the latest guess was correct.
AUTH_MAX_ATTEMPTS = 5
AUTH_WINDOW_SECONDS = 60
AUTH_LOCKOUT_SECONDS = 300


def _client_ip(request: Request) -> str:
    # Forwarding headers are only trusted from a local proxy (nginx / vite), so
    # a direct hit on the port can't dodge the lockout with a forged X-Real-IP.
    return access_log.client_ip(request)


def _raise_if_locked(ip: str) -> None:
    now = time.monotonic()
    locked_until = state._auth_locked_until.get(ip)
    if locked_until is not None:
        if now < locked_until:
            raise HTTPException(
                status_code=429,
                detail="Too many invalid API key attempts. Try again later.",
                headers={"Retry-After": str(int(locked_until - now) + 1)},
            )
        del state._auth_locked_until[ip]


def _register_failure(ip: str) -> None:
    """Count a bad guess; raise 429 once the IP crosses the limit, else 401."""
    now = time.monotonic()
    attempts = [t for t in state._auth_failures[ip] if now - t < AUTH_WINDOW_SECONDS]
    attempts.append(now)
    state._auth_failures[ip] = attempts
    if len(attempts) >= AUTH_MAX_ATTEMPTS:
        state._auth_locked_until[ip] = now + AUTH_LOCKOUT_SECONDS
        del state._auth_failures[ip]
        raise HTTPException(
            status_code=429,
            detail="Too many invalid API key attempts. Try again later.",
            headers={"Retry-After": str(AUTH_LOCKOUT_SECONDS)},
        )
    raise HTTPException(status_code=401, detail="Invalid API key")


def _verify_api_key(provided: str, ip: str) -> None:
    """Shared lockout + key/session check (see two_factor.authorize), used by
    both the header-only (require_api_key) and header-or-query
    (require_api_key_flexible) dependencies and the chat websocket."""
    _raise_if_locked(ip)
    outcome = two_factor.authorize(provided, config.API_KEY or "", ip)
    if outcome is two_factor.Auth.NEEDS_2FA:
        # The right key from outside while 2FA is on: same 401 as a wrong key,
        # but not counted - a device still holding the old bare key would
        # otherwise lock its own IP out before it reaches the login screen.
        raise HTTPException(status_code=401, detail="Invalid API key")
    if outcome is not two_factor.Auth.OK:
        _register_failure(ip)
    state._auth_failures.pop(ip, None)


def login(request: Request, provided_key: str, code: str) -> str:
    """Key (+ authenticator/recovery code when 2FA is on) -> session token.
    Wrong keys and wrong codes both count toward the per-IP lockout."""
    ip = _client_ip(request)
    try:
        _raise_if_locked(ip)
        token = two_factor.login(provided_key, config.API_KEY or "", code, ip,
                                 request.headers.get("user-agent", ""))
        if token is None:
            _register_failure(ip)
    except HTTPException as e:
        request.state.auth = access_log.AUTH_LOCKED if e.status_code == 429 else (
            access_log.AUTH_BAD if provided_key else access_log.AUTH_MISSING)
        raise
    state._auth_failures.pop(ip, None)
    request.state.auth = access_log.AUTH_OK
    return token


def check_api_key(request, provided: str) -> None:
    """_verify_api_key plus recording the outcome on request.state.auth, which
    the access-log middleware (and the websocket handler) write to the log."""
    try:
        _verify_api_key(provided, _client_ip(request))
    except HTTPException as e:
        if e.status_code == 429:
            request.state.auth = access_log.AUTH_LOCKED
        else:
            request.state.auth = access_log.AUTH_BAD if provided else access_log.AUTH_MISSING
        raise
    request.state.auth = access_log.AUTH_OK


async def require_api_key(request: Request, x_api_key: str = Header(default="")):
    check_api_key(request, x_api_key)


async def require_api_key_flexible(
    request: Request, x_api_key: str = Header(default=""), api_key: str = Query(default=""),
):
    """Same as require_api_key, but also accepts the key as an `api_key` query
    param - needed for chat-media, since plain <img>/<video> tags can't set a
    custom header (mirrors websocket_chat's own `api_key: str = Query(...)` auth)."""
    check_api_key(request, x_api_key or api_key)
