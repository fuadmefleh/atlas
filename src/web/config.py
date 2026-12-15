"""Env-derived constants for the Atlas web API.

Deliberately separate from src/core/config.py, which is the Telegram bot's
own config module - the web server has always read its own env vars
independently (see WEB_USER_ID being duplicated in both places so
heartbeat_manager.py can scope per-user work without importing this
package). Not unifying that pre-existing duplication here to avoid
behavior changes outside the scope of this refactor.
"""
import os
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

def resolve_api_key(raw):
    """Return a usable dashboard API key or raise with actionable guidance.

    There is deliberately no default: the API key is the only thing gating the
    dashboard, so an unset (or placeholder) value must stop the server from
    starting rather than silently ship a known credential.
    """
    if not raw or not raw.strip():
        raise RuntimeError(
            "CHATTY_WEB_API_KEY is not set. Set it to a long random secret "
            "(e.g. `openssl rand -hex 32`) before starting the web server - "
            "it is the only thing protecting the dashboard."
        )
    if raw.strip() == "changeme":
        raise RuntimeError(
            "CHATTY_WEB_API_KEY is still the placeholder 'changeme'. Replace it "
            "with a long random secret (e.g. `openssl rand -hex 32`)."
        )
    return raw


# May be None at import; the value is validated at server startup (see
# require_api_key_configured() and chatty_web_server.py) so importing the app
# for tests or tooling never requires the secret to be present.
API_KEY = os.getenv("CHATTY_WEB_API_KEY")


def require_api_key_configured():
    """Validate CHATTY_WEB_API_KEY at server startup; raises if unusable."""
    resolve_api_key(API_KEY)
WEB_USER_ID = os.getenv("WEB_USER_ID", "")
REMINDERS_DIR = PROJECT_ROOT / "reminders"
MEMORY_DIR = PROJECT_ROOT / "memory"
PORT = int(os.getenv("CHATTY_WEB_PORT", "8016"))

# ── Atlas blog ("Notes by Atlas") ───────────────────────────────────────────
# The chatty-notes-api sidecar (Docker, localhost) hard-scopes the agent to its
# own publication. The scheduled writer only ever creates drafts; nothing here
# publishes without a human approve action.
BLOG_API_URL = os.getenv("BLOG_API_URL", "http://127.0.0.1:3210")
BLOG_API_TOKEN = os.getenv("AGENT_API_TOKEN", "")
BLOG_WRITE_INTERVAL_HOURS = int(os.getenv("BLOG_WRITE_INTERVAL_HOURS", "72"))  # ~every 3 days
BLOG_STATE_FILE = PROJECT_ROOT / "data" / "blog_state.json"
# Rejected drafts are deleted from the sidecar, so their learning signal (title,
# excerpt, optional reason) is persisted here and fed back into generation.
BLOG_REJECTIONS_FILE = PROJECT_ROOT / "data" / "blog_rejections.json"
# How many recent rejections get injected into the generation prompt.
BLOG_REJECTION_CONTEXT_COUNT = int(os.getenv("BLOG_REJECTION_CONTEXT_COUNT", "10"))
# Grounding: posts are anchored in recent world-watch insights (the Insights
# page), not free AI-introspection. Only insights at/above this significance are
# eligible, and at most this many recent ones are offered to the writer.
BLOG_INSIGHT_MIN_SIGNIFICANCE = int(os.getenv("BLOG_INSIGHT_MIN_SIGNIFICANCE", "3"))
BLOG_INSIGHT_CONTEXT_COUNT = int(os.getenv("BLOG_INSIGHT_CONTEXT_COUNT", "12"))

