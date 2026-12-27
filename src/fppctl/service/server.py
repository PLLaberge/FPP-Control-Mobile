"""The FastAPI service.

Handlers are sync `def`, so FastAPI runs them in its threadpool — the poller's
lock and the blocking httpx calls behind it belong there, not on the event
loop. There is no background task; the poller is a TTL cache (see poller.py).

The module is `server.py`, never `app.py`: a submodule named `app` shadows the
package `__getattr__` that builds the ASGI app, and uvicorn then fails with
"'module' object is not callable" at the first request.
"""
from __future__ import annotations

import logging
import re
import time
from pathlib import Path

from fastapi import Body, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from ..fpp import FppError, HttpFppAdapter, MqttFppAdapter, from_catalog
from . import appconfig, auth
from .config import Config
from .poller import Poller

log = logging.getLogger(__name__)
RELOAD_ATTEMPTS = 10          # polls for the freshly loaded running list
RELOAD_WAIT_SECONDS = 0.3

STATIC = Path(__file__).resolve().parents[1] / "web" / "static"

# A tiny show so `FPPCTL_FAKE=1` runs a believable page with no Pi.
_FAKE_SHOW = {
    "Evening Loop": [
        ("Wizards in Winter.fseq", "Wizards in Winter", "02:57"),
        ("Carol of the Bells.fseq", "Carol of the Bells", "02:11"),
        ("Zero.fseq", "Zero", "03:44"),
    ],
    "New Year Countdown": [
        ("Auld Lang Syne.fseq", "Auld Lang Syne", "02:30"),
        ("Firework.fseq", "Firework", "03:48"),
    ],
    "Halloween 2026": [("Thriller.fseq", "Thriller", "05:57")],
}


def build_adapter(config: Config):
    if config.fake_fpp:
        fake = from_catalog(_FAKE_SHOW)
        fake.start_at_item("Evening Loop", 1)
        return fake
    http = HttpFppAdapter(config.fpp_url, timeout=config.fpp_timeout)
    if not config.mqtt_host:
        return http
    mqtt = MqttFppAdapter(http, host=config.mqtt_host, port=config.mqtt_port,
                          hostname=config.mqtt_hostname)
    mqtt.connect()
    return mqtt


# action -> (needs_body, fn(adapter, body) -> None). A closed set; unknown
# actions 404. Bodies are validated here, not by a model per route — there are
# eleven near-identical routes and one table reads better than eleven stubs.
def _dispatch():
    def _int(body, key, lo, hi, default=None):
        v = body.get(key, default)
        try:
            v = int(v)
        except (TypeError, ValueError):
            raise HTTPException(400, f"{key!r} must be an integer")
        if not lo <= v <= hi:
            raise HTTPException(400, f"{key!r} must be between {lo} and {hi}")
        return v

    return {
        "play":            lambda a, b: a.play(),
        "pause":           lambda a, b: a.pause(),
        "stop-gracefully": lambda a, b: a.stop_gracefully(),
        "stop-now":        lambda a, b: a.stop_now(),
        "next":            lambda a, b: a.next_item(),
        "previous":        lambda a, b: a.prev_item(),
        "restart":         lambda a, b: a.restart_playlist(),
        "volume":          lambda a, b: a.set_volume(_int(b, "level", 0, 100)),
        "repeat":          lambda a, b: a.set_repeat(bool(b.get("repeat"))),
        "extend":          lambda a, b: a.extend_playlist(_int(b, "minutes", -180, 720)),
    }
    # start-playlist and quick-switch are NOT in this table — they go through
    # _switch_playlist(), which stops a running playlist first (some FPP
    # setups will not swap one running playlist for another otherwise —
    # Paulin, 2026-09-05).


_EXT = re.compile(r"\.(mp3|m4a|mp4|wav|flac|ogg|aac|fseq)$", re.I)
# "07 ", "01 - ", "3-15 ", "01-04- " ... a track number (or disc-track) prefix
_TRACKNO = re.compile(r"^\s*\d{1,3}(?:\s*[-.]\s*\d{1,3})?\s*[-.]?\s+(?=\S)")
_FEAT = re.compile(r"\s*[\(\[]\s*(?:feat|ft)\b[^\)\]]*[\)\]]", re.I)


