"""
HttpFppAdapter — polls FPP's REST API. Always available, so it is the default
and the fallback under MQTT.

Field names are read DEFENSIVELY, through _first(), which tries several keys
and takes whichever exists. That is not sloppiness, it is the point of this
file: FPP has renamed fields across releases, and a KeyError at 7pm on a show
night is the failure this whole module exists to prevent. An unrecognised field
degrades to None and the show carries on.

The precise key names below come from FPP's documented API and are the most
likely thing in this project to be wrong. Run tools/capture_fpp.py against
the real Pi and drop the result into tests/fixtures/captured/ — the contract
tests then check this parsing against what FPP actually said, which is the only
verification that counts.
"""
from __future__ import annotations

import logging
from urllib.parse import quote

import httpx

from .adapter import (
    STATUS_IDLE, STATUS_PLAYING, STATUS_STOPPING, STATUS_UNKNOWN, UNREACHABLE,
    FppError, PlaylistEntry, RunningPlaylist, ShowStatus, jumps_by_saved_row,
)

log = logging.getLogger(__name__)

# FPP's numeric status codes. 4 is 'paused', which we report as playing on
# purpose: the current song is still the current song, and reporting idle would
# make the service close the round and discard everyone's votes over a pause.
_NUMERIC_STATUS = {
    0: STATUS_IDLE,
    1: STATUS_PLAYING,
    2: STATUS_STOPPING,
    3: STATUS_STOPPING,
    4: STATUS_PLAYING,
}


def _first(payload: dict, *names, default=None):
    """First key present with a non-empty value. Order is preference order."""
    for name in names:
        if name in payload:
            value = payload[name]
            if value not in (None, "", []):
                return value
    return default


def _seconds(value) -> float:
    """Accept 214, '214.5', or FPP's 'mm:ss' / 'hh:mm:ss' strings."""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return 0.0
    try:
        if ":" in text:
            total = 0.0
            for part in text.split(":"):
                total = total * 60 + float(part or 0)
            return total
        return float(text)
    except ValueError:
        return 0.0


def parse_status(payload: dict) -> ShowStatus:
    """Turn an /api/fppd/status body into a ShowStatus. Pure, so the contract
    tests can run it straight against a captured response."""
    raw = _first(payload, "status", default=None)
    name = str(_first(payload, "status_name", default="") or "").lower()

    if isinstance(raw, int) and raw in _NUMERIC_STATUS:
        status = _NUMERIC_STATUS[raw]
    elif "play" in name:
        status = STATUS_PLAYING
    elif "stopping" in name:
        status = STATUS_STOPPING
    elif "paus" in name:
        status = STATUS_PLAYING          # see _NUMERIC_STATUS
    elif "idle" in name or "stop" in name:
        status = STATUS_IDLE
    else:
        status = STATUS_UNKNOWN

    playlist = _first(payload, "current_playlist_name", "current_playlist")
    if isinstance(playlist, dict):
        playlist = _first(playlist, "playlist", "name")

    elapsed = _seconds(_first(payload, "seconds_played", "seconds_elapsed",
                              "time_elapsed"))
    remaining = _seconds(_first(payload, "seconds_remaining", "time_remaining"))

    sequence = _first(payload, "current_sequence", "sequence_filename",
                      "current_sequence_filename")
    # FPP 10's optional pause between songs reports itself as a sequence called
    # "Global Pause". It is not a song, and must not open a round.
    pause = payload.get("global_pause")
    if isinstance(pause, dict) and pause.get("active"):
        sequence = None

    return ShowStatus(
        status=status,
        playlist_name=playlist or None,
        sequence_name=sequence,
        media_title=_first(payload, "current_song_title", "media_title", "title"),
        media_artist=_first(payload, "current_song_artist", "media_artist",
                            "artist"),
        seconds_elapsed=elapsed,
        seconds_remaining=remaining,
        seconds_total=elapsed + remaining,
    )


