"""Access log + Security page: who called, did the key check pass, alerts."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from src.web import access_log

_BACKEND = Path(__file__).resolve().parent.parent / "order_explorer_site" / "backend"
PUBLIC = "203.0.113.9"  # TEST-NET-3: a stand-in for an outside address


@pytest.fixture
def log_db(tmp_path, monkeypatch):
    monkeypatch.setattr(access_log, "DB_PATH", tmp_path / "access.db")
    return tmp_path / "access.db"


def _req(peer, headers=None):
    return SimpleNamespace(client=SimpleNamespace(host=peer), headers=headers or {})


def test_client_ip_only_trusts_forwarding_headers_from_local_proxy():
    forged = {"x-real-ip": "1.1.1.1", "x-forwarded-for": "1.1.1.1"}
    # Direct hit on the port: the forged headers are ignored.
    assert access_log.client_ip(_req(PUBLIC, forged)) == PUBLIC
    # Via nginx / vite: the last X-Forwarded-For hop (added by the proxy) wins
    # over a client-supplied X-Real-IP.
    assert access_log.client_ip(_req("127.0.0.1", {
        "x-real-ip": "6.6.6.6", "x-forwarded-for": f"6.6.6.6, {PUBLIC}"})) == PUBLIC
    assert access_log.client_ip(_req("127.0.0.1", {"x-real-ip": PUBLIC})) == PUBLIC
    assert access_log.client_ip(_req("127.0.0.1")) == "127.0.0.1"


def test_redact_path_masks_secrets():
    out = access_log.redact_path("/api/chatty/chat-media/a.png", "api_key=SECRET&w=200")
    assert "SECRET" not in out and "api_key=***" in out and "w=200" in out
    assert access_log.redact_path("/orders") == "/orders"


def _ledger(monkeypatch):
    monkeypatch.syspath_prepend(str(_BACKEND))
    for mod in ("main", "database", "order_import", "analytics", "categorize"):
        sys.modules.pop(mod, None)
    import main
    # TestClient's peer isn't loopback, so headers are ignored: set the peer instead.
    return main, TestClient(main.app, client=(PUBLIC, 5000))


def test_ledger_logs_key_outcomes_and_locks_out_guessers(log_db, monkeypatch):
    main, client = _ledger(monkeypatch)
    good = {"X-API-Key": main.API_KEY}

    assert client.get("/categories", headers=good).status_code == 200
    assert client.get("/categories").status_code == 401
    for _ in range(3):
        assert client.get("/categories", headers={"X-API-Key": "guess"}).status_code == 401
    assert client.get("/categories", headers={"X-API-Key": "guess"}).status_code == 429  # 5th miss
    assert client.get("/categories", headers=good).status_code == 429  # even the right key, while locked
    access_log.flush()

    rows = access_log.recent(ip=PUBLIC)
    assert [r["auth"] for r in reversed(rows)] == ["ok", "no_key", "bad_key", "bad_key", "bad_key", "locked", "locked"]
    assert {r["app"] for r in rows} == {"ledger"}
    assert all(r["path"] == "/categories" for r in rows)


def test_ledger_rejects_everything_without_a_configured_key(log_db, monkeypatch):
    main, client = _ledger(monkeypatch)
    monkeypatch.setattr(main, "API_KEY", "")
    assert client.get("/categories", headers={"X-API-Key": ""}).status_code == 401


def test_overview_flags_logins_from_unrecognized_addresses(log_db):
    access_log.record("ledger", PUBLIC, "GET", "/orders", 200, access_log.AUTH_OK)
    access_log.record("ledger", "192.168.1.20", "GET", "/orders", 200, access_log.AUTH_OK)
    access_log.record("atlas", "198.51.100.7", "GET", "/api/chatty/notes", 401, access_log.AUTH_BAD)
    access_log.flush()

    ov = access_log.overview(7, viewer_ip="192.168.1.20")
    kinds = {i["ip"]: i["kind"] for i in ov["ips"]}
    assert kinds == {PUBLIC: "unrecognized", "192.168.1.20": "local", "198.51.100.7": "unrecognized"}
    assert ov["alerts"] == {"unrecognized_logins": 1, "guessing_addresses": 1}
    assert ov["viewer_kind"] == "local"

    access_log.trust(PUBLIC, "Phone")
    ov = access_log.overview(7)
    assert ov["alerts"]["unrecognized_logins"] == 0
    assert {i["ip"]: i["label"] for i in ov["ips"]}[PUBLIC] == "Phone"
    assert [r["ip"] for r in access_log.recent(only="unrecognized")] == ["198.51.100.7"]

    access_log.untrust(PUBLIC)
    assert access_log.overview(7)["alerts"]["unrecognized_logins"] == 1
    with pytest.raises(ValueError):
        access_log.trust("not-an-ip")


def test_atlas_check_api_key_records_outcome():
    from fastapi import HTTPException

    from src.web import auth, config, state

    ip = "198.51.100.200"
    state._auth_failures.pop(ip, None)
    state._auth_locked_until.pop(ip, None)
    req = SimpleNamespace(client=SimpleNamespace(host=ip), headers={}, state=SimpleNamespace())
    auth.check_api_key(req, config.API_KEY)
    assert req.state.auth == "ok"
    with pytest.raises(HTTPException):
        auth.check_api_key(req, "")
    assert req.state.auth == "no_key"
    with pytest.raises(HTTPException):
        auth.check_api_key(req, "wrong")
    assert req.state.auth == "bad_key"
    state._auth_failures.pop(ip, None)


def test_overview_counts_are_zero_not_null_for_requests_without_auth(log_db):
    # A scanner hitting a public path: no key check ran, so auth is NULL. SQL
    # SUM over only-NULL comparisons is NULL, which crashed the Security page.
    access_log.record("ledger", PUBLIC, "GET", "/.env", 404, None)
    access_log.flush()

    ov = access_log.overview(7)
    (ip,) = ov["ips"]
    assert {k: ip[k] for k in ("ok", "bad_key", "no_key", "locked", "not_found")} == {
        "ok": 0, "bad_key": 0, "no_key": 0, "locked": 0, "not_found": 1}
    (day,) = ov["daily"]
    assert {k: day[k] for k in ("ok", "failed", "no_key")} == {"ok": 0, "failed": 0, "no_key": 0}
