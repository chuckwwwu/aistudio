"""Infrastructure adapters connecting core Protocols to concrete root modules."""

from infra.adapters import RealAIEngine, RealDB, RealSubtitleEngine, RealVideoEngine

__all__ = [
    "RealAIEngine",
    "RealDB",
    "RealSubtitleEngine",
    "RealVideoEngine",
]
