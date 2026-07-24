#!/usr/bin/env bash
# Atlas self-hosting bootstrap wizard.
#
# Takes a fresh droplet (or any Ubuntu/Debian host) from a git clone to a
# running, secret-generating, optionally HTTPS-secured instance:
#
#     sudo ./scripts/bootstrap.sh
#
# It prompts for the few things it can't invent (LLM provider + key, optional
# domain, optional Telegram bot), generates the dashboard API key and WhatsApp
# bridge secret for you, writes a mode-600 .env, then brings the Docker stack up.
#
# Flags:
#   --non-interactive   Take answers from BOOTSTRAP_* env vars instead of prompts.
#   --dry-run           Only generate .env (to BOOTSTRAP_ENV_FILE or ./.env);
#                       skip all system changes (Docker install, ufw, compose up).
#                       Implies no root requirement - safe to run anywhere.
set -euo pipefail

# ── Configuration knobs (env-overridable; the wizard fills these interactively) ──
NON_INTERACTIVE=0
DRY_RUN=0
for arg in "$@"; do
	case "$arg" in
		--non-interactive) NON_INTERACTIVE=1 ;;
		--dry-run) DRY_RUN=1 ;;
		-h|--help) grep '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
		*) echo "Unknown argument: $arg" >&2; exit 2 ;;
	esac
done

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${BOOTSTRAP_ENV_FILE:-$REPO_ROOT/.env}"

# ANSI helpers (no-op when not a tty).
if [ -t 1 ]; then
	BOLD=$'\033[1m'; GREEN=$'\033[32m'; YELLOW=$'\033[33m'; RED=$'\033[31m'; RESET=$'\033[0m'
else
	BOLD=""; GREEN=""; YELLOW=""; RED=""; RESET=""
fi
say() { echo "${BOLD}$*${RESET}"; }
ok()  { echo "${GREEN}✓${RESET} $*"; }
warn(){ echo "${YELLOW}!${RESET} $*"; }
die() { echo "${RED}✗ $*${RESET}" >&2; exit 1; }

# ── Prompt helpers ──────────────────────────────────────────────────────────
# In --non-interactive mode, read the answer from the named env var instead of
# asking. `prompt VAR "question" [default]` sets global REPLY_VALUE.
prompt() {
	local var="$1" question="$2" default="${3:-}"
	if [ "$NON_INTERACTIVE" = "1" ]; then
		REPLY_VALUE="${!var:-$default}"
		return
	fi
	local shown="$question"
	[ -n "$default" ] && shown="$question [$default]"
	read -r -p "$shown: " REPLY_VALUE || REPLY_VALUE=""
	[ -z "$REPLY_VALUE" ] && REPLY_VALUE="$default"
}

gen_secret() { openssl rand -hex 32; }

# ── Preflight (skipped entirely in dry-run) ─────────────────────────────────
preflight() {
	[ "$DRY_RUN" = "1" ] && return 0

	[ "$(id -u)" = "0" ] || die "Run as root (sudo ./scripts/bootstrap.sh) - it installs Docker and configures the firewall."

	if [ -r /etc/os-release ]; then
		# shellcheck disable=SC1091  # runtime-provided, not available at lint time
		. /etc/os-release
		case "${ID:-}" in
			ubuntu|debian) ok "Detected ${PRETTY_NAME:-$ID}" ;;
			*) warn "Untested OS '${ID:-unknown}'; proceeding, but Docker install may need manual steps." ;;
		esac
	fi

	local mem_kb mem_gb
	mem_kb="$(awk '/MemTotal/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)"
	mem_gb=$(( mem_kb / 1024 / 1024 ))
	if [ "$mem_gb" -lt 2 ]; then
		warn "Only ${mem_gb}GB RAM detected; 2GB+ recommended (4GB if enabling face recognition)."
	fi

	if ! command -v docker >/dev/null 2>&1; then
		say "Installing Docker..."
		curl -fsSL https://get.docker.com | sh || die "Docker install failed."
	fi
	docker compose version >/dev/null 2>&1 || die "Docker Compose v2 is required (comes with a current Docker install)."
	ok "Docker is available."
}

