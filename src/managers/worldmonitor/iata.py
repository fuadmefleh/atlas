"""Compact IATA airport-code → (lat, lon) centroid table.

worldmonitor's airport-delay endpoint returns `iata`/city, not coordinates, so
the `airport_delays` layer resolves codes to points here. This is the entity →
coordinate resolution pattern from the design; it is deliberately small (major
international airports). Unknown codes are dropped, never guessed. Extend as
needed.
"""
from __future__ import annotations

from typing import Optional

IATA_COORDS: dict[str, tuple[float, float]] = {
    "ATL": (33.6407, -84.4277),
    "DFW": (32.8998, -97.0403),
    "DEN": (39.8561, -104.6737),
    "ORD": (41.9742, -87.9073),
    "LAX": (33.9416, -118.4085),
    "JFK": (40.6413, -73.7781),
    "EWR": (40.6895, -74.1745),
    "SFO": (37.6213, -122.3790),
    "SEA": (47.4502, -122.3088),
    "MIA": (25.7959, -80.2870),
    "BOS": (42.3656, -71.0096),
    "IAH": (29.9902, -95.3368),
    "YYZ": (43.6777, -79.6248),
    "MEX": (19.4361, -99.0719),
    "GRU": (-23.4356, -46.4731),
    "LHR": (51.4700, -0.4543),
    "LGW": (51.1537, -0.1821),
    "CDG": (49.0097, 2.5479),
    "AMS": (52.3105, 4.7683),
    "FRA": (50.0379, 8.5622),
    "MUC": (48.3538, 11.7861),
    "MAD": (40.4983, -3.5676),
    "BCN": (41.2974, 2.0833),
    "FCO": (41.8003, 12.2389),
    "IST": (41.2753, 28.7519),
    "SVO": (55.9726, 37.4146),
    "DXB": (25.2532, 55.3657),
    "DOH": (25.2731, 51.6081),
    "DEL": (28.5562, 77.1000),
    "BOM": (19.0896, 72.8656),
    "SIN": (1.3644, 103.9915),
    "BKK": (13.6900, 100.7501),
    "HKG": (22.3080, 113.9185),
    "PVG": (31.1443, 121.8083),
    "PEK": (40.0799, 116.6031),
    "CAN": (23.3924, 113.2988),
    "NRT": (35.7720, 140.3929),
    "HND": (35.5494, 139.7798),
    "ICN": (37.4602, 126.4407),
    "SYD": (-33.9399, 151.1753),
    "MEL": (-37.6690, 144.8410),
    "JNB": (-26.1367, 28.2411),
    "CAI": (30.1219, 31.4056),
    "GIG": (-22.8090, -43.2506),
    "EZE": (-34.8222, -58.5358),
    "BOG": (4.7016, -74.1469),
    "SCL": (-33.3930, -70.7858),
}


def resolve_iata(code: Optional[str]) -> Optional[tuple[float, float]]:
    if not code:
        return None
    return IATA_COORDS.get(str(code).strip().upper())
