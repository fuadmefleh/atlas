"""Shared pytest setup.

Provide a dashboard API key for the whole test session BEFORE any test module
imports src.web.config (which reads CHATTY_WEB_API_KEY at import time). Without
this, config.API_KEY would be None and every web test that sends the header, or
triggers the startup guard, would break. `setdefault` respects a key already
exported in the environment.
"""
import os

os.environ.setdefault("CHATTY_WEB_API_KEY", "test-api-key-not-a-real-secret")

# Keep test requests out of the real access log (data/security/access_log.db).
import tempfile  # noqa: E402

os.environ["ATLAS_ACCESS_LOG_DB"] = os.path.join(
    tempfile.mkdtemp(prefix="atlas-access-log-"), "access_log.db"
)

# Same for two-factor state (data/security/auth.db): tests must never enroll or
# create sessions against the real file.
os.environ["ATLAS_AUTH_DB"] = os.path.join(tempfile.mkdtemp(prefix="atlas-auth-"), "auth.db")

# Network monitor: never sweep the real LAN or touch data/network from tests.
os.environ["ATLAS_NETWORK_DIR"] = tempfile.mkdtemp(prefix="atlas-network-")
os.environ["ATLAS_NETWORK_MONITOR"] = "off"

# eufy cameras: never connect to the real eufy service or touch data/eufy.
os.environ["ATLAS_EUFY_DIR"] = tempfile.mkdtemp(prefix="atlas-eufy-")
os.environ["ATLAS_EUFY"] = "off"

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_auth_lockout():
    """Per-IP lockout counters live in process memory; every TestClient shares
    the peer 'testclient', so bad-key tests would otherwise lock each other out
    depending on which tests happen to run back to back."""
    from src.web import state
    state._auth_failures.clear()
    state._auth_locked_until.clear()
    yield
