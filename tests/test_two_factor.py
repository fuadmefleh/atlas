"""Two-factor login: TOTP enrollment, sessions, and the key policy."""
import time

import pytest

from src.web import two_factor as tf

KEY = "the-real-api-key"
REMOTE = "203.0.113.9"


@pytest.fixture(autouse=True)
def auth_db(tmp_path, monkeypatch):
    monkeypatch.setattr(tf, "DB_PATH", tmp_path / "auth.db")


def _enroll():
    secret = tf.begin_setup()["secret"]
    codes = tf.confirm_setup(tf.totp(secret))
    return secret, codes


def test_totp_matches_rfc6238_vector():
    # RFC 6238 appendix B, SHA1, T=59s -> 94287082 (8 digits); 6-digit = last 6.
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # base32("12345678901234567890"), public RFC test vector  # pragma: allowlist secret
    assert tf.totp(secret, at=59) == "287082"


def test_bare_key_works_everywhere_until_2fa_is_enabled():
    assert tf.authorize(KEY, KEY, REMOTE) is tf.Auth.OK
    assert tf.authorize("wrong", KEY, REMOTE) is tf.Auth.BAD


def test_setup_needs_a_valid_code_and_returns_recovery_codes():
    secret = tf.begin_setup()["secret"]
    with pytest.raises(ValueError):
        tf.confirm_setup("000000" if tf.totp(secret) != "000000" else "111111")
    assert not tf.is_enabled()
    codes = tf.confirm_setup(tf.totp(secret))
    assert tf.is_enabled() and len(codes) == 8 and len(set(codes)) == 8


def test_after_enabling_bare_key_only_works_from_this_server():
    _enroll()
    assert tf.authorize(KEY, KEY, REMOTE) is tf.Auth.NEEDS_2FA
    assert tf.authorize(KEY, KEY, "127.0.0.1") is tf.Auth.OK
    assert tf.authorize(KEY, KEY, "::1") is tf.Auth.OK
    assert tf.authorize(KEY, KEY, "192.168.18.20") is tf.Auth.NEEDS_2FA  # LAN is not "this server"


def test_login_issues_a_30_day_session_token():
    secret, _ = _enroll()
    time.sleep(0)  # same 30s step as setup: replay protection must not block a *different* use
    assert tf.login(KEY, KEY, "", REMOTE, "ua") is None              # code required
    assert tf.login("bad", KEY, tf.totp(secret, at=time.time() + 30), REMOTE, "ua") is None
    token = tf.login(KEY, KEY, tf.totp(secret, at=time.time() + 30), REMOTE, "Chrome")
    assert token and token.startswith(tf.TOKEN_PREFIX)
    assert tf.authorize(token, KEY, REMOTE) is tf.Auth.OK
    (s,) = tf.list_sessions()
    assert s["user_agent"] == "Chrome" and s["expires"] - s["created"] == tf.SESSION_DAYS * 86400


def test_a_code_cannot_be_replayed():
    secret, _ = _enroll()
    code = tf.totp(secret, at=time.time() + 30)
    assert tf.login(KEY, KEY, code, REMOTE, "a")
    assert tf.login(KEY, KEY, code, REMOTE, "b") is None


def test_recovery_code_works_once():
    _, codes = _enroll()
    assert tf.login(KEY, KEY, codes[0], REMOTE, "ua")
    assert tf.login(KEY, KEY, codes[0], REMOTE, "ua") is None
    assert tf.status()["recovery_codes_left"] == 7


def test_expired_and_revoked_sessions_are_rejected(monkeypatch):
    secret, _ = _enroll()
    token = tf.login(KEY, KEY, tf.totp(secret, at=time.time() + 30), REMOTE, "ua")
    sid = tf.list_sessions()[0]["id"]
    tf.revoke_session(sid)
    assert tf.authorize(token, KEY, REMOTE) is tf.Auth.BAD

    token = tf.create_session(REMOTE, "ua", api_key=KEY)
    assert tf.authorize(token, KEY, REMOTE) is tf.Auth.OK
    real = time.time
    monkeypatch.setattr(tf.time, "time", lambda: real() + tf.SESSION_DAYS * 86400 + 5)
    assert tf.authorize(token, KEY, REMOTE) is tf.Auth.BAD


