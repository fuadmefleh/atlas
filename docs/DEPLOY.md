# Deploying Atlas on a cloud VM (DigitalOcean & friends)

This guide takes you from a fresh Ubuntu droplet to a running, HTTPS-secured
Atlas instance. It targets DigitalOcean but works on any Ubuntu/Debian VPS.

> Atlas is **single-user by design** — one owner, one API key, one authorized
> Telegram number. It is not built for multi-tenant or public sign-up use. See
> [SECURITY.md](../SECURITY.md).

## 1. Pick a droplet size

| Configuration | Minimum droplet |
|---|---|
| Default (face recognition **off**) | 2 GB RAM / 2 vCPU |
| With face recognition (`INSTALL_FACE_RECOGNITION=true`) | 4 GB RAM — dlib compiles from source and Vite builds concurrently |

A 1 GB droplet will OOM during the first build. Give the volume at least 25 GB;
the SQLite databases and media under `data/` grow over time.

## 2. One-command setup

SSH in as root, then:

```bash
git clone https://github.com/<your-fork>/atlas.git
cd atlas
# Inspect the script first (recommended), then run it:
less scripts/bootstrap.sh
sudo ./scripts/bootstrap.sh
```

The wizard installs Docker if needed, then prompts for:

- **Domain** — blank for local-only (SSH-tunnel access); a hostname enables
  automatic HTTPS via Caddy. Point the domain's DNS `A` record at the droplet IP
  **before** running, so the Let's Encrypt challenge can succeed.
- **LLM provider + key** — `openai`, `anthropic`, or `local` (an
  OpenAI-compatible server you host).
- **Telegram bot token** — optional. Blank runs the web dashboard only. Get one
  from [@BotFather](https://t.me/BotFather).
- **Phone number** — the single number authorized to use the bot (full
  international form, e.g. `+15551234567`).

It generates the dashboard API key and WhatsApp bridge secret for you, writes a
mode-`600` `.env`, and brings the stack up. **The dashboard API key is printed
once at the end — save it.** It is your dashboard login and is not recoverable
(re-running with reconfigure mints a new one).

> **On `curl … | sudo bash`:** prefer cloning and reading the script over piping
> a remote script straight into a root shell. The one-liner is a convenience,
> not the recommended path.

## 3. What you get

Reachable results:

- **With a domain:** `https://your-domain` — Caddy terminates TLS and renews the
  cert automatically; the firewall allows 22/80/443.
- **Local-only:** the dashboard binds to `127.0.0.1`. Reach it with an SSH
  tunnel and open `http://localhost:8016/`:

  ```bash
  ssh -L 8016:localhost:8016 root@YOUR_SERVER_IP
  ```

If TLS issuance fails (e.g. DNS not yet propagated), bootstrap falls back to
local-only rather than leaving an unencrypted dashboard on a public port.

## 4. Post-install: integrations that need a browser

Some integrations can't be completed over SSH — finish them from the dashboard
once it's up:

- **Gmail** — OAuth. Provide `skills/gmail/credentials.json` (a Google Cloud
  OAuth client) and set `GMAIL_OAUTH_REDIRECT_URI` in `.env` to
  `https://your-domain/api/chatty/gmail/callback`, then complete the consent
  flow from the dashboard. See [skills/gmail/gmail.md](../skills/gmail/gmail.md).
- **LinkedIn** — paste the `li_at` + `JSESSIONID` cookies on the Settings page
  (unofficial, read-only).
- **WhatsApp** — see [whatsapp-bridge/README.md](../whatsapp-bridge/README.md).
  Enable the profile and scan the QR:

  ```bash
  docker compose --profile whatsapp up -d
  ```

## 5. Optional profiles

```bash
docker compose --profile searxng up -d    # self-hosted web search
docker compose --profile whatsapp up -d    # WhatsApp bridge (needs the secret)
docker compose --profile whisperx up -d    # local diarizing STT (scaffold)
```

To enable face recognition, rebuild with the build arg:

```bash
docker compose build --build-arg INSTALL_FACE_RECOGNITION=true
docker compose up -d
```

## 6. Backups

Everything stateful lives under `data/` (SQLite DBs, media, sessions) and
`memory/`, plus the two named Docker volumes `whatsapp_data` (WhatsApp session)
and `caddy_data` (TLS certs). Back up the repo directory and those volumes:

```bash
tar czf atlas-backup-$(date +%F).tar.gz data/ memory/ .env
docker run --rm -v chatty_whatsapp_data:/v -v "$PWD":/b alpine \
  tar czf /b/whatsapp_data-backup.tar.gz -C /v .
```

Keep `.env` out of any repository — it holds your keys and secrets.

## 7. Upgrades

```bash
git pull
docker compose up -d --build
```

Only pin `INSTALL_FACE_RECOGNITION=true` on the rebuild if you use it. After
upgrading, confirm the backend is healthy:

```bash
curl -s http://127.0.0.1:8016/api/chatty/health
```

## Troubleshooting

- **Dashboard won't start** — the web server refuses to boot without
  `CHATTY_WEB_API_KEY` set (this is intentional). Check it exists in `.env`.
- **Cert not issued** — confirm DNS `A` record points at the droplet and ports
  80/443 are open; Caddy needs port 80 reachable for the ACME challenge.
- **Telegram bot ignores you** — `ALLOWED_PHONE_NUMBER` must be your full
  international number; authorization is an exact match, not a suffix.
