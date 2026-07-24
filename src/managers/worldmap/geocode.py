"""Tiny offline gazetteer for geolocating news headlines.

News APIs return text, not coordinates, so we match place names (countries,
major cities, well-known subnational regions, and common demonyms) against a
headline and plot it at the first place found. This is deliberately approximate
and keyless — headlines with no recognizable place are simply dropped.

Coordinates are a representative point (usually the capital / a major city).
Matching is case-insensitive, whole-word, leftmost-wins, longest-name-first.
"""
from __future__ import annotations

import hashlib
import re
from typing import Optional

# name → (lat, lon). Longer / more specific names are preferred at a given
# position because the pattern is built longest-first.
_PLACES: dict[str, tuple[float, float]] = {
    # ── Countries ────────────────────────────────────────────────────────────
    "united states": (38.9, -77.0), "america": (38.9, -77.0), "u.s.": (38.9, -77.0),
    "canada": (45.4, -75.7), "mexico": (19.4, -99.1), "brazil": (-15.8, -47.9),
    "argentina": (-34.6, -58.4), "chile": (-33.4, -70.7), "colombia": (4.7, -74.1),
    "peru": (-12.0, -77.0), "venezuela": (10.5, -66.9), "cuba": (23.1, -82.4),
    "haiti": (18.5, -72.3), "panama": (9.0, -79.5),
    "united kingdom": (51.5, -0.1), "britain": (51.5, -0.1), "ireland": (53.3, -6.3),
    "france": (48.9, 2.3), "germany": (52.5, 13.4), "spain": (40.4, -3.7),
    "portugal": (38.7, -9.1), "italy": (41.9, 12.5), "netherlands": (52.4, 4.9),
    "belgium": (50.85, 4.35), "switzerland": (46.9, 7.4), "austria": (48.2, 16.4),
    "poland": (52.2, 21.0), "ukraine": (50.45, 30.5), "russia": (55.75, 37.6),
    "sweden": (59.3, 18.1), "norway": (59.9, 10.75), "denmark": (55.7, 12.6),
    "finland": (60.2, 24.9), "greece": (37.98, 23.7), "turkey": (39.9, 32.9),
    "romania": (44.4, 26.1), "hungary": (47.5, 19.0), "czechia": (50.08, 14.44),
    "serbia": (44.8, 20.5), "croatia": (45.8, 16.0),
    "israel": (31.8, 35.2), "palestine": (31.5, 34.45), "lebanon": (33.9, 35.5),
    "syria": (33.5, 36.3), "iraq": (33.3, 44.4), "iran": (35.7, 51.4),
    "saudi arabia": (24.7, 46.7), "united arab emirates": (24.5, 54.4),
    "qatar": (25.3, 51.5), "yemen": (15.4, 44.2), "egypt": (30.0, 31.2),
    "afghanistan": (34.5, 69.2), "pakistan": (33.7, 73.1), "india": (28.6, 77.2),
    "bangladesh": (23.8, 90.4), "sri lanka": (6.9, 79.9), "nepal": (27.7, 85.3),
    "china": (39.9, 116.4), "taiwan": (25.0, 121.5), "japan": (35.7, 139.7),
    "south korea": (37.6, 127.0), "s korea": (37.6, 127.0),
    "north korea": (39.0, 125.75), "n korea": (39.0, 125.75),
    "vietnam": (21.0, 105.85), "thailand": (13.75, 100.5), "philippines": (14.6, 121.0),
    "indonesia": (-6.2, 106.8), "malaysia": (3.14, 101.7), "singapore": (1.35, 103.8),
    "myanmar": (16.8, 96.15),
    "australia": (-33.87, 151.21), "new zealand": (-41.3, 174.8),
    "south africa": (-25.7, 28.2), "nigeria": (9.1, 7.5), "kenya": (-1.29, 36.8),
    "ethiopia": (9.0, 38.7), "morocco": (34.0, -6.8), "algeria": (36.75, 3.06),
    "tunisia": (36.8, 10.2), "libya": (32.9, 13.2), "sudan": (15.5, 32.5),
    "ghana": (5.6, -0.2), "somalia": (2.0, 45.3), "zimbabwe": (-17.8, 31.05),
    "uganda": (0.3, 32.6), "tanzania": (-6.8, 39.3), "rwanda": (-1.95, 30.06),
    # ── Major cities ─────────────────────────────────────────────────────────
    "new york": (40.7, -74.0), "los angeles": (34.05, -118.24), "chicago": (41.88, -87.63),
    "san francisco": (37.77, -122.42), "washington": (38.9, -77.0), "toronto": (43.65, -79.38),
    "sydney": (-33.87, 151.21), "melbourne": (-37.8, 145.0), "mumbai": (19.08, 72.88),
    "delhi": (28.6, 77.2), "shanghai": (31.2, 121.5), "beijing": (39.9, 116.4),
    "hong kong": (22.3, 114.2), "dubai": (25.2, 55.27), "istanbul": (41.0, 28.98),
    "moscow": (55.75, 37.6), "kyiv": (50.45, 30.52), "kiev": (50.45, 30.52),
    "gaza": (31.5, 34.45), "tel aviv": (32.08, 34.78), "jerusalem": (31.78, 35.22),
    "paris": (48.9, 2.3), "london": (51.5, -0.1), "berlin": (52.5, 13.4),
    "glasgow": (55.86, -4.25), "tokyo": (35.7, 139.7), "seoul": (37.6, 127.0),
    # ── Subnational (news skews US/UK/AU) ────────────────────────────────────
    "california": (36.7, -119.7), "texas": (31.0, -99.0), "florida": (28.0, -81.7),
    "ohio": (40.0, -82.9), "michigan": (43.3, -84.5), "arizona": (34.0, -111.5),
    "illinois": (40.0, -89.0), "pennsylvania": (40.9, -77.7), "massachusetts": (42.3, -71.8),
    "colorado": (39.0, -105.5), "nevada": (39.0, -116.9), "virginia": (37.5, -78.8),
    "scotland": (55.95, -3.19), "wales": (51.48, -3.18), "england": (51.5, -0.1),
    "northern ireland": (54.6, -5.9), "new south wales": (-33.87, 151.21),
    "queensland": (-27.47, 153.03), "ontario": (43.65, -79.38), "quebec": (46.8, -71.2),
}