# ── LinkedIn post writer ("Posts by Atlas") ─────────────────────────────────
# A copy-paste-only assistant: Atlas learns the user's voice from pasted example
# posts, keeps a queue of suggested ideas (drawn from the insights engine, a
# topics list, and free ideation), and drafts full posts in that voice. Nothing
# here ever touches LinkedIn's API - drafts are copied out by hand, so this is
# independent of the read-only cookie integration and its session expiry.
LINKEDIN_STYLE_FILE = PROJECT_ROOT / "data" / "linkedin_style.json"
LINKEDIN_TOPICS_FILE = PROJECT_ROOT / "data" / "linkedin_topics.json"
LINKEDIN_IDEAS_FILE = PROJECT_ROOT / "data" / "linkedin_ideas.json"
LINKEDIN_DRAFTS_FILE = PROJECT_ROOT / "data" / "linkedin_drafts.json"
LINKEDIN_POSTS_STATE_FILE = PROJECT_ROOT / "data" / "linkedin_posts_state.json"
# How often the background scheduler tops the idea queue up, and the size it
# tries to keep the queue at before it bothers generating more.
LINKEDIN_IDEA_INTERVAL_HOURS = int(os.getenv("LINKEDIN_IDEA_INTERVAL_HOURS", "24"))
LINKEDIN_IDEA_QUEUE_TARGET = int(os.getenv("LINKEDIN_IDEA_QUEUE_TARGET", "8"))

# ── Talking Video (WAN 2.2 S2V on ComfyUI @ manchubox) ──────────────────────
# ComfyUI runs on-demand behind comfy-launcher on the GPU box; Atlas calls the
# launcher's /ensure-up, then talks to ComfyUI directly. See deploy/manchubox/.
COMFY_LAUNCHER_URL = os.getenv("COMFY_LAUNCHER_URL", "http://192.168.18.150:8189")
COMFY_URL = os.getenv("COMFY_URL", "http://192.168.18.150:8188")
# Video length now scales with the audio: s2v_api adds one 77-frame
# WanSoundImageToVideoExtend stage (~4.8 s) per chunk. The cap bounds generation
# time (each chunk is a full diffusion pass) and VAE-decode memory, not the
# graph. ~60 s ~= 13 chunks.
S2V_MAX_AUDIO_SECONDS = int(os.getenv("S2V_MAX_AUDIO_SECONDS", "60"))
S2V_DEFAULT_RESOLUTION = os.getenv("S2V_DEFAULT_RESOLUTION", "384")
# Label -> (width, height) for the WanSoundImageToVideo node. WAN 2.2 S2V's
# full 3D video attention over a 77-frame chunk is very VRAM-hungry: 512x512
# peaks the RTX A6000's 48 GB and OOMs intermittently at the KSampler, so the
# options are capped at 448 to leave real headroom.
S2V_RESOLUTIONS = {
    "384": (384, 384),
    "448": (448, 448),
}
S2V_JOBS_DIR = PROJECT_ROOT / "data" / "s2v_jobs"
S2V_SUBJECTS_DIR = PROJECT_ROOT / "data" / "s2v_subjects"

# ── Image Generation (FLUX.2 [klein] on ComfyUI @ manchubox) ────────────────
# Same on-demand ComfyUI as S2V (COMFY_LAUNCHER_URL / COMFY_URL above).
#
# A render does NOT normally claim the whole GPU. imagegen_api only sends
# {"exclusive_gpu": true} above EXCLUSIVE_GPU_PIXEL_THRESHOLD (2 MP), which no
# resolution offered below reaches — so in practice every configured size runs
# alongside the resident LLM and chat stays up. See imagegen_api's own table.
#
# Measured end-to-end 2026-08-19 at 1024x1024, resident vLLM (Qwen3.6-27B-AWQ,
# --gpu-memory-utilization 0.70, ~36 GB): peak 38.8 GB of 49.1, ~9.8 GB still
# free, llama_paused never set, 41s including ComfyUI cold start. The reason the
# footprint is so much smaller than the model sizes below suggest is
# COMFY_EXTRA_ARGS' `--reserve-vram 12`, which forces most weights out to system
# RAM. That is also why a render takes ~37s warm rather than single digits.
IMAGEGEN_DEFAULT_RESOLUTION = os.getenv("IMAGEGEN_DEFAULT_RESOLUTION", "1024x1024")
# Label -> (width, height) for EmptyFlux2LatentImage / Flux2Scheduler. Sizes are a
# hard allowlist: routers/imagegen.py rejects anything else with a 400, and callers
# (e.g. SpeqForge's services/imagegen.py) deliberately do not fall back on a 400,
# so an unlisted size is a hard failure rather than a slow success. Adding one means
# changing both sides. Unpaused headroom is what the measurement above covers;
# non-offloaded the stack would be ~18 GB (klein-9b fp8 ~9 GB + Qwen3-8B fp8
# encoder ~8.5 GB + VAE).
IMAGEGEN_RESOLUTIONS = {
    "1024x1024": (1024, 1024),
    "1024x1536": (1024, 1536),
    "1536x1024": (1536, 1024),
}
IMAGEGEN_JOBS_DIR = PROJECT_ROOT / "data" / "imagegen_jobs"
IMAGEGEN_SUBJECTS_DIR = PROJECT_ROOT / "data" / "imagegen_subjects"