# ── Gather answers ──────────────────────────────────────────────────────────
gather() {
	prompt BOOTSTRAP_DOMAIN "Domain for HTTPS (blank = local-only, no TLS)" ""
	DOMAIN="$REPLY_VALUE"

	if [ -n "$DOMAIN" ]; then
		prompt BOOTSTRAP_ACME_EMAIL "Email for Let's Encrypt expiry notices (optional)" ""
		ACME_EMAIL="$REPLY_VALUE"
	else
		ACME_EMAIL=""
	fi

	prompt BOOTSTRAP_CHAT_PROVIDER "LLM provider (openai / anthropic / local)" "openai"
	CHAT_PROVIDER="$REPLY_VALUE"
	case "$CHAT_PROVIDER" in
		openai|anthropic|local) ;;
		*) die "Unknown provider '$CHAT_PROVIDER' (expected openai, anthropic, or local)." ;;
	esac

	LLM_KEY=""
	if [ "$CHAT_PROVIDER" != "local" ]; then
		prompt BOOTSTRAP_LLM_KEY "API key for $CHAT_PROVIDER" ""
		LLM_KEY="$REPLY_VALUE"
		[ -n "$LLM_KEY" ] || die "An API key is required for the $CHAT_PROVIDER provider."
	fi

	prompt BOOTSTRAP_TELEGRAM_TOKEN "Telegram bot token (blank to skip - dashboard only)" ""
	TELEGRAM_TOKEN="$REPLY_VALUE"

	PHONE=""
	if [ -n "$TELEGRAM_TOKEN" ]; then
		prompt BOOTSTRAP_PHONE "Your phone number, full international form (e.g. +15551234567)" ""
		PHONE="$REPLY_VALUE"
	fi
}

# Read an existing value from the current .env (empty string if absent).
existing_env() {
	local key="$1"
	[ -f "$ENV_FILE" ] || { echo ""; return; }
	sed -n "s/^${key}=//p" "$ENV_FILE" | head -n1
}

# ── Write .env ──────────────────────────────────────────────────────────────
write_env() {
	# Preserve generated secrets on re-run unless explicitly reconfiguring, so a
	# second run never silently rerolls credentials (and invalidates sessions).
	local reconfigure="${BOOTSTRAP_RECONFIGURE:-0}"
	local web_key wa_secret existing_web existing_wa
	existing_web="$(existing_env CHATTY_WEB_API_KEY)"
	existing_wa="$(existing_env WHATSAPP_BRIDGE_SECRET)"
	if [ "$reconfigure" != "1" ] && [ -n "$existing_web" ]; then
		web_key="$existing_web"
	else
		web_key="$(gen_secret)"
	fi
	if [ "$reconfigure" != "1" ] && [ -n "$existing_wa" ]; then
		wa_secret="$existing_wa"
	else
		wa_secret="$(gen_secret)"
	fi

	# HTTP exposure: local-only by default; a domain publishes 80/443 via Caddy
	# and moves nginx's optional host port off 80 to avoid the clash.
	local http_bind http_port
	if [ -n "$DOMAIN" ]; then
		http_bind="127.0.0.1"
		http_port="8080"
	else
		http_bind="127.0.0.1"
		http_port="80"
	fi

	umask 077
	{
		echo "# Generated by scripts/bootstrap.sh. See .env.example for every optional"
		echo "# variable and its documentation - this file holds only what was configured."
		echo ""
		echo "CHAT_PROVIDER=$CHAT_PROVIDER"
		case "$CHAT_PROVIDER" in
			openai)    echo "OPENAI_API_KEY=$LLM_KEY" ;;
			anthropic) echo "ANTHROPIC_API_KEY=$LLM_KEY" ;;
			local)     echo "# CHAT_PROVIDER=local: set LOCAL_LLM_BASE_URL/LOCAL_LLM_MODEL below."
			           echo "LOCAL_LLM_BASE_URL=" ;;
		esac
		echo ""
		echo "# Dashboard auth - the only thing protecting the web UI."
		echo "CHATTY_WEB_API_KEY=$web_key"
		echo ""
		if [ -n "$TELEGRAM_TOKEN" ]; then
			echo "TELEGRAM_BOT_TOKEN=$TELEGRAM_TOKEN"
			echo "ALLOWED_PHONE_NUMBER=$PHONE"
			echo ""
		fi
		echo "# WhatsApp bridge secret (used only if you enable the whatsapp profile)."
		echo "WHATSAPP_BRIDGE_SECRET=$wa_secret"
		if [ -n "$DOMAIN" ]; then
			echo ""
			echo "# HTTPS front door (Caddy, tls profile)."
			echo "DOMAIN=$DOMAIN"
			echo "ACME_EMAIL=$ACME_EMAIL"
			echo "HTTP_BIND=$http_bind"
			echo "HTTP_PORT=$http_port"
		fi
	} > "$ENV_FILE"
	chmod 600 "$ENV_FILE"

	# Export for the bring-up step.
	GENERATED_WEB_KEY="$web_key"
}

