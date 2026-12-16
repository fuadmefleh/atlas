"""Home network watch: sweep parsing, new-device alerts, AdGuard threat alerts."""
import asyncio

import pytest

from src.managers import network_monitor as nm
from src.web import adguard


@pytest.fixture(autouse=True)
def net_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(nm, "DATA_DIR", tmp_path)
    monkeypatch.setattr(nm, "_oui", {"14ebb6": "TP-Link Corporation Limited"})


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


NEIGH = """\
192.168.18.1 lladdr 14:55:b9:46:80:70 REACHABLE
192.168.18.8 lladdr 14:eb:b6:12:29:c8 STALE
192.168.18.77  FAILED
192.168.18.13 lladdr a6:de:f8:6f:eb:6d DELAY
"""


def test_parse_neighbours_keeps_resolved_entries_only():
    assert nm.parse_neighbours(NEIGH) == [
        ("192.168.18.1", "14:55:b9:46:80:70"),
        ("192.168.18.8", "14:eb:b6:12:29:c8"),
        ("192.168.18.13", "a6:de:f8:6f:eb:6d"),
    ]


def test_private_macs_are_recognized():
    assert nm.is_private_mac("a6:de:f8:6f:eb:6d")
    assert not nm.is_private_mac("14:eb:b6:12:29:c8")
    assert nm.vendor_for("14:eb:b6:12:29:c8") == "TP-Link Corporation Limited"


def test_first_day_is_a_quiet_learning_window_then_new_macs_alert():
    L = nm.LEARNING_SECONDS
    assert nm.record_sweep([("192.168.18.8", "14:eb:b6:12:29:c8")], now=1000) == []
    # A phone that slept through the first sweep is still learned quietly.
    assert nm.record_sweep([("192.168.18.13", "a6:de:f8:6f:eb:6d")], now=1000 + L - 60) == []
    # Same device at a new IP: no alert, IP updated.
    assert nm.record_sweep([("192.168.18.9", "14:eb:b6:12:29:c8")], now=1000 + L + 60) == []
    new = nm.record_sweep([("192.168.18.9", "14:eb:b6:12:29:c8"), ("192.168.18.50", "14:eb:b6:00:00:01")],
                          now=1000 + L + 120)
    assert new == [{"mac": "14:eb:b6:00:00:01", "ip": "192.168.18.50", "vendor": "TP-Link Corporation Limited"}]
    devs = {d["mac"]: d for d in nm.list_devices(now=1000 + L + 120)}
    assert devs["14:eb:b6:12:29:c8"]["ip"] == "192.168.18.9" and devs["14:eb:b6:12:29:c8"]["known"]
    assert devs["a6:de:f8:6f:eb:6d"]["known"] and not devs["14:eb:b6:00:00:01"]["known"]
    assert [a["kind"] for a in nm.recent_alerts()] == ["new_device"]
    assert "192.168.18.50" in nm.new_device_message(new[0])


def test_label_and_known_updates():
    nm.record_sweep([("192.168.18.8", "14:eb:b6:12:29:c8")], now=1000)
    assert nm.update_device("14:EB:B6:12:29:C8", label="  Office AP ", known=True)
    (d,) = nm.list_devices(now=1000)
    assert d["label"] == "Office AP" and d["known"] and d["online"]
    assert not nm.list_devices(now=1000 + nm.ONLINE_WINDOW + 1)[0]["online"]
    assert nm.forget_device("14:eb:b6:12:29:c8") and nm.list_devices() == []


def test_threat_alerts_name_the_device_and_dedupe_daily():
    nm.record_sweep([("192.168.18.8", "14:eb:b6:12:29:c8")], now=1000)
    nm.update_device("14:eb:b6:12:29:c8", label="Kid's tablet")
    hit = [{"client": "192.168.18.8", "domain": "evil.example"}]
    (t,) = nm.record_threats(hit, now=2000)
    assert t == {"device": "Kid's tablet (192.168.18.8)", "domain": "evil.example"}
    assert nm.record_threats(hit, now=2000 + 3600) == []               # same day: once
    assert len(nm.record_threats(hit, now=2000 + nm.THREAT_REALERT_AFTER + 1)) == 1
    assert "evil.example" in nm.threat_message(t)


def test_select_threats_filters_by_list_and_time():
    entries = [
        {"time": "2026-12-15T15:20:01.123456789-05:00", "client": "192.168.18.8",
         "question": {"name": "evil.example"}, "rules": [{"filter_list_id": 7}]},
        {"time": "2026-12-15T15:20:02.000000001-05:00", "client": "192.168.18.9",
         "question": {"name": "ads.example"}, "rules": [{"filter_list_id": 1}]},
        {"time": "2026-12-15T15:00:00-05:00", "client": "192.168.18.8",
         "question": {"name": "old.example"}, "rules": [{"filter_list_id": 7}]},
    ]
    since = adguard.parse_time("2026-12-15T15:10:00-05:00")
    out, newest = adguard.select_threats(entries, 7, since)
    assert out == [{"client": "192.168.18.8", "domain": "evil.example"}]
    assert newest == adguard.parse_time("2026-12-15T15:20:02.000000-05:00")


def test_run_cycle_sends_telegram_for_new_devices_and_threats(monkeypatch):
    sweeps = iter([[("192.168.18.8", "14:eb:b6:12:29:c8")],
                   [("192.168.18.8", "14:eb:b6:12:29:c8"), ("192.168.18.60", "14:eb:b6:00:00:02")]])
    monkeypatch.setattr(nm, "sweep_once", lambda: next(sweeps))

    async def no_refresh():
        return None
    monkeypatch.setattr(nm, "refresh_oui", no_refresh)
    calls = []

    async def fake_threats(name, since):
        calls.append(since)
        return ([{"client": "192.168.18.60", "domain": "phish.example"}] if len(calls) == 2 else []), 500.0 * len(calls)
    monkeypatch.setattr(adguard, "threat_blocks", fake_threats)
    sent = []

    async def notify(text):
        sent.append(text)

    assert run(nm.run_cycle(notify)) == {"devices": 1, "new": 0, "threats": 0}
    monkeypatch.setattr(nm, "LEARNING_SECONDS", 0)  # pretend the learning day is over
    import sqlite3
    with sqlite3.connect(nm.DATA_DIR / "network.db") as c:
        c.execute("UPDATE meta SET value = '1' WHERE key = 'learning_until'")
    assert run(nm.run_cycle(notify)) == {"devices": 2, "new": 1, "threats": 1}
    assert calls == [0.0, 500.0]  # resumes where the last check stopped
    assert len(sent) == 2 and "New device" in sent[0] and "phish.example" in sent[1]


def test_overview_api_merges_dns_counts(monkeypatch):
    from fastapi.testclient import TestClient
    from src.web import config
    from src.web.app import create_app

    nm.record_sweep([("192.168.18.8", "14:eb:b6:12:29:c8")], now=1000)

    async def fake_overview():
        return {"running": True, "protection_enabled": True, "dns_addresses": [], "queries": 10,
                "blocked": 2, "client_queries": {"192.168.18.8": 7, "192.168.18.145": 3}}
    monkeypatch.setattr(adguard, "overview", fake_overview)
    c = TestClient(create_app())
    r = c.get("/api/chatty/network/overview", headers={"X-API-Key": config.API_KEY}).json()
    assert r["devices"][0]["dns_queries"] == 7
    assert r["devices_using_dns"] == 1 and "client_queries" not in r["dns"]
    assert c.patch("/api/chatty/network/devices/not-a-mac", json={"label": "x"},
                   headers={"X-API-Key": config.API_KEY}).status_code == 400
