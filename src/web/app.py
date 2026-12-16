"""FastAPI app factory for the Atlas web API."""
import asyncio
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from src.core.skills_manager import SkillsManager
from src.managers import blog_writer, linkedin_writer, network_monitor, eufy, dns_watchdog
from src.web import access_log, config, state
from src.web.routers import (
    audio,
    blog,
    chat_media,
    chat_ws,
    code_browser,
    gmail,
    global_watch,
    health,
    imagegen,
    insights,
    linkedin,
    linkedin_posts,
    network,
    media,
    memory_wiki,
    notes,
    png_stamp,
    reminders,
    requests as requests_router,
    s2v,
    sessions,
    system,
    taste_audit,
    cameras,
    transcriptions,
    two_factor_auth,
    trending,
    video_production,
    watchlist,
    webcam,
    whatsapp,
    worldmap,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Refuse to serve an unprotected dashboard. Guards the
    # `uvicorn chatty_web_server:app` path too, not just `python chatty_web_server.py`.
    config.require_api_key_configured()
    state.skills_manager = SkillsManager()
    await state.skills_manager.load_skills()
    print(f"[chatty-web] Loaded {len(state.skills_manager.skills)} skills")
    print(f"[chatty-web] Listening on port {config.PORT}")
    # Autonomous blog writer. Generates review drafts on an interval; no-ops if
    # the blog API token is not configured.
    blog_task = asyncio.create_task(blog_writer.scheduler_loop())
    # LinkedIn idea queue top-up. Only generates *ideas* on an interval; drafting
    # a post is always a deliberate user action. Copy-paste only, no LinkedIn API.
    linkedin_ideas_task = asyncio.create_task(linkedin_writer.scheduler_loop())
    # Home network watch: ARP sweep for new devices + AdGuard threat blocks,
    # alerting on Telegram. See src/managers/network_monitor.py.
    network_task = asyncio.create_task(network_monitor.scheduler_loop())
    # eufy cameras: persistent connection to eufy-security-ws for events +
    # waking battery cameras. See src/managers/eufy.py.
    eufy_task = asyncio.create_task(eufy.scheduler_loop())
    # DNS watchdog: restarts AdGuard when it stops answering DNS (dnsdist keeps
    # the house online on unfiltered fallback meanwhile). Off until the cutover
    # moves AdGuard off :53. See src/managers/dns_watchdog.py.
    dns_watchdog_task = asyncio.create_task(dns_watchdog.scheduler_loop())
    yield
    network_task.cancel()
    eufy_task.cancel()
    dns_watchdog_task.cancel()
    blog_task.cancel()
    linkedin_ideas_task.cancel()


def create_app() -> FastAPI:
    app = FastAPI(title="Atlas Web API", version="1.0.0", lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def log_access(request: Request, call_next):
        # Every API request goes to the access log (Security page). Preflight
        # OPTIONS requests carry no key and say nothing about who's calling.
        if request.method == "OPTIONS":
            return await call_next(request)
        started = time.monotonic()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            access_log.record_request("atlas", request, status, int((time.monotonic() - started) * 1000))

    for router_module in (
        health, notes, transcriptions, audio, media, chat_media, watchlist, insights,
        reminders, requests_router, video_production, trending, webcam, memory_wiki,
        code_browser, system, gmail, whatsapp, linkedin, sessions, chat_ws, taste_audit,
        png_stamp, blog, global_watch, linkedin_posts, s2v, imagegen, worldmap, two_factor_auth, network,
        cameras,
    ):
        app.include_router(router_module.router)

    return app
