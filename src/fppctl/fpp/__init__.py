"""The only place in the codebase that talks to FPP."""
from .adapter import (
    STATUS_IDLE,
    STATUS_PLAYING,
    STATUS_STOPPING,
    STATUS_UNKNOWN,
    TESTED_FPP_VERSIONS,
    UNREACHABLE,
    FppAdapter,
    FppError,
    PlaylistEntry,
    RunningPlaylist,
    ShowStatus,
    jumps_by_saved_row,
    major_minor,
    untested_version_warning,
)
from .fake import FakeFppAdapter, from_catalog
from .http import HttpFppAdapter, parse_playlist, parse_running_playlist, parse_status
from .mqtt import MqttFppAdapter

__all__ = [
    "FppAdapter", "FppError", "PlaylistEntry", "RunningPlaylist", "ShowStatus",
    "HttpFppAdapter", "MqttFppAdapter", "FakeFppAdapter", "from_catalog",
    "parse_status", "parse_playlist", "parse_running_playlist",
    "TESTED_FPP_VERSIONS", "UNREACHABLE", "major_minor",
    "jumps_by_saved_row",
    "untested_version_warning",
    "STATUS_IDLE", "STATUS_PLAYING", "STATUS_STOPPING", "STATUS_UNKNOWN",
]
