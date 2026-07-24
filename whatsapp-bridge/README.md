# whatsapp-bridge

A small Node sidecar that holds a live [Baileys](https://github.com/WhiskeySockets/Baileys)
WhatsApp Web session and exposes it to the Atlas Python backend over a
secret-gated local HTTP API. Baileys only exists in JS, so the session runs in
its own process; `skills/whatsapp_messages/whatsapp_bridge_client.py` is the only
thing on the Python side that talks to it (mirrors how the Gmail skill wraps its
own integration).

The API can **read your messages and send them on your behalf**, so it refuses
to start without `WHATSAPP_BRIDGE_SECRET`, and every request must present that
secret in the `X-Bridge-Secret` header.

## Configuration

Read from the repo-root `.env` (bare-metal) or the container environment (Docker):

| Variable | Default | Purpose |
|---|---|---|
| `WHATSAPP_BRIDGE_SECRET` | *(required)* | Shared secret gating the API. Generate with `openssl rand -hex 32`. Must match `WHATSAPP_BRIDGE_SECRET` on the Python side. |
| `WHATSAPP_BRIDGE_PORT` | `8017` | Port the HTTP API listens on. |
| `WHATSAPP_BRIDGE_HOST` | `127.0.0.1` | Bind host. The container sets `0.0.0.0`; leave the default on bare-metal to keep the API off the network. |
| `WHATSAPP_AUTH_DIR` | `../data/whatsapp_auth` | Baileys multi-file auth state (the logged-in session). |
| `WHATSAPP_DB_PATH` | `../data/whatsapp_messages.db` | SQLite message store. |

## Running

### Docker (recommended)

It's an opt-in compose profile — enable it and scan the QR from the dashboard's
WhatsApp page (or `GET /qr`):

```bash
docker compose --profile whatsapp up -d
```

The container is **never published to the host**; the Python services reach it
by service name (`http://whatsapp-bridge:8017`) on the internal network. Session
and message data persist in the `whatsapp_data` named volume, so a rebuild does
not force a re-scan.

### Bare-metal

```bash
cd whatsapp-bridge
npm ci
node index.js   # binds 127.0.0.1:8017 by default
```

## Endpoints

All require the `X-Bridge-Secret` header.

- `GET /status` → `{status: disconnected|qr_pending|connected, phone}`
- `GET /qr` → current login QR (when pairing)
- `GET /contacts`, `GET /chats` → list contacts / chats
- `GET /messages/recent`, `GET /messages/search`,
  `GET /messages/contact/:name`, `GET /messages/thread/:jid` → read messages
- `POST /chats/:jid/read` → mark a thread read
- `POST /send` → send a message
- `POST /logout` → drop the session and re-pair

## Security

This is an **unofficial** use of WhatsApp Web via Baileys, not an official API.
Treat it as you would your logged-in phone: the session file in `WHATSAPP_AUTH_DIR`
is equivalent to being logged in. Autonomous auto-replies (when enabled) are
hard-capped per chat per day by `WHATSAPP_AUTO_REPLY_DAILY_LIMIT`.
