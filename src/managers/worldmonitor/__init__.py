"""World Map data layer — proxies + normalizes self-hosted worldmonitor.

See docs/superpowers/specs/2026-07-24-world-map-design.md.
"""
from .client import LayerStatus, WorldMonitorClient
from .model import MapFeature
from .registry import GROUPS, REGISTRY, REGISTRY_BY_KEY, LayerDef

__all__ = [
    "GROUPS",
    "LayerDef",
    "LayerStatus",
    "MapFeature",
    "REGISTRY",
    "REGISTRY_BY_KEY",
    "WorldMonitorClient",
]
