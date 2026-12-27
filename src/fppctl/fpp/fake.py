"""
FakeFppAdapter — a scripted show with no Raspberry Pi anywhere.

This is what makes stages 4 to 6 buildable on a laptop. It is not a stub that
returns canned values: it holds a real playlist, advances through it, wraps at
the end, and honours start_at_item, so the service exercises the same code path
it will use against a real FPP.

Time is explicit. tick() advances the show rather than the wall clock, which
means a test can play a whole 65-song night in a millisecond and get exactly
the same sequence of rounds every run. Nothing here sleeps.

go_offline() simulates FPP being unreachable. That path matters more than the
happy one — 'the playlist should just keep playing' is the actual feature, and
this is how it gets tested.
"""
from __future__ import annotations

from dataclasses import replace

from .adapter import (
    STATUS_IDLE, STATUS_PLAYING, UNREACHABLE, FppError, PlaylistEntry, RunningPlaylist,
    ShowStatus, jumps_by_saved_row,
)


class FakeFppAdapter:
    """A playable in-memory FPP."""

    def __init__(self, playlists: dict[str, list[PlaylistEntry]] | None = None,
                 *, version: str = "9.5", playing: str | None = None):
        self.playlists = playlists or {}
        self._version = version
        self.offline = False
        self.commands: list[tuple[str, int]] = []   # every start_at_item, for asserts

        self.playlist_name: str | None = None
        self.position = 0            # 0-based index into the playlist
        self.elapsed = 0.0
        self.status = STATUS_IDLE

        # --- FPP-Control-Mobile: playback-control state --------------------
        self.repeat = True
        self.volume = 70
        self.paused = False
        self.control_calls: list[tuple] = []   # ("stop_now",), ("extend", 5), ...
        self.schedule_extended_by = 0          # minutes, summed
        # FPP's "Randomize": the in-memory order differs from the saved file
        # (modelled as reversed, which is deterministic and never the same).
        self.randomize = False
        self._order: list[PlaylistEntry] | None = None   # what is loaded
        self._order_for: str | None = None

        if playing:
            self.start_at_item(playing, 1)

    # ------------------------------------------------------- test controls
    def go_offline(self) -> None:
        """FPP stops answering. get_status degrades; everything else raises."""
        self.offline = True

    def go_online(self) -> None:
        self.offline = False

    def tick(self, seconds: float) -> None:
        """Advance the show, rolling into the next song as often as needed."""
        if self.status != STATUS_PLAYING:
            return
        remaining = float(seconds)
        while remaining > 0:
            entry = self.current_entry()
            if entry is None:
                return
            left = entry.duration_seconds - self.elapsed
            if remaining < left:
                self.elapsed += remaining
                return
            remaining -= left
            self._advance()

    def play_to_end_of_song(self) -> None:
        """Finish the current song exactly, landing on the next one."""
        entry = self.current_entry()
        if entry is not None:
            self.tick(entry.duration_seconds - self.elapsed)

    def stop(self) -> None:
        self.status = STATUS_IDLE
        self.elapsed = 0.0

    # -------------------------------------------------------------- internals
    def _load(self, name: str, first: int = 1) -> None:
        """Load `name` as FPP does on a cold start at item `first`: trimmed
        to start there, then shuffled if Randomize is on."""
        items = [e for e in self.playlists[name] if e.enabled]
        if self.randomize:
            items = list(reversed(items[first - 1:]))
            self.position = 0
        else:
            self.position = first - 1
        self._order, self._order_for = items, name

    def get_running_playlist(self) -> RunningPlaylist | None:
        self._require_online()
        if self.status != STATUS_PLAYING or not self._entries():
            return None
        return RunningPlaylist(
            tuple(replace(e, index=i)
                  for i, e in enumerate(self._entries(), start=1)),
            repeat=self.repeat)

    def _entries(self) -> list[PlaylistEntry]:
        if self._order is not None and self._order_for == self.playlist_name:
            return self._order
        return [e for e in self.playlists.get(self.playlist_name or "", [])
                if e.enabled]

    def current_entry(self) -> PlaylistEntry | None:
        entries = self._entries()
        if not entries or not 0 <= self.position < len(entries):
            return None
        return entries[self.position]

    def _advance(self) -> None:
        entries = self._entries()
        self.elapsed = 0.0
        # Wraps rather than stopping: an FPP show playlist repeats all evening,
        # and a fake that halted after one pass would never exercise the
        # cooldown window rolling over.
        self.position = (self.position + 1) % len(entries) if entries else 0

    # --------------------------------------------------------------- adapter
    def version(self) -> str:
        if self.offline:
            raise FppError("FPP is offline (fake)")
        return self._version

    def get_status(self) -> ShowStatus:
        if self.offline:
            return UNREACHABLE
        entry = self.current_entry()
        if entry is None or self.status != STATUS_PLAYING:
            return ShowStatus(status=STATUS_IDLE, playlist_name=self.playlist_name,
                              sequence_name=None, media_title=None,
                              media_artist=None, seconds_elapsed=0.0,
                              seconds_remaining=0.0, seconds_total=0.0)
        return ShowStatus(
            status=STATUS_PLAYING,
            playlist_name=self.playlist_name,
            sequence_name=entry.sequence_name,
            media_title=entry.media_name,
            media_artist=None,
            seconds_elapsed=self.elapsed,
            seconds_remaining=max(0.0, entry.duration_seconds - self.elapsed),
            seconds_total=entry.duration_seconds,
        )

    def list_playlists(self) -> list[str]:
        if self.offline:
            raise FppError("FPP is offline (fake)")
        return sorted(self.playlists)

    def get_playlist(self, name: str) -> list[PlaylistEntry]:
        if self.offline:
            raise FppError("FPP is offline (fake)")
        if name not in self.playlists:
            raise FppError(f"no such playlist: {name!r}")
        return list(self.playlists[name])

    def start_at_item(self, playlist: str, index: int) -> None:
        if self.offline:
            raise FppError("FPP is offline (fake)")
        if playlist not in self.playlists:
            raise FppError(f"no such playlist: {playlist!r}")
        self.commands.append((playlist, index))
        self.playlist_name = playlist
        self._order = None
        # index is 1-based, matching PlaylistEntry.index and FPP itself.
        self.position = max(0, int(index) - 1)
        self.elapsed = 0.0
        self.status = STATUS_PLAYING

    # --- FPP-Control-Mobile: playback control -----------------------------
    # In-memory but real: these move the same position/status/volume state
    # get_status() reads, so the service exercises the true code path. This
    # is the behaviour the contract tests pin; HttpFppAdapter is expected to
    # match it once its endpoints are verified against a Pi.

    def _require_online(self) -> None:
        if self.offline:
            raise FppError("FPP is offline (fake)")

    def play(self) -> None:
        self._require_online()
        self.control_calls.append(("play",))
        self.paused = False
        if self._entries():
            self.status = STATUS_PLAYING

    def pause(self) -> None:
        self._require_online()
        self.control_calls.append(("pause",))
        if self.status == STATUS_PLAYING:
            self.paused = True

    def stop_gracefully(self) -> None:
        self._require_online()
        self.control_calls.append(("stop_gracefully",))
        self.status = STATUS_IDLE
        self.paused = False
        self.elapsed = 0.0

    def stop_now(self) -> None:
        self._require_online()
        self.control_calls.append(("stop_now",))
        self.status = STATUS_IDLE
        self.paused = False
        self.elapsed = 0.0

    def next_item(self) -> None:
        self._require_online()
        self.control_calls.append(("next_item",))
        self._advance()

    def prev_item(self) -> None:
        self._require_online()
        self.control_calls.append(("prev_item",))
        entries = self._entries()
        if entries:
            self.position = (self.position - 1) % len(entries)
        self.elapsed = 0.0

    def restart_playlist(self) -> None:
        self._require_online()
        self.control_calls.append(("restart_playlist",))
        self.position = 0
        self.elapsed = 0.0
        if self._entries():
            self.status = STATUS_PLAYING

    def start_playlist(self, name: str, *, repeat: bool = True,
                       schedule_protected: bool = True) -> None:
        self._require_online()
        if name not in self.playlists:
            raise FppError(f"no such playlist: {name!r}")
        self.control_calls.append(("start_playlist", name, repeat, schedule_protected))
        self.repeat = bool(repeat)
        self.playlist_name = name
        self._load(name)
        self.position = 0
        self.elapsed = 0.0
        self.status = STATUS_PLAYING

    def items_are_saved_rows(self) -> bool:
        return jumps_by_saved_row(self.version())

    def _load_row(self, name: str, index: int) -> None:
        """FPP 10.3+: `index` is a row of the saved file whatever is running,
        nothing is trimmed, and Randomize plays that row then a new shuffle."""
        rows = self.playlists[name]
        first = rows[index - 1]
        items = [e for e in rows if e.enabled]
        if self.randomize:
            items = [first] + [e for e in reversed(items) if e is not first]
        self._order, self._order_for = items, name
        self.position = items.index(first)

    def start_playlist_at(self, name: str, index: int, *, repeat: bool = True,
                          schedule_protected: bool = True) -> None:
        self._require_online()
        if name not in self.playlists:
            raise FppError(f"no such playlist: {name!r}")
        n = len(self.playlists[name])
        if not 1 <= int(index) <= n:
            raise FppError(f"{name!r} has no item {index}")
        self.control_calls.append(
            ("start_playlist_at", name, int(index), repeat, schedule_protected))
        # Like FPP: jumping within the loaded list needs the same repeat flag;
        # a mismatch (or another playlist) reloads it from the saved file.
        jump = (self.status == STATUS_PLAYING and self.playlist_name == name
                and self._order_for == name and self.repeat == bool(repeat))
        self.repeat = bool(repeat)
        self.playlist_name = name
        if self.items_are_saved_rows():
            self._load_row(name, int(index))
        elif jump:
            self.position = int(index) - 1
        else:
            self._load(name, int(index))
        self.elapsed = 0.0
        self.status = STATUS_PLAYING

    def set_repeat(self, repeat: bool) -> None:
        self._require_online()
        self.control_calls.append(("set_repeat", bool(repeat)))
        self.repeat = bool(repeat)

    def get_volume(self) -> int:
        self._require_online()
        return self.volume

    def set_volume(self, level: int) -> None:
        self._require_online()
        self.volume = max(0, min(100, int(level)))
        self.control_calls.append(("set_volume", self.volume))

    def extend_playlist(self, minutes: int) -> None:
        self._require_online()
        self.schedule_extended_by += int(minutes)
        self.control_calls.append(("extend_playlist", int(minutes)))

    def raw_status(self) -> dict:
        """Synthesise the fields the controller reads off a real
        /api/fppd/status: volume, repeat_mode, position/count, and a
        (empty) scheduler block. Shape mirrors FPP 9.3."""
        if self.offline:
            raise FppError("FPP is offline (fake)")
        entries = self._entries()
        playing = self.status == STATUS_PLAYING and self.current_entry() is not None
        base = self.get_status()
        # FPP reports a pause as status 4 / "paused" while the playlist stays
        # current — parse_status maps that back to "playing" on purpose, so
        # the controller's `paused` flag comes off status_name here.
        return {
            "status": 4 if (playing and self.paused) else (1 if playing else 0),
            "status_name": ("paused" if (playing and self.paused)
                            else ("playing" if playing else "idle")),
            "current_playlist": {
                "playlist": self.playlist_name or "",
                "index": str(self.position + 1) if entries else "0",
                "count": str(len(entries)),
                "type": "both",
            },
            "current_sequence": base.sequence_name or "",
            "seconds_elapsed": int(base.seconds_elapsed),
            "seconds_remaining": int(base.seconds_remaining),
            "repeat_mode": 1 if self.repeat else 0,
            "volume": self.volume,
            "next_playlist": {"playlist": "", "start_time": ""},
            "scheduler": {},
        }


def from_catalog(playlists: dict[str, list[tuple]], **kwargs) -> FakeFppAdapter:
    """Build a fake from (sequence, media, 'mm:ss') tuples — the same shape the
    playlist fixtures already use, so a test show is one call away."""
    def seconds(text):
        total = 0.0
        for part in str(text).split(":"):
            total = total * 60 + float(part or 0)
        return total

    built = {
        name: [PlaylistEntry(sequence_name=seq, media_name=media,
                             duration_seconds=seconds(length), enabled=True,
                             index=i)
               for i, (seq, media, length) in enumerate(entries, start=1)]
        for name, entries in playlists.items()
    }
    return FakeFppAdapter(built, **kwargs)
