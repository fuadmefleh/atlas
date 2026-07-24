"""Tests for provider-key validation (src/core/config.find_config_errors).

Regression guard: validate_config used to hard-require OPENAI_API_KEY even when
CHAT_PROVIDER was anthropic or local, and required a Telegram token even for a
dashboard-only deployment.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.core.config import find_config_errors


def test_openai_provider_requires_openai_key():
    errors = find_config_errors("openai", openai_api_key=None, anthropic_api_key=None)
    assert len(errors) == 1
    assert "OPENAI_API_KEY" in errors[0]


def test_openai_provider_ok_with_openai_key():
    assert find_config_errors("openai", openai_api_key="sk-x", anthropic_api_key=None) == []  # pragma: allowlist secret


def test_anthropic_provider_requires_anthropic_key_not_openai():
    # The bug: an anthropic deploy failed for lack of an OpenAI key it never uses.
    errors = find_config_errors("anthropic", openai_api_key=None, anthropic_api_key=None)
    assert len(errors) == 1
    assert "ANTHROPIC_API_KEY" in errors[0]


def test_anthropic_provider_ok_with_anthropic_key_and_no_openai_key():
    assert find_config_errors("anthropic", openai_api_key=None, anthropic_api_key="sk-ant") == []  # pragma: allowlist secret


def test_local_provider_requires_no_key():
    assert find_config_errors("local", openai_api_key=None, anthropic_api_key=None) == []
