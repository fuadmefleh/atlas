"""Tests for web API key resolution (src/web/config.resolve_api_key).

Regression guard: the web server used to fall back to the literal key
"changeme" when CHATTY_WEB_API_KEY was unset, so a default deploy shipped a
publicly reachable dashboard with a known password.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.web.config import resolve_api_key


def test_raises_when_unset():
    with pytest.raises(RuntimeError, match="CHATTY_WEB_API_KEY"):
        resolve_api_key(None)


def test_raises_when_blank():
    with pytest.raises(RuntimeError, match="CHATTY_WEB_API_KEY"):
        resolve_api_key("   ")


def test_never_accepts_the_old_changeme_default():
    with pytest.raises(RuntimeError):
        resolve_api_key("changeme")


def test_returns_a_configured_key_unchanged():
    assert resolve_api_key("s3cr3t-random-value") == "s3cr3t-random-value"
