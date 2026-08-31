"""The quick-switch button list — the only persistent state this plugin has.

One JSON file: a list of {label, playlist, repeat}. A list of 3–6 rows edited a
few times a season does not need SQLite (CLAUDE.md decision 8). Created empty
on first write; a missing or corrupt file reads as "no buttons" rather than an
error, so a bad edit can never take the control page down.

All shape-checking is here; the server route turns a ValueError into a 400 and
adds the "does this playlist exist" check (which needs the live adapter).
"""
from __future__ import annotations

import contextlib
import json
import os
import tempfile
from pathlib import Path

MAX_BUTTONS = 12          # design says 3–6; headroom, and a sane upper bound
MAX_LABEL = 40


def normalise(raw) -> list[dict]:
    """Coerce arbitrary input into a clean button list, or raise ValueError.

    Strict on purpose — this runs on the admin PUT, and a helpful message
    beats a silently dropped row.
    """
    if not isinstance(raw, list):
        raise ValueError("buttons must be a list")
    if len(raw) > MAX_BUTTONS:
        raise ValueError(f"at most {MAX_BUTTONS} quick-switch buttons")
    out = []
    for i, row in enumerate(raw):
        if not isinstance(row, dict):
            raise ValueError(f"button {i + 1} is not an object")
        label = str(row.get("label", "")).strip()
        playlist = str(row.get("playlist", "")).strip()
        if not label:
            raise ValueError(f"button {i + 1} has no label")
        if len(label) > MAX_LABEL:
            raise ValueError(f"button {i + 1} label is over {MAX_LABEL} characters")
        if not playlist:
            raise ValueError(f"button {i + 1} ({label!r}) has no playlist")
        out.append({"label": label, "playlist": playlist,
                    "repeat": bool(row.get("repeat", True))})
    return out


def load(path: Path) -> list[dict]:
    """Lenient read: anything unparseable becomes an empty list."""
    try:
        raw = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return []
    try:
        return normalise(raw)
    except ValueError:
        # A hand-edited file that drifted out of shape — drop the bad rows
        # rather than error, keeping whatever is well-formed.
        good = []
        for row in raw if isinstance(raw, list) else []:
            try:
                good.extend(normalise([row]))
            except ValueError:
                continue
        return good[:MAX_BUTTONS]


def save(path: Path, buttons: list[dict]) -> list[dict]:
    """Write atomically (temp file + rename) so a crash mid-write cannot leave
    a half-file that then reads as empty."""
    clean = normalise(buttons)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(clean, f, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return clean
