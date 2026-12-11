"""Core domain logic and Protocol interfaces (framework-independent)."""

from core.protocols import (
    AIEngineProtocol,
    DBProtocol,
    SubtitleEngineProtocol,
    VideoEngineProtocol,
)

__all__ = [
    "AIEngineProtocol",
    "DBProtocol",
    "SubtitleEngineProtocol",
    "VideoEngineProtocol",
]