def test_sessions_survive_without_2fa_and_disable_needs_a_code():
    secret, _ = _enroll()
    with pytest.raises(ValueError):
        tf.disable("bogus")
    tf.disable(tf.totp(secret, at=time.time() + 30))
    assert not tf.is_enabled()
    assert tf.authorize(KEY, KEY, REMOTE) is tf.Auth.OK


def test_rotating_the_api_key_kills_sessions():
    # Sessions are bound to the key they were created under: changing
    # CHATTY_WEB_API_KEY (the "key leaked" advice) must sign everyone out.
    token = tf.create_session(REMOTE, "ua", api_key=KEY)
    assert tf.authorize(token, KEY, REMOTE) is tf.Auth.OK
    assert tf.authorize(token, "new-key", REMOTE) is tf.Auth.BAD


# ── through the HTTP API ─────────────────────────────────────────────────────

def _atlas_client():
    from fastapi.testclient import TestClient
    from src.web.app import create_app
    return TestClient(create_app(), client=(REMOTE, 5000))


def test_http_enroll_login_and_bare_key_policy():
    from src.web import config
    c = _atlas_client()
    bare = {"X-API-Key": config.API_KEY}

    assert c.get("/api/chatty/auth/status").json() == {"two_factor": False}
    setup = c.post("/api/chatty/auth/2fa/setup", headers=bare).json()
    assert setup["qr"].startswith("data:image/svg+xml")
    assert "xmlns" in __import__("urllib.parse").parse.unquote(setup["qr"])  # renders as <img src>
    enabled = c.post("/api/chatty/auth/2fa/enable", headers=bare,
                     json={"code": tf.totp(setup["secret"])}).json()
    assert len(enabled["recovery_codes"]) == 8 and enabled["token"].startswith(tf.TOKEN_PREFIX)

    # Bare key from outside: rejected, and not counted toward the lockout.
    for _ in range(6):
        assert c.get("/api/chatty/auth/2fa", headers=bare).status_code == 401
    # The token handed back at enrollment keeps this browser signed in.
    sess = {"X-API-Key": enabled["token"]}
    assert c.get("/api/chatty/auth/2fa", headers=sess).json()["enabled"] is True

    # Fresh login needs the code.
    assert c.post("/api/chatty/auth/login", json={"api_key": config.API_KEY}).status_code == 401
    r = c.post("/api/chatty/auth/login",
               json={"api_key": config.API_KEY, "code": tf.totp(setup["secret"], at=time.time() + 30)})
    token = r.json()["token"]
    ov = c.get("/api/chatty/auth/2fa", headers={"X-API-Key": token}).json()
    assert ov["current_session_id"] is not None and len(ov["sessions"]) == 2

    # Sign out everywhere else: the enrollment session dies, this one lives.
    assert c.post("/api/chatty/auth/sessions/revoke-others", headers={"X-API-Key": token}).json()["revoked"] == 1
    assert c.get("/api/chatty/auth/2fa", headers=sess).status_code == 401
    assert c.post("/api/chatty/auth/logout", headers={"X-API-Key": token}).status_code == 200
    assert c.get("/api/chatty/auth/2fa", headers={"X-API-Key": token}).status_code == 401


def test_http_wrong_codes_trigger_the_lockout():
    from src.web import config
    _enroll()
    c = _atlas_client()
    codes = [c.post("/api/chatty/auth/login", json={"api_key": config.API_KEY, "code": "000000"}).status_code
             for _ in range(5)]
    assert codes[-1] == 429 and set(codes[:-1]) == {401}


def test_ledger_api_accepts_sessions_and_refuses_bare_key_from_outside(monkeypatch):
    import sys
    from pathlib import Path
    from fastapi.testclient import TestClient
    backend = Path(__file__).resolve().parent.parent / "order_explorer_site" / "backend"
    monkeypatch.syspath_prepend(str(backend))
    for mod in ("main", "database", "order_import", "analytics", "categorize"):
        sys.modules.pop(mod, None)
    import main
    c = TestClient(main.app, client=(REMOTE, 5000))
    assert c.get("/categories", headers={"X-API-Key": main.API_KEY}).status_code == 200  # 2FA off
    _enroll()
    assert c.get("/categories", headers={"X-API-Key": main.API_KEY}).status_code == 401
    token = tf.create_session(REMOTE, "ua", api_key=main.API_KEY)
    assert c.get("/categories", headers={"X-API-Key": token}).status_code == 200