def parse_playlist(payload) -> list[PlaylistEntry]:
    """Turn an /api/playlist/<name> body into entries.

    Disabled entries are kept, not dropped: `enabled` is reported so the
    reconciler can deactivate a song rather than have it silently vanish, which
    would take its categories and vote history with it.
    """
    before = 0          # FPP's item numbers count the lead-in's rows first
    if isinstance(payload, dict):
        items = _first(payload, "mainPlaylist", "playlist", "entries", default=[])
        lead_in = payload.get("leadIn")
        before = len(lead_in) if isinstance(lead_in, list) else 0
    else:
        items = payload or []

    entries = []
    for index, item in enumerate(items, start=before + 1):
        if not isinstance(item, dict):
            continue
        sequence = _first(item, "sequenceName", "sequence_name", "sequence")
        if not sequence:
            continue          # a media-only entry is not something to vote for
        entries.append(PlaylistEntry(
            sequence_name=sequence,
            media_name=_first(item, "mediaName", "media_name", "media"),
            duration_seconds=_seconds(_first(item, "duration", "durationSeconds",
                                             "length")),
            enabled=bool(_first(item, "enabled", default=1)),
            index=index,
        ))
    return entries


def parse_running_playlist(payload) -> RunningPlaylist | None:
    """Turn an /api/fppd/playlist/config body into the running order.

    FPP numbers items across leadIn + mainPlaylist + leadOut, so main entries
    start after the lead-in. Every item is counted, including ones without a
    sequence, or the numbers after them would be off by one. Only the main
    section is returned: nothing else is ever a vote winner. An idle FPP
    answers with just a status envelope, which is None here.
    """
    if not isinstance(payload, dict):
        return None
    main = payload.get("mainPlaylist")
    if not isinstance(main, list) or not main:
        return None
    lead_in = payload.get("leadIn")
    before = len(lead_in) if isinstance(lead_in, list) else 0
    entries = []
    for index, item in enumerate(main, start=before + 1):
        if not isinstance(item, dict):
            continue
        nested = item.get("sequence")
        nested = nested if isinstance(nested, dict) else {}
        sequence = (_first(item, "sequenceName", "sequence_name")
                    or _first(nested, "sequenceName"))
        if not sequence:
            continue
        entries.append(PlaylistEntry(
            sequence_name=sequence,
            media_name=_first(item, "mediaName", "media_name"),
            duration_seconds=_seconds(_first(item, "duration")),
            enabled=bool(_first(item, "enabled", default=1)),
            index=index,
        ))
    repeat = payload.get("repeat")
    return RunningPlaylist(
        tuple(entries),
        repeat=bool(repeat) if isinstance(repeat, (bool, int)) else None)


