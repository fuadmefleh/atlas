"""Tests for scripts/bootstrap.sh, the self-hosting setup wizard.

Driven as a subprocess in --dry-run --non-interactive mode: answers come from
BOOTSTRAP_* env vars and the generated .env is written to BOOTSTRAP_ENV_FILE,
so no Docker, ufw, or root access is touched.
"""
import os
import re
import stat
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BOOTSTRAP = REPO_ROOT / "scripts" / "bootstrap.sh"

HEX64 = re.compile(r"^[0-9a-f]{64}$")


def run_bootstrap(env_file: Path, **answers) -> subprocess.CompletedProcess:
    """Run bootstrap.sh in dry-run/non-interactive mode with the given answers."""
    env = {
        **os.environ,
        "BOOTSTRAP_ENV_FILE": str(env_file),
        "BOOTSTRAP_CHAT_PROVIDER": answers.get("provider", "openai"),
        "BOOTSTRAP_LLM_KEY": answers.get("llm_key", "sk-test-key"),
        "BOOTSTRAP_DOMAIN": answers.get("domain", ""),
        "BOOTSTRAP_TELEGRAM_TOKEN": answers.get("telegram_token", ""),
        "BOOTSTRAP_PHONE": answers.get("phone", ""),
        "BOOTSTRAP_ACME_EMAIL": answers.get("acme_email", ""),
        "BOOTSTRAP_RECONFIGURE": answers.get("reconfigure", "0"),
    }
    return subprocess.run(
        ["bash", str(BOOTSTRAP), "--dry-run", "--non-interactive"],
        capture_output=True, text=True, env=env, cwd=str(REPO_ROOT),
    )


def parse_env(env_file: Path) -> dict:
    result = {}
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        result[key.strip()] = value
    return result


def test_generates_64_hex_char_web_api_key(tmp_path):
    env_file = tmp_path / ".env"
    proc = run_bootstrap(env_file)
    assert proc.returncode == 0, proc.stderr
    assert HEX64.match(parse_env(env_file)["CHATTY_WEB_API_KEY"])


def test_generates_64_hex_char_whatsapp_secret(tmp_path):
    env_file = tmp_path / ".env"
    run_bootstrap(env_file)
    assert HEX64.match(parse_env(env_file)["WHATSAPP_BRIDGE_SECRET"])


def test_env_file_is_chmod_600(tmp_path):
    env_file = tmp_path / ".env"
    run_bootstrap(env_file)
    mode = stat.S_IMODE(env_file.stat().st_mode)
    assert mode == 0o600, f"expected 600, got {oct(mode)}"


def test_telegram_omitted_when_no_token(tmp_path):
    env_file = tmp_path / ".env"
    run_bootstrap(env_file, telegram_token="")
    env = parse_env(env_file)
    assert "TELEGRAM_BOT_TOKEN" not in env
    assert "ALLOWED_PHONE_NUMBER" not in env


def test_telegram_present_when_token_supplied(tmp_path):
    env_file = tmp_path / ".env"
    run_bootstrap(env_file, telegram_token="123:ABC", phone="+15551234567")
    env = parse_env(env_file)
    assert env["TELEGRAM_BOT_TOKEN"] == "123:ABC"
    assert env["ALLOWED_PHONE_NUMBER"] == "+15551234567"


def test_anthropic_provider_sets_only_anthropic_key(tmp_path):
    env_file = tmp_path / ".env"
    run_bootstrap(env_file, provider="anthropic", llm_key="sk-ant-xyz")
    env = parse_env(env_file)
    assert env["CHAT_PROVIDER"] == "anthropic"
    assert env["ANTHROPIC_API_KEY"] == "sk-ant-xyz"  # pragma: allowlist secret
    assert env.get("OPENAI_API_KEY", "") == ""


def test_domain_enables_tls_binding(tmp_path):
    env_file = tmp_path / ".env"
    run_bootstrap(env_file, domain="chatty.example.com", acme_email="me@example.com")
    env = parse_env(env_file)
    assert env["DOMAIN"] == "chatty.example.com"
    assert env["ACME_EMAIL"] == "me@example.com"
    # nginx must move off host :80 so it doesn't clash with Caddy's public :80.
    assert env["HTTP_PORT"] != "80"


def test_local_only_when_no_domain(tmp_path):
    env_file = tmp_path / ".env"
    run_bootstrap(env_file, domain="")
    env = parse_env(env_file)
    assert env.get("DOMAIN", "") == ""
    assert env.get("HTTP_BIND", "127.0.0.1") == "127.0.0.1"


def test_whatsapp_secret_never_printed_to_stdout(tmp_path):
    env_file = tmp_path / ".env"
    proc = run_bootstrap(env_file)
    secret = parse_env(env_file)["WHATSAPP_BRIDGE_SECRET"]
    assert secret not in proc.stdout


def test_web_api_key_printed_exactly_once(tmp_path):
    env_file = tmp_path / ".env"
    proc = run_bootstrap(env_file)
    key = parse_env(env_file)["CHATTY_WEB_API_KEY"]
    assert proc.stdout.count(key) == 1


def test_rerun_preserves_existing_secrets(tmp_path):
    env_file = tmp_path / ".env"
    run_bootstrap(env_file)
    first = parse_env(env_file)
    # Re-run without reconfigure: generated secrets must be preserved, not rerolled.
    run_bootstrap(env_file, reconfigure="0")
    second = parse_env(env_file)
    assert second["CHATTY_WEB_API_KEY"] == first["CHATTY_WEB_API_KEY"]
    assert second["WHATSAPP_BRIDGE_SECRET"] == first["WHATSAPP_BRIDGE_SECRET"]