# Production notes that ride along in filenames, not part of the song's name.
_NOISE = [re.compile(x, re.I) for x in (
    r"\s*-\s*Official Disney HD$", r"\s*-?\s*edited(?:-V\d+)?$",
    r"(?:-short)+$", r"\s+v\d+$", r"\s+(?:Film )?final$")]


def _clean_name(raw: str) -> str:
    name = _TRACKNO.sub("", _EXT.sub("", raw or "").strip())
    name = _FEAT.sub("", name)
    # FPP cuts long media names mid-word, leaving "(feat. Casey Abram" or
    # "(Single" — drop an unclosed bracket and everything after it.
    for o, c in (("(", ")"), ("[", "]")):
        if name.count(o) > name.count(c):
            name = name[:name.rindex(o)]
    name = re.sub(r"\s{2,}", " ", name).strip(" -–")
    for rx in _NOISE:
        name = rx.sub("", name).strip(" -–")
    return name


def _song_title(entry) -> str:
    """What a person recognises: the media name without its track number,
    extension and 'feat.' tail. Falls back to the sequence name when the media
    name is unusable (no letters, or a lowercase blob like 'taylorshow2a')."""
    name = _clean_name(entry.media_name or "")
    blob = " " not in name and (name.islower() or re.search(r"[a-z]\d", name))
    if not re.search(r"[A-Za-z]", name) or blob:
        name = _clean_name(entry.sequence_name)
    return name or entry.sequence_name


def _name(body) -> str:
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "'name' is required")
    return name