# demonym → a country name present in _PLACES
_DEMONYMS: dict[str, str] = {
    "american": "united states", "british": "united kingdom", "english": "united kingdom",
    "french": "france", "german": "germany", "spanish": "spain", "italian": "italy",
    "russian": "russia", "ukrainian": "ukraine", "chinese": "china", "japanese": "japan",
    "korean": "south korea", "indian": "india", "pakistani": "pakistan",
    "israeli": "israel", "palestinian": "palestine", "iranian": "iran", "iraqi": "iraq",
    "syrian": "syria", "saudi": "saudi arabia", "egyptian": "egypt", "turkish": "turkey",
    "greek": "greece", "polish": "poland", "dutch": "netherlands", "swedish": "sweden",
    "brazilian": "brazil", "argentine": "argentina", "mexican": "mexico",
    "canadian": "canada", "australian": "australia", "nigerian": "nigeria",
    "kenyan": "kenya", "ethiopian": "ethiopia", "afghan": "afghanistan",
    "vietnamese": "vietnam", "thai": "thailand", "filipino": "philippines",
    "indonesian": "indonesia",
}

_NAME_TO_COORD: dict[str, tuple[float, float]] = dict(_PLACES)
for _dem, _country in _DEMONYMS.items():
    if _country in _PLACES:
        _NAME_TO_COORD[_dem] = _PLACES[_country]

_PATTERN = re.compile(
    r"\b(" + "|".join(re.escape(n) for n in sorted(_NAME_TO_COORD, key=len, reverse=True)) + r")\b"
)


def geolocate(text: Optional[str]) -> Optional[tuple[float, float, str]]:
    """Return (lat, lon, matched_name) for the first place named in `text`, or None."""
    if not text:
        return None
    m = _PATTERN.search(text.lower())
    if not m:
        return None
    lat, lon = _NAME_TO_COORD[m.group(1)]
    return lat, lon, m.group(1)


def jitter(seed: str, span: float = 0.4) -> float:
    """Small deterministic offset (±span°) so many headlines about one place fan
    out into a readable cluster instead of stacking on a single point."""
    h = int(hashlib.md5(seed.encode()).hexdigest()[:8], 16)
    return (h % 1000 / 1000.0 - 0.5) * 2 * span
