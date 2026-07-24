"""World Map data layer — fetches + normalizes geolocated events from public
data APIs (USGS, NASA EONET/FIRMS, OpenSky, WAQI, ACLED) into one MapFeature type.

See docs/superpowers/specs/2026-07-24-world-map-design.md.
"""
from .client import LayerStatus, WorldMapClient
from .model import MapFeature
from .registry import GROUPS, REGISTRY, REGISTRY_BY_KEY, LayerDef, SourceAdapter

__all__ = [
    "GROUPS",
    "LayerDef",
    "LayerStatus",
    "MapFeature",
    "REGISTRY",
    "REGISTRY_BY_KEY",
    "SourceAdapter",
    "WorldMapClient",
]