def create_app(config: Config | None = None, *, adapter=None) -> FastAPI:
    config = config or Config.from_env()
    adapter = adapter if adapter is not None else build_adapter(config)
    secret = auth.load_or_create_secret(config.secret_path)
    poller = Poller(adapter, config)
    actions = _dispatch()

    app = FastAPI(title="FPP-Control-Mobile")
    app.state.config = config
    app.state.adapter = adapter
    app.state.poller = poller

    # ------------------------------------------------------------- auth
    def authed(request: Request) -> bool:
        return auth.is_authed(
            admin_token=config.admin_token, secret=secret,
            header=request.headers.get("x-admin-token"),
            cookie=request.cookies.get(auth.COOKIE))

    def require_auth(request: Request) -> None:
        if not authed(request):
            raise HTTPException(401, "log in on the control page, or send "
                                     "X-Admin-Token")

    @app.get("/api/auth")
    def auth_state(request: Request):
        """No auth: the page calls this first to decide whether to show a
        login prompt."""
        return {"authed": authed(request), "required": bool(config.admin_token)}

    @app.post("/api/login")
    def login(response: Response, body: dict = Body(default={})):
        token = str(body.get("token") or "")
        if config.admin_token and not auth.token_matches(token, config.admin_token):
            raise HTTPException(401, "wrong token")
        response.set_cookie(auth.COOKIE, auth.session_value(secret),
                            max_age=auth.COOKIE_MAX_AGE, httponly=True,
                            samesite="lax")
        return {"ok": True}

    @app.post("/api/logout")
    def logout(response: Response):
        response.delete_cookie(auth.COOKIE)
        return {"ok": True}

    # ------------------------------------------------------------- reads
    @app.get("/api/status")
    def status(_: None = Depends(require_auth)):
        data = poller.get().to_dict()
        data["voting_configured"] = bool(config.voting_url)
        # The page shows the live Repeat toggle only when MQTT is set — over
        # plain HTTP a repeat change costs a brief restart of the current
        # item, which is not something to hand a viewer a switch for.
        data["mqtt"] = bool(config.mqtt_host)
        return data

    @app.get("/api/health")
    def health():
        """Boring and observable — curl this at 6pm on a cold night."""
        snap = poller.get()
        return {"ok": snap.fpp_reachable, "fpp_reachable": snap.fpp_reachable,
                "fpp_version": snap.fpp_version, "status": snap.status,
                "playlist": snap.playlist, "error": snap.error,
                "voting_configured": bool(config.voting_url),
                "mqtt": bool(config.mqtt_host)}

    @app.get("/api/playlist/{name}/songs")
    def playlist_songs(name: str, _: None = Depends(require_auth)):
        """The songs on one playlist, for the "play a song" picker. `index` is
        the 1-based position FPP's Start Playlist At Item wants."""
        try:
            entries = adapter.get_playlist(name)
        except FppError as e:
            raise HTTPException(502, f"could not read {name!r}: {e}")
        songs = [{"index": e.index, "title": _song_title(e),
                  "sequence": e.sequence_name, "seconds": e.duration_seconds}
                 for e in entries if e.enabled]
        # A-Z so a song is easy to find; `index` still carries the FPP position.
        songs.sort(key=lambda s: (s["title"].casefold(), s["index"]))
        return {"playlist": name, "songs": songs}

    @app.get("/api/config")
    def get_config(_: None = Depends(require_auth)):
        """Buttons plus the playlist names, so the settings page can fill its
        dropdowns without a second call. Playlists degrade to [] if FPP is
        down — the page keeps whatever it last had."""
        try:
            playlists = adapter.list_playlists()
        except FppError:
            playlists = []
        return {"buttons": appconfig.load(config.config_path),
                "playlists": playlists}

    @app.put("/api/admin/config")
    def put_config(body: dict = Body(...), _: None = Depends(require_auth)):
        """Save the quick-switch buttons. Rejected if any target playlist is
        not one FPP currently knows — the point is that a bad name is caught
        here, not on a live tap during an event."""
        buttons = body.get("buttons")
        try:
            clean = appconfig.normalise(buttons)
        except ValueError as e:
            raise HTTPException(400, str(e))
        try:
            known = set(adapter.list_playlists())
        except FppError:
            known = None                       # FPP down — cannot check, allow
        if known is not None:
            missing = sorted({b["playlist"] for b in clean} - known)
            if missing:
                raise HTTPException(
                    400, f"no such playlist on FPP: {', '.join(missing)}")
        saved = appconfig.save(config.config_path, clean)
        return {"buttons": saved}

    # ------------------------------------------------------------- commands
    def _switch_playlist(name: str, repeat: bool) -> None:
        """Start `name`, stopping whatever is playing first. FPP's Start
        Playlist is documented to replace a running playlist, but some setups
        don't swap cleanly without a stop — and this is the plugin's headline
        move, so it pays the ~0.4s gap to be certain."""
        poller.invalidate()                      # decide on fresh state
        if poller.get().status in ("playing", "stopping"):
            adapter.stop_now()
            if config.switch_gap_seconds > 0:
                time.sleep(config.switch_gap_seconds)
        adapter.start_playlist(name, repeat=repeat,
                               schedule_protected=config.schedule_protected)

    def _running_for(name: str):
        """What FPP has loaded, in the order its item numbers count in — but
        only if it is `name` that is loaded. Never cached: with Randomize on
        it changes every time the playlist loads. None when unreadable."""
        poller.invalidate()
        if poller.get().playlist != name:
            return None
        try:
            return adapter.get_running_playlist()
        except FppError:
            return None

    def _running_position(running, sequence: str):
        return next((e.index for e in running.entries
                     if e.enabled and e.sequence_name == sequence), None)

    def _play_sequence(name: str, sequence: str, repeat: bool) -> int:
        """Play `sequence` from `name`, by name, not by saved-file position.

        FPP numbers items in the order it is *running* them — shuffled with
        Randomize on, re-based after an earlier jump — so a saved-file index
        lands on the wrong song. Jump within the running list when it holds
        the song (passing the list's own repeat flag: a mismatch makes FPP
        reload and reshuffle); otherwise load the whole playlist from item 1,
        find where the song landed, and jump there.

        From FPP 10.3 the number is the saved-file row after all, shuffled or
        not, so there the running list only says whether a jump is possible."""
        saved_rows = adapter.items_are_saved_rows()

        def item_number(loaded):
            position = _running_position(loaded, sequence)
            if position is None or not saved_rows:
                return position
            return next((e.index for e in adapter.get_playlist(name)
                         if e.enabled and e.sequence_name == sequence), None)

        running = _running_for(name)
        log.info("play-song %r from %r: running list %s", sequence, name,
                 "unavailable" if running is None else
                 f"{len(running.entries)} items, repeat={running.repeat}")
        if running is not None:
            target = item_number(running)
            if target is not None:
                adapter.start_playlist_at(
                    name, target,
                    repeat=repeat if running.repeat is None else running.repeat,
                    schedule_protected=config.schedule_protected)
                return target
        if poller.get().status in ("playing", "stopping"):
            adapter.stop_now()
            if config.switch_gap_seconds > 0:
                time.sleep(config.switch_gap_seconds)
        adapter.start_playlist_at(name, 1, repeat=repeat,
                                  schedule_protected=config.schedule_protected)
        for _ in range(RELOAD_ATTEMPTS):
            loaded = adapter.get_running_playlist()
            if loaded is not None:
                target = item_number(loaded)
                if target is None:
                    break
                if saved_rows or target != 1:   # shuffled, row 1 is not first
                    adapter.start_playlist_at(
                        name, target,
                        repeat=repeat if loaded.repeat is None else loaded.repeat,
                        schedule_protected=config.schedule_protected)
                return target
            time.sleep(RELOAD_WAIT_SECONDS)
        raise HTTPException(502, f"started {name!r} but could not find "
                                 f"{sequence!r} in it")

    @app.post("/api/command/{action}")
    def command(action: str, body: dict = Body(default={}),
                _: None = Depends(require_auth)):
        try:
            if action == "quick-switch":
                started = _quick_switch(body)
                poller.invalidate()
                return {"ok": True, "started": started,
                        "status": poller.get().to_dict()}
            if action == "play-song":
                name = _name(body)
                sequence = str(body.get("sequence") or "").strip()
                if sequence:
                    if name not in adapter.list_playlists():
                        raise HTTPException(400, f"no such playlist on FPP: {name}")
                    index = _play_sequence(name, sequence,
                                           bool(body.get("repeat", True)))
                    poller.invalidate()
                    return {"ok": True, "started": name, "index": index,
                            "status": poller.get().to_dict()}
                try:
                    index = int(body.get("index"))
                except (TypeError, ValueError):
                    raise HTTPException(400, "'index' must be an integer")
                if index < 1:
                    raise HTTPException(400, "'index' must be 1 or more")
                if name not in adapter.list_playlists():
                    raise HTTPException(400, f"no such playlist on FPP: {name}")
                poller.invalidate()
                snap = poller.get()
                # Stop first only when moving to a different playlist (or one
                # is winding down) — jumping within the running one needs no
                # gap, same as the vote handover.
                if snap.status in ("playing", "stopping") and snap.playlist != name:
                    adapter.stop_now()
                    if config.switch_gap_seconds > 0:
                        time.sleep(config.switch_gap_seconds)
                adapter.start_playlist_at(
                    name, index, repeat=bool(body.get("repeat", True)),
                    schedule_protected=config.schedule_protected)
                poller.invalidate()
                return {"ok": True, "started": name, "index": index,
                        "status": poller.get().to_dict()}
            if action == "start-playlist":
                name = _name(body)
                _switch_playlist(name, bool(body.get("repeat", True)))
                poller.invalidate()
                return {"ok": True, "started": name,
                        "status": poller.get().to_dict()}
            fn = actions.get(action)
            if fn is None:
                raise HTTPException(404, f"unknown command: {action!r}")
            fn(adapter, body or {})
        except FppError as e:
            raise HTTPException(502, f"FPP rejected {action!r}: {e}")
        poller.invalidate()
        return {"ok": True, "status": poller.get().to_dict()}

    def _quick_switch(body: dict) -> str:
        buttons = appconfig.load(config.config_path)
        try:
            idx = int(body.get("index"))
            button = buttons[idx]
        except (TypeError, ValueError, IndexError):
            raise HTTPException(400, "no quick-switch button at that index")
        _switch_playlist(button["playlist"], button["repeat"])
        return button["playlist"]

    # ------------------------------------------------------------- pages
    if STATIC.is_dir():
        app.mount("/static", StaticFiles(directory=STATIC), name="static")

    def _page(name: str):
        path = STATIC / name
        if path.is_file():
            return FileResponse(path, headers={"Cache-Control": "no-cache"})
        return JSONResponse(
            {"detail": f"{name} not built yet (stage 4); the API is up"},
            status_code=503)

    @app.get("/")
    def index():
        return _page("control.html")

    @app.get("/settings")
    def settings():
        return _page("settings.html")

    return app