# ── Bring the stack up (skipped in dry-run) ─────────────────────────────────
bring_up() {
	[ "$DRY_RUN" = "1" ] && return 0
	cd "$REPO_ROOT"

	local profiles=()
	[ -n "$DOMAIN" ] && profiles+=(--profile tls)

	if [ -n "$DOMAIN" ]; then
		# ufw: allow SSH + HTTP/HTTPS. HTTP (80) is needed for the ACME challenge.
		if command -v ufw >/dev/null 2>&1; then
			ufw allow 22/tcp >/dev/null 2>&1 || true
			ufw allow 80/tcp >/dev/null 2>&1 || true
			ufw allow 443/tcp >/dev/null 2>&1 || true
			ok "Firewall: allowed 22, 80, 443."
		fi
		say "Starting stack with HTTPS for $DOMAIN..."
		if ! docker compose "${profiles[@]}" up -d --build; then
			warn "TLS bring-up failed. Falling back to local-only (no public exposure)."
			fallback_local
			return
		fi
		ok "Up at https://$DOMAIN"
	else
		if command -v ufw >/dev/null 2>&1; then
			ufw allow 22/tcp >/dev/null 2>&1 || true
			ok "Firewall: allowed 22 only (dashboard stays on localhost)."
		fi
		say "Starting stack (local-only)..."
		docker compose up -d --build || die "Stack failed to start."
		print_tunnel_hint
	fi
}

# Rewrite .env to drop the domain/public exposure, then start local-only.
fallback_local() {
	sed -i '/^DOMAIN=/d; /^ACME_EMAIL=/d; /^HTTP_PORT=/d' "$ENV_FILE"
	grep -q '^HTTP_BIND=' "$ENV_FILE" || echo "HTTP_BIND=127.0.0.1" >> "$ENV_FILE"
	docker compose up -d --build || die "Local-only stack failed to start."
	print_tunnel_hint
}

print_tunnel_hint() {
	local ip; ip="$(hostname -I 2>/dev/null | awk '{print $1}')"
	say "Dashboard is bound to localhost only. Reach it over an SSH tunnel:"
	echo "    ssh -L 8016:localhost:8016 root@${ip:-YOUR_SERVER_IP}"
	echo "    then open http://localhost:8016/"
}

# ── Summary ─────────────────────────────────────────────────────────────────
summary() {
	echo ""
	say "Setup complete."
	echo "  .env written to: $ENV_FILE (mode 600)"
	echo "  ${BOLD}Dashboard API key:${RESET} ${GREEN}${GENERATED_WEB_KEY}${RESET}"
	echo "  (store it now - it is your dashboard login and is not shown again)"
	if [ -n "${DOMAIN:-}" ]; then
		echo "  URL: https://$DOMAIN"
	fi
	echo ""
	echo "Optional integrations (WhatsApp, Gmail, LinkedIn, etc.) are configured"
	echo "afterward - see docs/DEPLOY.md."
}

main() {
	preflight
	gather
	write_env
	ok ".env generated."
	bring_up
	summary
}

main
