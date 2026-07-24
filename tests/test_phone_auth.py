"""Tests for Telegram phone-number authorization (src/core/config.is_phone_authorized).

Regression guard for the fail-open bug: with ALLOWED_PHONE_NUMBER unset, the old
`endswith` check authorized any user who shared a contact.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.core.config import is_phone_authorized


def test_denies_when_allowed_number_unset():
    # The core fail-open bug: no configured number must authorize nobody.
    assert is_phone_authorized("+15551234567", "") is False


def test_denies_when_allowed_number_is_whitespace_or_symbols_only():
    assert is_phone_authorized("+15551234567", "  ") is False
    assert is_phone_authorized("+15551234567", "+ -") is False


def test_authorizes_exact_match_ignoring_formatting():
    assert is_phone_authorized("+1 555-123-4567", "+15551234567") is True


def test_denies_when_supplied_number_is_a_suffix_of_allowed():
    # Old second clause `allowed.endswith(phone)` let a short number match.
    assert is_phone_authorized("4567", "+15551234567") is False


def test_denies_when_allowed_is_a_suffix_of_supplied():
    # Old first clause `phone.endswith(allowed)` let a bare local number match
    # any caller sharing the same trailing digits with a country code.
    assert is_phone_authorized("+15551234567", "5551234567") is False


def test_denies_different_number():
    assert is_phone_authorized("+15559999999", "+15551234567") is False
