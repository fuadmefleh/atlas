"""DNS watchdog: keep AdGuard answering, or get it restarted fast.

The house resolves DNS through dnsdist on :53, which already fails over to an
unfiltered upstream the instant AdGuard stops answering (see dns/dnsdist.conf).
That keeps the internet up but drops filtering. This watchdog is the *healer*:
it probes AdGuard directly on its loopback DNS port, and when AdGuard stops
answering it restarts the container so filtering comes back on its own — and
tells you on Telegram.

Guards against a thrash loop: after a restart it waits a cooldown, and if
AdGuard keeps dying past a cap it stops restarting and alerts for a human
instead of fighting a crash-loop.

Off by default (ATLAS_DNS_WATCHDOG). It is turned on only once AdGuard has been
moved off :53 to its loopback DNS port (the cutover); before that, probing the
loopback port would fail and the watchdog would restart a healthy AdGuard.
"""
import asyncio
import logging
import os
import random
import socket
import subprocess
import time

from src.managers.network_monitor import telegram_notify  # generic Telegram sender

logger = logging.getLogger(__name__)

# Decision outcomes.
NONE = "none"
RESTART = "restart"
GIVEUP = "giveup"
RECOVERED = "recovered"

CONTAINER = os.getenv("ADGUARD_CONTAINER", "adguardhome")
PROBE_HOST = os.getenv("DNS_WATCHDOG_PROBE_HOST", "127.0.0.1")
PROBE_PORT = int(os.getenv("DNS_WATCHDOG_PROBE_PORT", "5353"))  # AdGuard's loopback DNS port after cutover
PROBE_NAME = os.getenv("DNS_WATCHDOG_PROBE_NAME", "a.root-servers.net")
PROBE_TIMEOUT = float(os.getenv("DNS_WATCHDOG_PROBE_TIMEOUT", "2"))
INTERVAL = int(os.getenv("DNS_WATCHDOG_INTERVAL", "15"))
FAIL_THRESHOLD = int(os.getenv("DNS_WATCHDOG_FAIL_THRESHOLD", "3"))
COOLDOWN = int(os.getenv("DNS_WATCHDOG_COOLDOWN", "120"))
MAX_RESTARTS = int(os.getenv("DNS_WATCHDOG_MAX_RESTARTS", "3"))
WINDOW = int(os.getenv("DNS_WATCHDOG_WINDOW", "900"))

_RESTART_MSG = ("⚠️ AdGuard DNS stopped responding — restarting it now. The house is on "
                "unfiltered fallback DNS (internet works, no filtering) until it's back.")
_RECOVERED_MSG = "✅ AdGuard DNS is back up. Filtering restored."
_GIVEUP_MSG = ("🚨 AdGuard DNS keeps failing after repeated restarts — it needs a human. "
               "The house is on unfiltered fallback DNS (internet works, no filtering) "
               "until AdGuard is fixed.")


# ── restart-decision state machine ──────────────────────────────────────────────

class RestartDecider:
    """Turns a stream of probe results into restart / give-up / recovered actions.

    Pure and time-injected so it is fully testable without sockets or docker.
    """

    def __init__(self, fail_threshold=FAIL_THRESHOLD, cooldown=COOLDOWN,
                 max_restarts=MAX_RESTARTS, window=WINDOW):
        self.fail_threshold = fail_threshold
        self.cooldown = cooldown
        self.max_restarts = max_restarts
        self.window = window
        self.consecutive_failures = 0
        self.restart_times = []
        self.cooldown_until = 0.0
        self.down = False      # we have acted (restart/give-up) and not yet recovered
        self.gaveup = False    # give-up already alerted this outage

    def record(self, ok: bool, now: float) -> str:
        if ok:
            self.consecutive_failures = 0
            if self.down:
                self.down = False
                self.gaveup = False
                return RECOVERED
            return NONE

        self.consecutive_failures += 1
        if self.consecutive_failures < self.fail_threshold:
            return NONE
        if now < self.cooldown_until:
            return NONE  # a restart is still settling; don't pile on

        self.restart_times = [t for t in self.restart_times if now - t < self.window]
        if len(self.restart_times) >= self.max_restarts:
            self.down = True
            if not self.gaveup:
                self.gaveup = True
                return GIVEUP
            return NONE

        self.restart_times.append(now)
        self.cooldown_until = now + self.cooldown
        self.down = True
        return RESTART


# ── DNS probe (stdlib UDP; no dnspython) ────────────────────────────────────────

def _build_query(name: str, txid: int) -> bytes:
    """A minimal DNS A-record query packet."""
    header = bytes([
        (txid >> 8) & 0xFF, txid & 0xFF,
        0x01, 0x00,  # flags: standard query, recursion desired
        0x00, 0x01,  # qdcount = 1
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    ])
    qname = b"".join(bytes([len(p)]) + p.encode("ascii")
                     for p in name.rstrip(".").split(".")) + b"\x00"
    return header + qname + b"\x00\x01\x00\x01"  # qtype A, qclass IN


def _response_ok(data: bytes, txid: int) -> bool:
    """A well-formed DNS *response* with the matching transaction id = AdGuard answered."""
    if len(data) < 12:
        return False
    if ((data[0] << 8) | data[1]) != txid:
        return False
    flags = (data[2] << 8) | data[3]
    return bool(flags & 0x8000)  # QR bit: this is a response, not a query


def _probe_blocking(host: str, port: int, name: str, timeout: float) -> bool:
    txid = random.randint(0, 0xFFFF)
    query = _build_query(name, txid)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(timeout)
            s.sendto(query, (host, port))
            data, _ = s.recvfrom(512)
        return _response_ok(data, txid)
    except OSError:
        return False


async def probe() -> bool:
    return await asyncio.to_thread(_probe_blocking, PROBE_HOST, PROBE_PORT, PROBE_NAME, PROBE_TIMEOUT)


def restart_container(name: str) -> bool:
    try:
        r = subprocess.run(["docker", "restart", name], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            logger.error("docker restart %s failed: %s", name, r.stderr.strip())
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError) as e:
        logger.error("docker restart %s errored: %s", name, e)
        return False


# ── one cycle + loop ─────────────────────────────────────────────────────────────

async def run_once(decider: RestartDecider, *, now=None, probe=probe,
                   restart=restart_container, notify=telegram_notify) -> str:
    now = time.time() if now is None else now
    ok = await probe()
    action = decider.record(ok, now)
    if action == RESTART:
        await notify(_RESTART_MSG)
        await asyncio.to_thread(restart, CONTAINER)
    elif action == GIVEUP:
        await notify(_GIVEUP_MSG)
    elif action == RECOVERED:
        await notify(_RECOVERED_MSG)
    return action


async def scheduler_loop() -> None:
    if os.getenv("ATLAS_DNS_WATCHDOG", "off") != "on":
        return
    await asyncio.sleep(25)  # let the server (and DNS stack) finish starting
    decider = RestartDecider()
    while True:
        try:
            action = await run_once(decider)
            if action != NONE:
                logger.warning("dns watchdog: %s", action)
        except Exception:
            logger.exception("dns watchdog cycle failed")
        await asyncio.sleep(INTERVAL)
