"""GDELT 2.0 raw Events → geolocated conflict events.

GDELT publishes a global Events CSV every 15 minutes as a zip on a plain file
host (no API key, unlike the dead geo API / throttled DOC API). Each event is
already geocoded (ActionGeo_Lat/Long) and CAMEO-classified; QuadClass 3/4 are
verbal/material conflict. We keep the conflict events, plot them, and link each
to its source article.

Flow: lastupdate.txt → newest *.export.CSV.zip → unzip → tab-delimited rows.
"""
from __future__ import annotations

import csv
import io
import re
import zipfile

from .model import MapFeature, _num, clamp01

LASTUPDATE = "http://data.gdeltproject.org/gdeltv2/lastupdate.txt"
GDELT_CAP = 1200

# GDELT 2.0 Events column indices (0-based)
_A1, _EVENTCODE, _QUAD, _GOLD, _MENTIONS, _TONE, _GEONAME, _LAT, _LON, _URL = \
    6, 26, 29, 30, 31, 34, 52, 56, 57, 60


async def fetch_gdelt_rows(timeout: float = 40.0) -> list:
    import httpx

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        lastupdate = (await client.get(LASTUPDATE)).text
        url = next((ln.split()[-1] for ln in lastupdate.splitlines() if "export.CSV.zip" in ln), None)
        if not url:
            return []
        blob = (await client.get(url)).content
    zf = zipfile.ZipFile(io.BytesIO(blob))
    with zf.open(zf.namelist()[0]) as fh:
        return list(csv.reader(io.TextIOWrapper(fh, encoding="latin-1"), delimiter="\t"))


def _title_from_url(url: str):
    """News URLs often carry a descriptive slug — derive a rough headline from it."""
    if not url:
        return None
    seg = url.rstrip("/").split("/")[-1].split("?")[0]
    seg = re.sub(r"\.(html?|php|aspx?)$", "", seg)
    words = [w for w in re.split(r"[-_]", seg) if w and not w.isdigit()]
    if len(words) >= 4:
        title = " ".join(words).strip()
        return (title[:1].upper() + title[1:])[:120]
    return None


def parse_gdelt(rows, layer: str) -> list:
    out = []
    for r in rows or []:
        if len(r) <= _URL:
            continue
        try:
            quad = int(r[_QUAD])
        except (ValueError, TypeError):
            continue
        if quad not in (3, 4):  # verbal / material conflict only
            continue
        lat, lon = _num(r[_LAT]), _num(r[_LON])
        if lat is None or lon is None:
            continue
        gold = _num(r[_GOLD]) or 0.0
        mentions = int(_num(r[_MENTIONS]) or 0)
        url = r[_URL] or ""
        actor = (r[_A1] or "").title() or None
        geoname = r[_GEONAME] or ""
        title = _title_from_url(url) or (f"{actor} · {geoname}" if actor else geoname) or "Conflict event"
        out.append(MapFeature(
            id=f"gdelt:{r[0]}", layer=layer, lat=lat, lon=lon,
            title=title,
            severity=clamp01(max(0.0, -gold) / 10.0),  # conflict Goldstein is negative
            summary=f"{geoname} · {mentions} mention{'' if mentions == 1 else 's'}" if geoname else None,
            meta={"location": geoname, "quadClass": quad, "mentions": mentions,
                  "tone": round(_num(r[_TONE]) or 0.0, 1), "actor": actor},
            sources=[{"title": "Source article", "url": url}] if url else [],
        ))
    out.sort(key=lambda f: f.meta.get("mentions", 0), reverse=True)
    return out[:GDELT_CAP]
