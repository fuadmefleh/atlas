# AdGuard DNS Resilience — Design

**Date:** 2026-12-16
**Status:** Awaiting approval

## Intent & why

AdGuard Home on this box (192.168.18.145) serves DNS for the whole house. If it
crashes, hangs, or won't come back up, every device in the house loses name
resolution — the internet "goes down" for everyone. We want two guarantees:

1. **The house keeps resolving DNS even while AdGuard is down** — unfiltered is
   acceptable during an outage; a few seconds of no-internet for the whole house
   is not.
2. **AdGuard heals itself** — when it hangs or crashes it comes back without
   anyone noticing or intervening, and we get told it happened.

## Scope (as the user chose)

- **Protect against AdGuard itself failing** (crash / hang / crash-loop / bad
  config), on **this machine only**. No second device, no new hardware.
- **During any AdGuard-down window, keep the house online with unfiltered DNS**
  rather than going dark.

### Non-goals / anti-goals

- **Not** protecting against the whole machine dying or the LAN going down —
  that needs a second always-on resolver + a router DNS change, which the user
  explicitly scoped out ("AdGuard hiccups only").
- **Not** changing the router or its DHCP/DNS settings. The router keeps
  pointing house DNS at 192.168.18.145. (A router change is the other scope and
  was declined.)
- **Not** adding new filtering, block-lists, or DNS features. This is purely
  about availability.
- Anti-goal: a "fix" that silently sends all house DNS to a public resolver even
  when AdGuard is healthy (the classic router-secondary-DNS leak). Filtering must
  be fully in force whenever AdGuard is up.

## Constraints

- AdGuard currently owns host `192.168.18.145:53` directly (host networking).
  Only one process can bind `:53`, so the resilience layer requires moving
  AdGuard off `:53` and putting the new front-end there.
- AdGuard's config (`data/adguard/conf/AdGuardHome.yaml`) is **root-owned,
  mode 0600**. Editing it requires the user to run the edit (sudo needs a
  password on this box — non-interactive sudo fails).
- The AdGuard container is a **manual `docker run`** (not in
  `docker-compose.yml`), `--restart=unless-stopped`, bind-mounts
  `data/adguard/{work,conf}`. Docker daemon is enabled on boot.
- `data/` is a symlink to `/mnt/data/chatty/data` (the 6TB drive). New config
  files live under `data/` like everything else.
- The `edgeworks-server` user can run `docker` without sudo (it's in the docker
  group) — confirmed (`docker ps` works). So the Atlas watchdog can
  `docker restart adguardhome` itself.
- Biometric/face and credential rules are unaffected (no faces, no secrets
  involved here).

## Approaches considered

