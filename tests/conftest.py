"""Shared pytest setup.

Provide a dashboard API key for the whole test session BEFORE any test module
imports src.web.config (which reads CHATTY_WEB_API_KEY at import time). Without
this, config.API_KEY would be None and every web test that sends the header, or
triggers the startup guard, would break. `setdefault` respects a key already
exported in the environment.
"""
import os

os.environ.setdefault("CHATTY_WEB_API_KEY", "test-api-key-not-a-real-secret")
