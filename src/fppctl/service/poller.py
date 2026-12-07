"""One cached view of what FPP is doing, refreshed on demand.

No background task. `/api/status` calls `Poller.get()`, which refreshes at most
once per `status_ttl_seconds` no matter how many viewers poll — a threading
Lock makes that single-flight. A command route calls `invalidate()` so the
next read reflects the change immediately.

Why not a follower loop like New-FPP-Voting: that one ticks every second
because the vote handover must fire ~2s before a song ends. Nothing here is
timing-critical — the page just wants fresh-ish numbers — so a TTL cache is
the whole job with far less to break.

Everything upstream is guarded. `get_status()` never raises; `raw_status()`,
`get_playlist()`, `version()` and the voting `/api/leader` call all can, and
each failure degrades one field rather than the whole snapshot.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field

import httpx

from ..fpp import FppError, untested_version_warning

log = logging.getLogger(__name__)


@dataclass
class Snapshot:
    status: str = "unknown"
    paused: bool = False
    playlist: str | None = None
    sequence: str | None = None
    title: str | None = None
    artist: str | None = None
    seconds_elapsed: float = 0.0
    seconds_remaining: float = 0.0
    seconds_total: float = 0.0
    position: int = 0
    count: int = 0
    next_sequence: str | None = None
    volume: int | None = None
    repeat: bool | None = None
    started_at: str | None = None
    graceful_stop_at: str | None = None
    next_playlist: str | None = None
    next_playlist_at: str | None = None
    leader: dict | None = None
    playlists: list[str] = field(default_factory=list)
    fpp_reachable: bool = False
    fpp_version: str | None = None
    version_warning: str | None = None
    error: str | None = None
    refreshed_at: float = 0.0

    @property
    def is_playing(self) -> bool:
        return self.status == "playing"

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["is_playing"] = self.is_playing
        return d


def _s(v):
    """Coerce FPP's stringy numbers ('7', '') to int, else 0."""
    try:
        return int(str(v).strip() or 0)
    except (TypeError, ValueError):
        return 0


def _f(v):
    """Same, as a non-negative float — for the clock, which counts sub-second."""
    try:
        return max(0.0, float(str(v).strip() or 0))
    except (TypeError, ValueError):
        return 0.0


