"""Local face recognition for Atlas cameras.

Reuses the `face_recognition` (dlib) library already in the venv (also used by
`skills/facial_recognition/`). Biometric data never leaves this machine:
reference photos live under ``data/eufy/faces/<person>/`` and the 128-d
encodings are cached in ``encodings.pkl`` beside them. Everything fails soft
to "unknown" if the library is unavailable or a frame has no detectable face.
"""
import asyncio
import importlib.util
import logging
import os
import pickle
import re
import shutil
import uuid
from io import BytesIO
from typing import List, Optional, Tuple

import numpy as np

from src.managers import eufy

logger = logging.getLogger(__name__)

FACES_DIR = eufy.DATA_DIR / "faces"
ENC_FILE = FACES_DIR / "encodings.pkl"
FACE_MATCH_TOLERANCE = float(os.getenv("FACE_MATCH_TOLERANCE", "0.5"))

_SAFE = re.compile(r"^[A-Za-z0-9._-]+$")
_IMG_EXT = {".jpg", ".jpeg", ".png"}


def available() -> bool:
    """True when face recognition can run (library present and not disabled)."""
    return (os.getenv("ATLAS_EUFY_FACES", "on") != "off"
            and importlib.util.find_spec("face_recognition") is not None)


def _safe_person(name: str) -> str:
    """Reduce a person name to a safe folder name; raise if nothing is left."""
    cleaned = re.sub(r"[^A-Za-z0-9 _-]", "", name or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        raise ValueError("invalid person name")
    return cleaned


def _enc_path():
    return FACES_DIR / "encodings.pkl"


def _best_match(known_encs, known_names, enc, tolerance: float) -> Tuple[Optional[str], float]:
    """Nearest enrolled encoding by Euclidean distance; name if within tolerance."""
    if not known_encs:
        return (None, 1.0)
    dists = np.linalg.norm(np.asarray(known_encs) - np.asarray(enc), axis=1)
    i = int(np.argmin(dists))
    d = float(dists[i])
    return (known_names[i], d) if d <= tolerance else (None, d)


def list_people() -> List[dict]:
    if not FACES_DIR.exists():
        return []
    out = []
    for d in sorted(FACES_DIR.iterdir()):
        if not d.is_dir():
            continue
        photos = sorted(f.name for f in d.iterdir()
                        if f.is_file() and f.suffix.lower() in _IMG_EXT)
        out.append({"name": d.name, "photos": photos, "count": len(photos)})
    return out


def delete_person(person: str) -> None:
    d = FACES_DIR / _safe_person(person)
    if d.is_dir():
        shutil.rmtree(d)
    _rebuild_cache()


def delete_photo(person: str, filename: str) -> None:
    if not _SAFE.match(filename):
        raise ValueError("bad filename")
    p = FACES_DIR / _safe_person(person) / filename
    if p.is_file():
        p.unlink()
    _rebuild_cache()


def add_photo(person: str, jpeg: bytes) -> dict:
    """Save a reference photo for ``person`` if it contains exactly one face."""
    if not available():
        return {"ok": False, "faces": 0, "error": "face recognition unavailable"}
    try:
        safe = _safe_person(person)
    except ValueError as e:
        return {"ok": False, "faces": 0, "error": str(e)}
    try:
        import face_recognition
        img = face_recognition.load_image_file(BytesIO(jpeg))
        locs = face_recognition.face_locations(img)
    except Exception as e:  # noqa: BLE001
        logger.exception("faces: add_photo decode failed")
        return {"ok": False, "faces": 0, "error": str(e)}
    if len(locs) != 1:
        return {"ok": False, "faces": len(locs),
                "error": "need exactly one face in the photo"}
    d = FACES_DIR / safe
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{uuid.uuid4().hex}.jpg").write_bytes(jpeg)
    _rebuild_cache()
    return {"ok": True, "faces": 1}


def _rebuild_cache() -> None:
    """Re-encode every reference photo and persist the gallery cache."""
    encs, names = [], []
    if available():
        try:
            import face_recognition
            for person in list_people():
                for fn in person["photos"]:
                    img = face_recognition.load_image_file(
                        str(FACES_DIR / person["name"] / fn))
                    e = face_recognition.face_encodings(img)
                    if e:
                        encs.append(e[0])
                        names.append(person["name"])
        except Exception:  # noqa: BLE001
            logger.exception("faces: rebuild cache failed")
    FACES_DIR.mkdir(parents=True, exist_ok=True)
    with open(_enc_path(), "wb") as f:
        pickle.dump({"encodings": encs, "names": names}, f)


def _load_cache() -> dict:
    try:
        with open(_enc_path(), "rb") as f:
            return pickle.load(f)
    except (OSError, pickle.PickleError):
        return {"encodings": [], "names": []}


async def identify(jpeg: bytes) -> Tuple[Optional[str], float]:
    """Return ``(name, distance)`` for the closest enrolled face, or ``(None, 1.0)``."""
    if not available() or not jpeg:
        return (None, 1.0)
    return await asyncio.to_thread(_identify_sync, jpeg)


def _identify_sync(jpeg: bytes) -> Tuple[Optional[str], float]:
    try:
        import face_recognition
        cache = _load_cache()
        if not cache["encodings"]:
            return (None, 1.0)
        img = face_recognition.load_image_file(BytesIO(jpeg))
        encs = face_recognition.face_encodings(img)
        if not encs:
            return (None, 1.0)
        return _best_match(cache["encodings"], cache["names"], encs[0], FACE_MATCH_TOLERANCE)
    except Exception:  # noqa: BLE001 — identity must never break the pipeline
        logger.exception("faces: identify failed")
        return (None, 1.0)