**A. Watchdog only (rejected).** Atlas probes DNS; on failure it
`docker restart adguardhome` and alerts. Pure same-machine, nothing new on `:53`.
Rejected because it does **not** meet guarantee #1: while AdGuard is restarting
(or stuck in a crash-loop / won't start) the house has *no* DNS. Fails the
user's "keep internet up" choice.

**B. Front-end failover proxy (dnsdist) + watchdog (chosen).** A tiny, very
stable DNS front-end (dnsdist) owns `:53`; AdGuard moves to `127.0.0.1:5353`.
dnsdist health-checks AdGuard and routes all queries to it while healthy
(full filtering); the instant AdGuard stops answering, dnsdist routes to an
unfiltered public upstream and flips back automatically when AdGuard recovers.
The Atlas watchdog additionally restarts AdGuard and alerts, so filtering
returns on its own. Meets both guarantees, stays on one machine, no router
change, and the failover works even if Atlas or AdGuard is wedged (dnsdist does
its own health checks).

**C. Router secondary DNS + watchdog (rejected).** Hand clients a secondary DNS
of 1.1.1.1 via the router. Rejected: it's a router change (declined scope), and
clients query the secondary even when AdGuard is healthy → filtering leak
(hits the anti-goal).

**Chosen: B, with dnsdist as the front-end** (purpose-built for health-checked
DNS failover; config is declarative, no Lua needed).

## How it works

### Topology after the change

```
router (hands out DNS = 192.168.18.145)
            │
            ▼
   dnsdist  192.168.18.145:53   ◄── the only thing on :53
            │  firstAvailable policy, health-checked
    ┌───────┴─────────┐
    ▼ (order 1)        ▼ (order 2, only when AdGuard down)
 AdGuard            Cloudflare
 127.0.0.1:5353    1.1.1.1:53 / 1.0.0.1:53
 (filtered)        (unfiltered)
```

### dnsdist policy — `firstAvailable`

Both backends live in one pool, ordered:

- **order 1:** AdGuard at `127.0.0.1:5353`, with active health checks.
- **order 2:** Cloudflare `1.1.1.1` + `1.0.0.1`.

`firstAvailable` sends every query to the first *up* server in order. While
AdGuard's health check passes, 100% of queries go to AdGuard → full filtering,
no leak (satisfies the anti-goal). When AdGuard stops answering (crash =
connection refused, **or** hang = no response to the health probe), dnsdist
marks it down and queries fall through to Cloudflare → house stays online,
unfiltered. When AdGuard answers health checks again, it's marked up and
filtering resumes — automatically, no restart needed for failover.

Health check: dnsdist's built-in periodic probe (default: `a.root-servers.net A`
~every 1s), mark-down after a small number of consecutive failures (default 1;
we'll set `maxCheckFailures=2` to avoid flapping on a single dropped packet).

**Decision — fallback upstream:** Cloudflare `1.1.1.1`/`1.0.0.1` (default).
Alternative considered: the router `192.168.18.1`. Cloudflare chosen because
it's independent of local infra and reliably up; the trade-off is that during an
AdGuard outage, house queries briefly transit a public resolver unfiltered —
which is exactly the "keep internet up, unfiltered" behavior the user chose, and
only during an outage.

### AdGuard moves to 127.0.0.1:5353

Edit `AdGuardHome.yaml` `dns:` section — `port: 5353` and bind to loopback
(`bind_hosts: [127.0.0.1]`). The AdGuard **web UI stays on its current port**
unchanged (only the DNS listener moves). This is a root-owned-file edit → the
user runs it.

### Reproducibility — a dedicated DNS compose stack

Today AdGuard is a hand-typed `docker run` that nobody can reproduce. We codify
the DNS layer in a small, dedicated compose file so both containers are declared,
restart-policied, and reproducible:

- `dns/docker-compose.yml` (new): two services, both `network_mode: host`,
  `restart: unless-stopped`:
  - `dnsdist` (image `powerdns/dnsdist-19` or similar pinned tag),
    `container_name: dnsdist`, config bind-mounted from
    `data/dnsdist/dnsdist.conf` (read-only).
  - `adguardhome` with `container_name: adguardhome` so the name and the
    existing `data/adguard/{work,conf}` bind-mounts carry over unchanged — the
    watchdog's `docker restart adguardhome` keeps working.
- `data/dnsdist/dnsdist.conf` (new): the declarative config above. Lives under
  `data/` (the 6TB drive), gitignored like the rest of `data/`.

Migrating AdGuard from its manual `docker run` into this compose file is part of
the one-time cutover.

### Atlas watchdog

A background task in `chatty-web-server` (the existing FastAPI app already has a
background-task pattern for the eufy watcher). Loop:

- Every ~15s, probe AdGuard directly: resolve a canary name against
  `127.0.0.1:5353` (AdGuard's new DNS port), short timeout.
- On **N consecutive failures** (default 3 → ~45s), run
  `docker restart adguardhome` and send a Telegram alert
  ("AdGuard DNS not responding — restarting. House is on unfiltered fallback
  until it's back."). Send a recovery alert when probes pass again.
- **Backoff / anti-storm:** after a restart, wait a cooldown (e.g. 2 min) before
  probing counts toward another restart; cap restarts (e.g. ≤3 in 15 min) and if
  exceeded, stop restarting and send a "needs a human" alert instead of
  thrashing a crash-looping container.

The watchdog is the *healer* (brings filtering back + tells us); dnsdist is the
*failover* (keeps the house up instantly, independent of the watchdog).

### What's left to the builder

- Exact dnsdist directives/version tag and the canary domain for probes.
- Exact placement of the watchdog in the app's background-task startup, the
  Telegram send path (reuse existing alert helper), env knobs
  (probe interval, failure threshold, cooldown, restart cap) with sensible
  defaults.
- The cutover runbook (below) executed with the user present for the one brief
  DNS blip.

## One-time cutover (brief, planned DNS blip; done with user present)

1. Write `data/dnsdist/dnsdist.conf` and `dns/docker-compose.yml` (nothing
   started yet).
2. User edits `AdGuardHome.yaml`: DNS `port: 5353`, `bind_hosts: [127.0.0.1]`.
3. Stop the old manually-run `adguardhome`; bring up the compose stack
   (`adguardhome` on 127.0.0.1:5353 + `dnsdist` on 192.168.18.145:53).
   → short (seconds) house-DNS blip here.
4. Verify: `dig @192.168.18.145 example.com` (via dnsdist→AdGuard, filtered),
   `dig @127.0.0.1 -p 5353 example.com` (AdGuard direct), a known-blocked domain
   returns `0.0.0.0`, then simulate AdGuard down (`docker stop adguardhome`) and
   confirm `dig @192.168.18.145` still resolves (via Cloudflare), and that the
   watchdog restarts it + alerts.
5. Deploy the watchdog (restart `chatty-web-server`, verify health + no
   tracebacks).

## Risks

- **dnsdist becomes the new SPOF on `:53`.** Mitigated: dnsdist is far simpler
  and more stable than AdGuard (no web UI, no filter-list reloads), runs
  `restart=unless-stopped`, and is covered by the same Telegram alerting. It is
  still a single point — acceptable under the "same machine only" scope; true
  redundancy was the declined second-device option.
- **Privacy during outage:** house DNS transits Cloudflare unfiltered while
  AdGuard is down. This is the chosen behavior, bounded to outage windows.
- **One-time cutover blip:** seconds of house DNS downtime during step 3; done
  deliberately with the user present.