# ── World Map (/world-map) ──────────────────────────────────────────────────
# Renders geolocated events from public data APIs (USGS, NASA EONET/FIRMS,
# OpenSky, WAQI, ACLED). Keyless sources are live by default; key-gated layers
# stay disabled until their env var is set (read from the environment at request
# time by src/managers/worldmap/). Set WORLDMAP_MOCK=1 to force sample data.
# See docs/superpowers/specs/2026-07-24-world-map-design.md.
WORLDMAP_CACHE_TTL = int(os.getenv("WORLDMAP_CACHE_TTL_SECONDS", "60"))
WORLDMAP_MOCK = os.getenv("WORLDMAP_MOCK", "").lower() in ("1", "true", "yes")

# ── Code browser ──────────────────────────────────────────────────────────────
CODE_EXCLUDE_DIRS = {
    ".git", "venv", "env", "ENV", "node_modules", "__pycache__",
    "data", "memory", "logs", "reminders", "dist", "build",
    ".vite", ".opencode", ".claude", ".vscode", ".idea",
    ".pytest_cache", "coverage",
}
CODE_EXCLUDE_FILE_GLOBS = (
    ".env", ".env.*", "credentials.json", "web_credentials.json", "*_token*", "*_tokens*",
    "*.pickle", "*.db", "*.sqlite", "*.sqlite3", "*.pem", "*.key", "*secret*",
)
CODE_BINARY_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".bmp", ".pdf",
    ".zip", ".tar", ".gz", ".whl", ".pyc", ".so", ".woff", ".woff2", ".ttf", ".eot",
}
CODE_LANGUAGE_MAP = {
    ".py": "python", ".ts": "typescript", ".tsx": "tsx", ".js": "javascript",
    ".jsx": "jsx", ".json": "json", ".css": "css", ".html": "markup",
    ".md": "markdown", ".sh": "bash", ".yml": "yaml", ".yaml": "yaml",
    ".toml": "toml", ".cfg": "text", ".ini": "text", ".txt": "text",
}
CODE_MAX_FILE_BYTES = 500_000  # reject rather than truncate

# ── Media ingestion + chat attachments ───────────────────────────────────────
MEDIA_MAX_BYTES = 200 * 1024 * 1024  # videos arrive pre-compressed to 720p, so this is generous
MEDIA_IMAGE_FORMATS = {"image/jpeg": "jpg", "image/heic": "heic", "image/png": "png", "image/webp": "webp"}
MEDIA_VIDEO_FORMATS = {"video/quicktime": "mov", "video/mp4": "mp4", "video/webm": "webm"}
MEDIA_VIDEO_KEYFRAME_COUNT = 3

CHAT_ATTACHMENT_MAX_BYTES = 50 * 1024 * 1024
CHAT_MEDIA_FILENAME_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.(jpg|jpeg|png|webp|heic|mp4|mov|webm)$"
)
CHAT_MEDIA_EXT_TO_MIME = {
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
    "webp": "image/webp", "heic": "image/heic",
    "mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm",
}
CHAT_MEDIA_VIDEO_EXTS = {"mp4", "mov", "webm"}