class Poller:
    def __init__(self, adapter, config, *, clock=time.monotonic):
        self.adapter = adapter
        self.config = config
        self._clock = clock
        self._lock = threading.Lock()
        self._snap = Snapshot()
        self._snap_at = -1e9
        self._playlists: list[str] = []
        self._playlists_at = -1e9
        self._entries_cache: dict[str, tuple[float, list]] = {}
        self._leader: dict | None = None
        self._version: str | None = None
        self._version_warning: str | None = None
        self._version_checked = False

    # ------------------------------------------------------------------ api
    def get(self) -> Snapshot:
        now = self._clock()
        if now - self._snap_at <= self.config.status_ttl_seconds:
            return self._snap
        with self._lock:
            if self._clock() - self._snap_at <= self.config.status_ttl_seconds:
                return self._snap                       # someone else refreshed
            self._snap = self._build()
            self._snap_at = self._clock()
            return self._snap

    def invalidate(self) -> None:
        """Force the next get() to refresh — call after a successful command."""
        self._snap_at = -1e9

    # -------------------------------------------------------------- internals
    def _build(self) -> Snapshot:
        snap = Snapshot(refreshed_at=time.time())

        status = self.adapter.get_status()
        snap.status = status.status
        snap.fpp_reachable = status.status != "unknown"
        snap.playlist = status.playlist_name
        snap.sequence = status.sequence_name
        snap.title = status.media_title
        snap.artist = status.media_artist
        # The clock starts from get_status(), but _apply_raw() overrides it
        # from the raw HTTP status — when MQTT is in front of the adapter,
        # get_status() carries only the timing FPP happens to have published,
        # which lags; the raw /api/fppd/status read is always current.
        snap.seconds_elapsed = status.seconds_elapsed
        snap.seconds_remaining = status.seconds_remaining
        snap.seconds_total = status.seconds_total

        # Version rarely changes and version() is a real HTTP call — read it
        # once, on the first refresh that can reach FPP.
        if not self._version_checked and snap.fpp_reachable:
            self._version_checked = True
            try:
                self._version = self.adapter.version()
            except FppError:
                self._version = None
            self._version_warning = untested_version_warning(self._version)
        snap.fpp_version = self._version
        snap.version_warning = self._version_warning

        if not snap.fpp_reachable:
            snap.error = "FPP unreachable"
            snap.playlists = self._playlists           # last good list
            snap.leader = self._leader
            return snap

        self._apply_raw(snap)
        self._apply_next_sequence(snap)
        snap.playlists = self._refresh_playlists()
        snap.leader = self._refresh_leader()
        return snap

    def _apply_raw(self, snap: Snapshot) -> None:
        try:
            raw = self.adapter.raw_status()
        except FppError as exc:
            log.debug("raw_status failed: %s", exc)
            return
        # A pause keeps status "playing" (parse_status maps it that way on
        # purpose); the raw status_name is the only place it shows.
        snap.paused = "paus" in str(raw.get("status_name", "")).lower()
        # The live clock — always from the raw HTTP status, never MQTT.
        if "seconds_remaining" in raw and (
                "seconds_played" in raw or "seconds_elapsed" in raw):
            snap.seconds_elapsed = _f(raw.get("seconds_played",
                                              raw.get("seconds_elapsed")))
            snap.seconds_remaining = _f(raw.get("seconds_remaining"))
            snap.seconds_total = snap.seconds_elapsed + snap.seconds_remaining
        vol = raw.get("volume")
        snap.volume = max(0, min(100, _s(vol))) if vol is not None else None
        if "repeat_mode" in raw:
            snap.repeat = bool(_s(raw.get("repeat_mode")))
        cp = raw.get("current_playlist")
        if isinstance(cp, dict):
            snap.position = _s(cp.get("index"))
            snap.count = _s(cp.get("count"))
        nxt = raw.get("next_playlist")
        if isinstance(nxt, dict):
            snap.next_playlist = nxt.get("playlist") or None
            snap.next_playlist_at = nxt.get("start_time") or None
        sched = raw.get("scheduler")
        cur = sched.get("currentPlaylist") if isinstance(sched, dict) else None
        if isinstance(cur, dict):
            snap.started_at = cur.get("actualStartTimeStr") or None
            snap.graceful_stop_at = (cur.get("scheduledEndTimeStr")
                                     or cur.get("actualEndTimeStr") or None)

    def _apply_next_sequence(self, snap: Snapshot) -> None:
        if not (snap.is_playing and snap.playlist and snap.position):
            return
        # FPP's position counts in the order it is running the list, which
        # Randomize shuffles, in the same numbering the running list's own
        # `index` carries. Match on that, not on list length (lead-in/out and
        # re-basing make the counts disagree without the order being wrong).
        try:
            running = self.adapter.get_running_playlist()
        except FppError:
            running = None
        if running is not None:
            by_index = {e.index: e for e in running.entries}
            nxt = by_index.get(snap.position + 1)
            if nxt is not None:
                snap.next_sequence = nxt.sequence_name
                return
            if running.entries and snap.repeat:
                snap.next_sequence = running.entries[0].sequence_name
                return
        entries = self._entries(snap.playlist)
        # position is 1-based; the *next* entry is index `position` (0-based).
        if 0 <= snap.position < len(entries):
            snap.next_sequence = entries[snap.position].sequence_name
        elif entries and snap.repeat:
            snap.next_sequence = entries[0].sequence_name

    def _entries(self, name: str):
        hit = self._entries_cache.get(name)
        now = self._clock()
        if hit and now - hit[0] < self.config.playlists_ttl_seconds:
            return hit[1]
        try:
            entries = self.adapter.get_playlist(name)
        except FppError:
            return hit[1] if hit else []
        self._entries_cache[name] = (now, entries)
        return entries

    def _refresh_playlists(self) -> list[str]:
        now = self._clock()
        if self._playlists and now - self._playlists_at < self.config.playlists_ttl_seconds:
            return self._playlists
        try:
            self._playlists = self.adapter.list_playlists()
            self._playlists_at = now
        except FppError as exc:
            log.debug("list_playlists failed: %s", exc)
        return self._playlists

    def _refresh_leader(self) -> dict | None:
        if not self.config.voting_url:
            return None
        try:
            r = httpx.get(f"{self.config.voting_url}/api/leader",
                          timeout=self.config.voting_timeout)
            r.raise_for_status()
            data = r.json()
            # Keep only a leader with a real title and at least one vote.
            if data.get("title") and _s(data.get("votes")) > 0:
                self._leader = {"title": data["title"], "votes": _s(data["votes"])}
            else:
                self._leader = None
        except Exception as exc:                          # noqa: BLE001
            log.debug("voting /api/leader failed: %s", exc)
            # keep last good — a blip should not blank the line
        return self._leader
