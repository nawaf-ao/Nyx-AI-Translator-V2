"""Local playback-review discovery, streaming, preparation, and sessions."""

from .discovery import DiscoveryResult, discover_subtitles, manual_candidate
from .proxy import MediaProbe, PlaybackPreparation, choose_playback_route, probe_media
from .sessions import PlaybackRegistry, PlaybackSession, default_playback_cache_root

__all__ = [
    "DiscoveryResult",
    "MediaProbe",
    "PlaybackPreparation",
    "PlaybackRegistry",
    "PlaybackSession",
    "choose_playback_route",
    "default_playback_cache_root",
    "discover_subtitles",
    "manual_candidate",
    "probe_media",
]
