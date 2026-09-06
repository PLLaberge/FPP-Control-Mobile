"""Settings, from the environment with usable defaults.

Every default works on a laptop, so the service runs with no configuration at
all (`FPPCTL_FAKE=1` for a Pi-less show). The systemd unit on the Pi overrides
what it needs.

Read via Config.from_env() rather than at import time, so tests build a Config
directly and the values are not frozen the moment the module loads. Env prefix
is FPPCTL_ throughout — separate from New-FPP-Voting's FPPVOTE_.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
# Runtime state lives outside the git-managed tree on the Pi (plugindata), so
# an uninstall cannot take the quick-switch buttons or the session key with
# it. On a laptop it just lands next to the repo.
DEFAULT_STATE_DIR = ROOT / "data"


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    return default if raw is None else raw.strip().lower() in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ[name])
    except (KeyError, ValueError):
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ[name])
    except (KeyError, ValueError):
        return default


@dataclass(frozen=True)
class Config:
    fpp_url: str = "http://localhost"

    # Empty means "no MQTT" — optional in FPP's settings, so optional here.
    mqtt_host: str = ""
    mqtt_port: int = 1883
    mqtt_hostname: str = "FPP"

    # New-FPP-Voting's base URL, for the "most votes" line. Empty = the voting
    # plugin is not installed / not wanted; the line is simply hidden.
    voting_url: str = ""

    # Shared secret the control page sends back — as the X-Admin-Token header,
    # or (after POST /api/login) a signed session cookie. Empty (the laptop
    # default) leaves everything open. MUST be set before the tunnel goes up:
    # this page can stop a show.
    admin_token: str = ""

    # Where the quick-switch button list and the cookie-signing key live.
    config_path: Path = DEFAULT_STATE_DIR / "config.json"
    secret_path: Path = DEFAULT_STATE_DIR / "secret"

    # A /api/status read is served from cache unless it is older than this.
    # One HTTP GET to FPP per this interval, no matter how many viewers poll.
    status_ttl_seconds: float = 1.0
    # Playlist list changes rarely; refetch it far less often than the status.
    playlists_ttl_seconds: float = 30.0
    # Upstream timeouts. The voting call is kept short so a slow/absent voting
    # service never stalls a status read.
    fpp_timeout: float = 3.0
    voting_timeout: float = 1.5

    # Gap between the stop and the start when switching playlists (some FPP
    # setups won't swap one running playlist for another without it). Tests
    # set this to 0.
    switch_gap_seconds: float = 0.4

    # Start manually-chosen playlists "schedule protected" — FPP's scheduler
    # won't steamroll them at the next scheduled item. This is the point of a
    # controller during an event; flip it off if you want the schedule to win.
    schedule_protected: bool = True

    # Run against FakeFppAdapter — a whole show on a laptop, no Pi.
    fake_fpp: bool = False

    def __post_init__(self):
        object.__setattr__(self, "config_path", Path(self.config_path))
        object.__setattr__(self, "secret_path", Path(self.secret_path))

    @classmethod
    def from_env(cls) -> "Config":
        state = Path(os.environ.get("FPPCTL_STATE_DIR", DEFAULT_STATE_DIR))
        return cls(
            fpp_url=os.environ.get("FPPCTL_FPP_URL", "http://localhost"),
            mqtt_host=os.environ.get("FPPCTL_MQTT_HOST", ""),
            mqtt_port=_int("FPPCTL_MQTT_PORT", 1883),
            mqtt_hostname=os.environ.get("FPPCTL_MQTT_FPP_HOSTNAME", "FPP"),
            voting_url=os.environ.get("FPPCTL_VOTING_URL", "").rstrip("/"),
            admin_token=os.environ.get("FPPCTL_ADMIN_TOKEN", ""),
            config_path=Path(os.environ.get("FPPCTL_CONFIG", state / "config.json")),
            secret_path=Path(os.environ.get("FPPCTL_SECRET", state / "secret")),
            status_ttl_seconds=_float("FPPCTL_STATUS_TTL", 1.0),
            playlists_ttl_seconds=_float("FPPCTL_PLAYLISTS_TTL", 30.0),
            switch_gap_seconds=_float("FPPCTL_SWITCH_GAP", 0.4),
            schedule_protected=_bool("FPPCTL_SCHEDULE_PROTECTED", True),
            fpp_timeout=_float("FPPCTL_FPP_TIMEOUT", 3.0),
            voting_timeout=_float("FPPCTL_VOTING_TIMEOUT", 1.5),
            fake_fpp=_bool("FPPCTL_FAKE", False),
        )
