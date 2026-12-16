"""DNS watchdog: restart-decision state machine, DNS probe packet, run_once wiring."""
import asyncio

from src.managers import dns_watchdog as wd


def run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ── RestartDecider ─────────────────────────────────────────────────────────────

def decider():
    return wd.RestartDecider(fail_threshold=3, cooldown=120, max_restarts=3, window=900)


def test_below_threshold_no_action():
    d = decider()
    assert d.record(False, 0) == wd.NONE
    assert d.record(False, 1) == wd.NONE  # 2 failures, threshold is 3


def test_restart_on_threshold():
    d = decider()
    d.record(False, 0)
    d.record(False, 1)
    assert d.record(False, 2) == wd.RESTART  # third consecutive failure


def test_no_restart_during_cooldown():
    d = decider()
    for t in (0, 1, 2):
        d.record(False, t)  # -> RESTART at t=2, cooldown until 122
    # still failing, but inside cooldown: give the restart time to take effect
    assert d.record(False, 30) == wd.NONE
    assert d.record(False, 60) == wd.NONE


def test_restart_again_after_cooldown():
    d = decider()
    for t in (0, 1, 2):
        d.record(False, t)  # RESTART at 2, cooldown until 122
    assert d.record(False, 200) == wd.RESTART  # cooldown elapsed, still down


def test_giveup_after_max_restarts():
    d = decider()
    # three restarts within the window, each after its cooldown
    for base in (0, 200, 400):
        for off in (0, 1, 2):
            d.record(False, base + off)
    # fourth failure burst: cap reached -> give up (alert once), then quiet
    assert d.record(False, 600) == wd.GIVEUP
    assert d.record(False, 601) == wd.NONE


def test_recovered_after_down_resets():
    d = decider()
    for t in (0, 1, 2):
        d.record(False, t)  # RESTART -> down
    assert d.record(True, 130) == wd.RECOVERED
    assert d.record(True, 131) == wd.NONE  # already up, no repeat
    # a fresh failure cycle can restart again
    assert d.record(False, 200) == wd.NONE
    assert d.record(False, 201) == wd.NONE
    assert d.record(False, 202) == wd.RESTART


def test_window_prunes_old_restarts():
    d = decider()
    # three restarts long ago (hits the cap, within their own window)
    for base in (0, 200, 400):
        for off in (0, 1, 2):
            d.record(False, base + off)
    assert d.record(False, 600) == wd.GIVEUP  # cap reached while all three are recent
    # much later, the three old restarts have aged out of the window, so a fresh
    # failure is allowed to restart again instead of staying given-up
    assert d.record(False, 5000) == wd.RESTART


# ── DNS probe packet ────────────────────────────────────────────────────────────

def test_build_query_header():
    q = wd._build_query("example.com", 0xABCD)
    assert q[0:2] == b"\xab\xcd"            # transaction id
    assert q[2] & 0x01                       # recursion desired
    assert q[4:6] == b"\x00\x01"            # qdcount = 1
    assert q.endswith(b"\x00\x01\x00\x01")  # qtype A, qclass IN


def test_response_ok_true():
    q = wd._build_query("example.com", 0x1234)
    resp = bytes([0x12, 0x34, 0x81, 0x80]) + q[4:]  # QR+RD+RA, NOERROR
    assert wd._response_ok(resp, 0x1234) is True


def test_response_ok_false_on_txid_mismatch():
    resp = bytes([0x99, 0x99, 0x81, 0x80, 0, 1, 0, 1, 0, 0, 0, 0])
    assert wd._response_ok(resp, 0x1234) is False


def test_response_ok_false_when_not_a_response():
    # QR bit clear -> it's a query, not an answer
    resp = bytes([0x12, 0x34, 0x01, 0x00, 0, 1, 0, 0, 0, 0, 0, 0])
    assert wd._response_ok(resp, 0x1234) is False


def test_response_ok_false_on_short():
    assert wd._response_ok(b"\x12\x34", 0x1234) is False


# ── run_once wiring ──────────────────────────────────────────────────────────────

class Spy:
    def __init__(self):
        self.msgs = []
        self.restarts = 0

    async def notify(self, text):
        self.msgs.append(text)

    def restart(self, name):
        self.restarts += 1
        return True


async def ok_probe():
    return True


async def bad_probe():
    return False


def test_run_once_noop_when_ok():
    d = decider()
    spy = Spy()
    action = run(wd.run_once(d, now=0, probe=ok_probe, restart=spy.restart, notify=spy.notify))
    assert action == wd.NONE
    assert spy.restarts == 0
    assert spy.msgs == []


def test_run_once_restarts_and_alerts():
    d = decider()
    spy = Spy()
    for t in (0, 1):
        run(wd.run_once(d, now=t, probe=bad_probe, restart=spy.restart, notify=spy.notify))
    action = run(wd.run_once(d, now=2, probe=bad_probe, restart=spy.restart, notify=spy.notify))
    assert action == wd.RESTART
    assert spy.restarts == 1
    assert len(spy.msgs) == 1 and "restart" in spy.msgs[0].lower()


def test_run_once_recovered_alerts():
    d = decider()
    spy = Spy()
    for t in (0, 1, 2):
        run(wd.run_once(d, now=t, probe=bad_probe, restart=spy.restart, notify=spy.notify))
    action = run(wd.run_once(d, now=130, probe=ok_probe, restart=spy.restart, notify=spy.notify))
    assert action == wd.RECOVERED
    assert any("back" in m.lower() for m in spy.msgs)