class HttpFppAdapter:
    """Talks to FPP over its REST API."""

    def __init__(self, base_url: str = "http://localhost", *,
                 client: httpx.Client | None = None, timeout: float = 2.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        # Injected for tests (httpx.MockTransport) and reused otherwise so a
        # 1 Hz poll is not opening a fresh TCP connection every second.
        self._client = client or httpx.Client(timeout=timeout)
        self._owns_client = client is None

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---------------------------------------------------------------- calls
    def _get(self, path: str):
        try:
            response = self._client.get(f"{self.base_url}{path}",
                                        timeout=self.timeout)
            response.raise_for_status()
            return response.json()
        except Exception as exc:                      # noqa: BLE001
            raise FppError(f"GET {path} failed: {exc}") from exc

    def version(self) -> str:
        for path, keys in (("/api/system/info", ("Version", "version",
                                                 "fppd_version")),
                           ("/api/fppd/status", ("version", "fppd_version"))):
            try:
                payload = self._get(path)
            except FppError:
                continue
            if isinstance(payload, dict):
                found = _first(payload, *keys)
                if found:
                    return str(found)
        raise FppError("FPP did not report a version")

    def get_status(self) -> ShowStatus:
        """Never raises — an unreachable FPP degrades to status='unknown'.

        This is the one call that runs constantly, and the whole reliability
        story rests on it: the playlist keeps playing whether or not we can see
        it, so a failure here is logged and shrugged off rather than raised.
        """
        try:
            payload = self._get("/api/fppd/status")
        except FppError as exc:
            log.warning("FPP status unavailable, degrading to unknown: %s", exc)
            return UNREACHABLE
        try:
            return parse_status(payload if isinstance(payload, dict) else {})
        except Exception:                             # noqa: BLE001
            log.exception("FPP status could not be parsed; payload keys: %s",
                          sorted(payload) if isinstance(payload, dict) else type(payload))
            return UNREACHABLE

    def list_playlists(self) -> list[str]:
        payload = self._get("/api/playlists")
        names = []
        for item in payload or []:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict):
                found = _first(item, "name", "playlist")
                if found:
                    names.append(str(found))
        return names

    def get_playlist(self, name: str) -> list[PlaylistEntry]:
        # Playlist names contain spaces and apostrophes ("New Year's 2026").
        return parse_playlist(self._get(f"/api/playlist/{quote(name, safe='')}"))

    def get_running_playlist(self) -> RunningPlaylist | None:
        return parse_running_playlist(self._get("/api/fppd/playlist/config"))

    def items_are_saved_rows(self) -> bool:
        # Asked each time, not cached: FPP can be upgraded under a running
        # service, and this is only called when something is about to jump.
        return jumps_by_saved_row(self.version())

    def start_at_item(self, playlist: str, index: int) -> None:
        """Jump to a playlist position — how a vote result gets played.

        The only write path in the whole plugin, and the least verified thing
        in this file: FPP's command names are stable but not something we can
        confirm without a Pi. If votes tally correctly but nothing ever changes
        song, start here.
        """
        try:
            response = self._client.post(
                f"{self.base_url}/api/command",
                json={"command": "Start Playlist At Item",
                      "args": [playlist, int(index)]},
                timeout=self.timeout,
            )
            response.raise_for_status()
        except Exception as exc:                      # noqa: BLE001
            raise FppError(
                f"could not start {playlist!r} at item {index}: {exc}") from exc

    # --- FPP-Control-Mobile: playback control ------------------------------
    # Endpoints below are taken from FPP master's own Status page — the exact
    # calls its Play/Prev/Next/Stop/Extend buttons and volume slider make:
    #   www/index.php               (button onClick handlers, Prev/Next Item)
    #   www/js/fpp.js               (StopNow/StopGracefully/SetVolume/ExtendSchedule)
    #   www/api/controllers/playlist.php  (GET /api/playlists/stop|resume|...)
    #   www/api/controllers/system.php    (GET/POST /api/system/volume)
    #   src/commands/PlaylistCommands.cpp (command names + arg order)
    # They are still SMOKE-TESTED against Paulin's real Pi at stage 2 via
    # tools/probe_controls.py — FPP's REST surface has moved before, and this
    # is a controller, so a wrong call stops a show rather than miscounting a
    # vote. But these are FPP's calls, not guesses.
    #
    # set_repeat() is the one control with no clean HTTP path — see its
    # docstring.

    def _post(self, path: str, payload=None):
        """POST to FPP, raising FppError on anything but a clean 2xx. Used by
        the control calls; start_at_item predates it and inlines its own POST
        to stay byte-identical to New-FPP-Voting."""
        try:
            response = self._client.post(f"{self.base_url}{path}", json=payload,
                                         timeout=self.timeout)
            response.raise_for_status()
            return response
        except Exception as exc:                      # noqa: BLE001
            raise FppError(f"POST {path} failed: {exc}") from exc

    def _rest(self, path: str) -> str:
        """GET a plain-text REST control route (/api/playlists/stop and
        friends). Not _get(): those routes answer with a bare string, not
        JSON, so .json() would raise on a success."""
        try:
            response = self._client.get(f"{self.base_url}{path}",
                                        timeout=self.timeout)
            response.raise_for_status()
            return response.text
        except Exception as exc:                      # noqa: BLE001
            raise FppError(f"GET {path} failed: {exc}") from exc

    def _command(self, name: str, *args) -> None:
        """POST /api/command {"command", "args"} — the form start_at_item uses
        and the one FPP has kept stable. FPP's C++ arg parser wants strings
        for every arg, including bools ("true"/"false") and ints."""
        body = {"command": name}
        if args:
            body["args"] = [str(a) for a in args]
        self._post("/api/command", body)

    def play(self) -> None:
        """Resume a paused playlist. A fully *stopped* player has nothing to
        resume — the UI calls start_playlist() for that."""
        self._rest("/api/playlists/resume")

    def pause(self) -> None:
        self._rest("/api/playlists/pause")

    def stop_gracefully(self) -> None:
        self._rest("/api/playlists/stopgracefully")

    def stop_now(self) -> None:
        self._rest("/api/playlists/stop")

    def next_item(self) -> None:
        self._command("Next Playlist Item")

    def prev_item(self) -> None:
        self._command("Prev Playlist Item")

    def restart_playlist(self) -> None:
        """Start the current playlist again from item 1. FPP has no one-shot
        for this ('Restart Playlist Item' only restarts the *current* item),
        so this reads what is playing and re-starts it at position 1,
        repeating. A brief cut at the moment it fires, like any playlist
        (re)start."""
        status = self.get_status()
        if not status.playlist_name:
            raise FppError("nothing is playing to restart")
        self._command("Start Playlist At Item", status.playlist_name, 1,
                      "true", "false", "true")           # schedule-protected

    def start_playlist(self, name: str, *, repeat: bool = True,
                       schedule_protected: bool = True) -> None:
        # args per PlaylistCommands.cpp: name, repeat, ifNotRunning,
        # scheduleProtected. Matches www/js/fpp.js PlayPlaylist(). The 4th arg
        # keeps FPP's scheduler from overriding a manual choice at the next
        # scheduled item — the "reverts to the scheduled playlist" bug Paulin
        # hit 2026-09-05.
        self._command("Start Playlist", name, "true" if repeat else "false",
                      "false", "true" if schedule_protected else "false")

    def start_playlist_at(self, name: str, index: int, *, repeat: bool = True,
                          schedule_protected: bool = True) -> None:
        # Same command restart_playlist/set_repeat use; args: name, item
        # (1-based), repeat, ifNotRunning, scheduleProtected.
        self._command("Start Playlist At Item", name, max(1, int(index)),
                      "true" if repeat else "false", "false",
                      "true" if schedule_protected else "false")

    def set_repeat(self, repeat: bool) -> None:
        """Toggle looping on the *already running* playlist.

        FPP exposes this over MQTT (set/playlist/<name>/repeat 0|1) but has no
        HTTP route or command for it — repeat is otherwise only a Start
        Playlist argument. So over HTTP the only way is to re-start the
        current playlist at its current position with the new flag, which
        costs a brief cut. MqttFppAdapter should override this with the clean
        publish; see CLAUDE.md and stage 2 notes.
        """
        raw = self.raw_status()
        cp = raw.get("current_playlist") if isinstance(raw, dict) else None
        name = cp.get("playlist") if isinstance(cp, dict) else None
        if not name:
            raise FppError("nothing is playing to set repeat on")
        try:
            item = max(1, int(cp.get("index", 1)))   # index is 1-based already
        except (TypeError, ValueError):
            item = 1
        if self.items_are_saved_rows():
            # The status index is the running position; this wants the row.
            item = next((e.index for e in self.get_playlist(name)
                         if e.enabled
                         and e.sequence_name == raw.get("current_sequence")), item)
        self._command("Start Playlist At Item", name,
                      item, "true" if repeat else "false", "false", "true")

    def get_volume(self) -> int:
        payload = self._get("/api/system/volume")
        if isinstance(payload, dict):
            value = _first(payload, "volume", "Volume", default=0)
        else:
            value = payload
        try:
            return max(0, min(100, int(value)))
        except (TypeError, ValueError):
            raise FppError(f"FPP returned an unusable volume: {payload!r}")

    def set_volume(self, level: int) -> None:
        level = max(0, min(100, int(level)))
        self._post("/api/system/volume", {"volume": level})

    def extend_playlist(self, minutes: int) -> None:
        """Push tonight's scheduled graceful-stop out (or in, if negative).
        www/js/fpp.js ExtendSchedule() sends minutes*60 to the 'Extend
        Schedule' command; its popup clamps to -180..+720 minutes."""
        minutes = max(-180, min(720, int(minutes)))
        self._command("Extend Schedule", minutes * 60)

    def raw_status(self) -> dict:
        payload = self._get("/api/fppd/status")
        return payload if isinstance(payload, dict) else {}
