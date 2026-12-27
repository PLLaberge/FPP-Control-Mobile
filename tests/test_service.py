"""The service: status snapshot, command routes, auth, quick-switch config.

Against FakeFppAdapter — the fake's in-memory state is the source of truth, so
"the route reached FPP" is checked by looking at what the fake now reports or
recorded in control_calls.
"""
import json

import httpx
import pytest

from fppctl.fpp import from_catalog
from fppctl.service import Config, create_app
from fastapi.testclient import TestClient


# --------------------------------------------------------------- status read
def test_status_reports_what_the_fake_is_playing(client):
    s = client.get("/api/status").json()
    assert s["status"] == "playing"
    assert s["is_playing"] is True
    assert s["playlist"] == "Evening Loop"
    assert s["sequence"] == "Wizards in Winter.fseq"
    assert s["position"] == 1 and s["count"] == 3
    assert s["next_sequence"] == "Carol of the Bells.fseq"
    assert s["volume"] == 70
    assert s["repeat"] is True
    assert s["playlists"] == ["Evening Loop", "New Year Countdown"]
    assert s["voting_configured"] is False


def test_the_clock_comes_from_the_raw_http_status_not_get_status(config, fake):
    """With MQTT in front of the adapter, get_status() carries only whatever
    timing FPP last published (it lags). The poller takes elapsed/remaining
    from the raw /api/fppd/status read instead. Simulated here by an adapter
    whose get_status() timing is stale but whose raw_status() is current."""
    class StaleClock:
        def __getattr__(self, n): return getattr(fake, n)
        def get_status(self):
            st = fake.get_status()
            return st.__class__(**{**st.__dict__, "seconds_elapsed": 0.0,
                                  "seconds_remaining": 0.0, "seconds_total": 0.0})
    fake.elapsed = 42.0
    c = TestClient(create_app(config, adapter=StaleClock()))
    s = c.get("/api/status").json()
    assert s["seconds_elapsed"] == 42
    assert s["seconds_remaining"] > 0


def test_next_sequence_wraps_when_the_playlist_repeats(client, fake):
    fake.start_at_item("Evening Loop", 3)          # last item, repeat is on
    s = client.get("/api/status").json()
    assert s["position"] == 3
    assert s["next_sequence"] == "Wizards in Winter.fseq"


def test_status_degrades_when_fpp_is_unreachable(client, fake):
    fake.go_offline()
    s = client.get("/api/status").json()
    assert s["status"] == "unknown"
    assert s["fpp_reachable"] is False
    assert s["error"] == "FPP unreachable"


def test_health_needs_no_auth_and_answers_the_6pm_question(client):
    body = client.get("/api/health").json()
    assert body["ok"] is True
    assert body["status"] == "playing"


# ------------------------------------------------------------------ commands
def test_transport_commands_move_the_fake(client, fake):
    assert client.post("/api/command/next").json()["ok"] is True
    assert fake.get_status().sequence_name == "Carol of the Bells.fseq"
    client.post("/api/command/previous")
    assert fake.get_status().sequence_name == "Wizards in Winter.fseq"
    client.post("/api/command/restart")
    assert fake.get_status().sequence_name == "Wizards in Winter.fseq"


def test_a_command_returns_the_fresh_status_so_the_page_need_not_re_poll(client):
    reply = client.post("/api/command/next").json()
    assert reply["status"]["sequence"] == "Carol of the Bells.fseq"


def test_stop_and_play_commands(client, fake):
    client.post("/api/command/stop-now")
    assert fake.get_status().status == "idle"
    client.post("/api/command/play")
    assert ("play",) in fake.control_calls


def test_play_pause_toggle(client, fake):
    """Transport Play is a pause toggle: pause the running show, resume it."""
    r = client.post("/api/command/pause").json()
    assert r["ok"] is True
    assert r["status"]["paused"] is True
    assert r["status"]["status"] == "playing"        # a pause is a resumable stop
    r = client.post("/api/command/play").json()
    assert r["status"]["paused"] is False


def test_volume_command_validates_and_sets(client, fake):
    assert client.post("/api/command/volume", json={"level": 42}).json()["ok"]
    assert fake.get_volume() == 42
    assert client.post("/api/command/volume", json={"level": 900}).status_code == 400
    assert client.post("/api/command/volume", json={"level": "loud"}).status_code == 400


def test_extend_command_validates_range(client, fake):
    client.post("/api/command/extend", json={"minutes": 5})
    assert ("extend_playlist", 5) in fake.control_calls
    assert client.post("/api/command/extend", json={"minutes": 5000}).status_code == 400


def test_repeat_command(client, fake):
    client.post("/api/command/repeat", json={"repeat": False})
    assert fake.repeat is False


def test_start_playlist_command_stops_the_running_one_first(client, fake):
    # fake is playing "Evening Loop" from the fixture
    r = client.post("/api/command/start-playlist",
                    json={"name": "New Year Countdown", "repeat": False})
    assert r.json()["ok"] is True
    assert r.json()["started"] == "New Year Countdown"
    assert fake.get_status().playlist_name == "New Year Countdown"
    assert fake.repeat is False
    # a stop was issued before the start (some FPP setups need it)
    order = [c[0] for c in fake.control_calls]
    assert order.index("stop_now") < order.index("start_playlist")
    # and the start is schedule-protected so FPP's scheduler won't yank it back
    started = next(c for c in fake.control_calls if c[0] == "start_playlist")
    assert started[3] is True
    assert client.post("/api/command/start-playlist", json={}).status_code == 400


def test_start_playlist_does_not_stop_when_nothing_is_playing(client, fake):
    fake.stop_now()
    fake.control_calls.clear()
    client.post("/api/command/start-playlist", json={"name": "New Year Countdown"})
    assert [c[0] for c in fake.control_calls] == ["start_playlist"]


def test_unknown_command_is_404(client):
    assert client.post("/api/command/self-destruct").status_code == 404


def test_a_command_fpp_rejects_is_a_502(client, fake):
    fake.go_offline()
    assert client.post("/api/command/next").status_code == 502


# ------------------------------------------------------- quick-switch config
def test_config_starts_empty(client):
    body = client.get("/api/config").json()
    assert body["buttons"] == []
    assert body["playlists"] == ["Evening Loop", "New Year Countdown"]


def test_saving_buttons_validates_playlist_names(client):
    ok = client.put("/api/admin/config", json={"buttons": [
        {"label": "Countdown", "playlist": "New Year Countdown", "repeat": True},
        {"label": "Loop", "playlist": "Evening Loop"},
    ]})
    assert ok.status_code == 200
    assert [b["label"] for b in ok.json()["buttons"]] == ["Countdown", "Loop"]
    assert ok.json()["buttons"][1]["repeat"] is True     # default filled in

    bad = client.put("/api/admin/config", json={"buttons": [
        {"label": "Nope", "playlist": "Does Not Exist"}]})
    assert bad.status_code == 400
    assert "Does Not Exist" in bad.json()["detail"]

    assert client.get("/api/config").json()["buttons"][0]["label"] == "Countdown"


def test_saving_malformed_buttons_is_400(client):
    assert client.put("/api/admin/config",
                      json={"buttons": [{"playlist": "Evening Loop"}]}).status_code == 400
    assert client.put("/api/admin/config",
                      json={"buttons": "nope"}).status_code == 400


def test_quick_switch_starts_the_button_playlist(client, fake):
    client.put("/api/admin/config", json={"buttons": [
        {"label": "Countdown", "playlist": "New Year Countdown", "repeat": False}]})
    r = client.post("/api/command/quick-switch", json={"index": 0})
    assert r.json()["started"] == "New Year Countdown"
    assert fake.get_status().playlist_name == "New Year Countdown"
    assert fake.repeat is False
    assert client.post("/api/command/quick-switch", json={"index": 9}).status_code == 400


def test_config_survives_a_restart(config, fake):
    a = TestClient(create_app(config, adapter=fake))
    a.put("/api/admin/config", json={"buttons": [
        {"label": "Loop", "playlist": "Evening Loop", "repeat": True}]})
    b = TestClient(create_app(config, adapter=from_catalog({"Evening Loop": [
        ("Wizards in Winter.fseq", "Wizards in Winter", "02:57")]})))
    assert b.get("/api/config").json()["buttons"][0]["label"] == "Loop"


# ------------------------------------------------------------------ auth
def test_open_when_no_token_is_set(client):
    assert client.get("/api/auth").json() == {"authed": True, "required": False}
    assert client.get("/api/status").status_code == 200
    assert client.post("/api/command/next").status_code == 200


def test_locked_down_when_a_token_is_set(auth_config, fake):
    c = TestClient(create_app(auth_config, adapter=fake))     # not logged in
    assert c.get("/api/auth").json() == {"authed": False, "required": True}
    assert c.get("/api/status").status_code == 401
    assert c.post("/api/command/next").status_code == 401
    assert c.get("/api/health").status_code == 200            # health stays open


def test_the_admin_token_header_still_works(auth_config, fake):
    c = TestClient(create_app(auth_config, adapter=fake))
    assert c.get("/api/status", headers={"X-Admin-Token": "s3kret"}).status_code == 200
    assert c.get("/api/status", headers={"X-Admin-Token": "wrong"}).status_code == 401


def test_login_with_the_right_token_sets_a_working_cookie(auth_config, fake):
    c = TestClient(create_app(auth_config, adapter=fake))
    assert c.post("/api/login", json={"token": "wrong"}).status_code == 401
    assert c.post("/api/login", json={"token": "s3kret"}).status_code == 200
    assert c.get("/api/status").status_code == 200            # cookie held by client
    c.post("/api/logout")
    assert c.get("/api/status").status_code == 401


def test_the_cookie_cannot_be_forged_without_the_secret(auth_config, fake):
    c = TestClient(create_app(auth_config, adapter=fake))
    c.cookies.set("fppctl_session", "deadbeef" * 8)
    assert c.get("/api/status").status_code == 401


# --------------------------------------------------------- voting leader line
def test_leader_line_is_absent_without_a_voting_url(client):
    s = client.get("/api/status").json()
    assert s["leader"] is None
    assert s["voting_configured"] is False


def test_leader_line_is_pulled_from_the_voting_service(state_dir, fake, monkeypatch):
    def fake_get(url, **kw):
        assert url.endswith("/api/leader")
        return httpx.Response(200, json={"title": "Zero", "votes": 4, "round_id": 7},
                              request=httpx.Request("GET", url))
    monkeypatch.setattr(httpx, "get", fake_get)

    cfg = Config(voting_url="http://voting.local:8000",
                 config_path=state_dir / "c.json", secret_path=state_dir / "s",
                 status_ttl_seconds=0.0)
    c = TestClient(create_app(cfg, adapter=fake))
    s = c.get("/api/status").json()
    assert s["voting_configured"] is True
    assert s["leader"] == {"title": "Zero", "votes": 4}


def test_a_down_voting_service_does_not_break_status(state_dir, fake, monkeypatch):
    def boom(url, **kw):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(httpx, "get", boom)
    cfg = Config(voting_url="http://voting.local:8000",
                 config_path=state_dir / "c.json", secret_path=state_dir / "s",
                 status_ttl_seconds=0.0)
    c = TestClient(create_app(cfg, adapter=fake))
    s = c.get("/api/status").json()
    assert s["status"] == "playing"      # everything else still there
    assert s["leader"] is None


# ------------------------------------------------------------- play a song


def test_song_list_gives_titles_and_one_based_positions(client):
    songs = client.get("/api/playlist/Evening Loop/songs").json()["songs"]
    assert sorted(s["index"] for s in songs) == [1, 2, 3]
    assert {s["title"]: s["index"] for s in songs}["Carol of the Bells"] == 2
    assert client.get("/api/playlist/Nope/songs").status_code == 502


def test_play_song_jumps_within_the_running_playlist_without_a_stop(client, fake):
    fake.control_calls.clear()
    r = client.post("/api/command/play-song",
                    json={"name": "Evening Loop", "index": 3})
    assert r.json()["ok"] is True
    assert [c[0] for c in fake.control_calls] == ["start_playlist_at"]
    assert fake.control_calls[0][1:3] == ("Evening Loop", 3)
    assert fake.control_calls[0][4] is True          # schedule-protected
    assert fake.current_entry().sequence_name.startswith("Zero")


def test_play_song_on_another_playlist_stops_the_running_one_first(client, fake):
    fake.control_calls.clear()
    client.post("/api/command/play-song",
                json={"name": "New Year Countdown", "index": 2, "repeat": False})
    order = [c[0] for c in fake.control_calls]
    assert order.index("stop_now") < order.index("start_playlist_at")
    assert fake.get_status().playlist_name == "New Year Countdown"
    assert fake.repeat is False


def test_play_song_starts_a_stopped_show_without_a_stop(client, fake):
    fake.stop_now()
    fake.control_calls.clear()
    client.post("/api/command/play-song", json={"name": "Evening Loop", "index": 2})
    assert [c[0] for c in fake.control_calls] == ["start_playlist_at"]


def test_play_song_validates_its_input(client):
    post = lambda b: client.post("/api/command/play-song", json=b).status_code
    assert post({"index": 1}) == 400                              # no name
    assert post({"name": "Evening Loop"}) == 400                  # no index
    assert post({"name": "Evening Loop", "index": 0}) == 400
    assert post({"name": "Nope", "index": 1}) == 400
    assert post({"name": "Evening Loop", "index": 99}) == 502     # FPP refuses


def test_song_titles_drop_track_numbers_and_feat_tails_and_sort_a_to_z():
    from fppctl.fpp.adapter import PlaylistEntry
    from fppctl.service.server import _song_title

    def t(media, seq="X.fseq"):
        return _song_title(PlaylistEntry(seq, media, 200.0, True, 1))

    assert t("07 Star Wars Funk final.mp3") == "Star Wars Funk"
    assert t("01 Light the Lights-edited-V3.mp3") == "Light the Lights"
    assert t("Happily Ever After v3 .mp3") == "Happily Ever After"
    assert t("03 A Star To Follow-short-short.mp3") == "A Star To Follow"
    assert t("01 CAN'T STOP THE FEELING! Film final.mp3") == "CAN'T STOP THE FEELING!"
    assert t("01 - Carol of the Bells.mp3") == "Carol of the Bells"
    assert t("3-15 What a Wonderful World (Single.mp3") == "What a Wonderful World"
    assert t("01-04- Linus And Lucy.mp3") == "Linus And Lucy"
    assert t("14 Silent Night (feat. Reba McEntire).mp3") == "Silent Night"
    assert t("01 We Three Kings (feat. Casey Abram.m4a") == "We Three Kings"
    assert t("01 Zero (From the Original Motion Pi.mp3") == "Zero"
    assert t("01 Carol of the Bells - Foster [Instrumental].mp3") == \
        "Carol of the Bells - Foster [Instrumental]"
    assert t("taylorshow2a.mp3", "Taylor Swift Show.fseq") == "Taylor Swift Show"
    assert t("Star Wars Imperial March x Carol of The Bells.mp4") == \
        "Star Wars Imperial March x Carol of The Bells"
    assert t("") == "X"                      # no media at all -> sequence name


def test_song_list_is_alphabetical_but_keeps_fpps_positions(client, fake):
    songs = client.get("/api/playlist/Evening Loop/songs").json()["songs"]
    titles = [s["title"] for s in songs]
    assert titles == sorted(titles, key=str.casefold)
    # Carol of the Bells is the 2nd entry in the playlist: position survives
    assert next(s for s in songs if s["title"] == "Carol of the Bells")["index"] == 2


# --- play-song by sequence name: FPP counts items in its *running* order ----

def _seq(client):
    return {s["title"]: s["sequence"]
            for s in client.get("/api/playlist/Evening Loop/songs").json()["songs"]}


def test_songs_carry_their_sequence_name(client):
    assert all(s["sequence"] for s in
               client.get("/api/playlist/Evening Loop/songs").json()["songs"])


def test_play_song_lands_on_the_right_song_when_randomize_reordered_the_list(client, fake):
    fake.randomize = True
    fake.start_playlist("Evening Loop")          # loads reversed, like a shuffle
    saved = [e.sequence_name for e in fake.playlists["Evening Loop"]]
    assert [e.sequence_name for e in fake.get_running_playlist().entries] != saved
    for want in saved:                           # every song, both directions
        client.post("/api/command/play-song",
                    json={"name": "Evening Loop", "sequence": want})
        assert fake.get_status().sequence_name == want


def test_play_song_by_sequence_reloads_when_the_song_is_not_in_the_running_list(client, fake):
    fake.randomize = True
    fake.start_playlist_at("Evening Loop", 3)     # started partway: list trimmed
    running = {e.sequence_name for e in fake.get_running_playlist().entries}
    missing = next(e.sequence_name for e in fake.playlists["Evening Loop"]
                   if e.sequence_name not in running)
    client.post("/api/command/play-song",
                json={"name": "Evening Loop", "sequence": missing})
    assert fake.get_status().sequence_name == missing


def test_play_song_by_sequence_starts_a_stopped_show_on_that_song(client, fake):
    fake.stop_now()
    want = fake.playlists["Evening Loop"][1].sequence_name
    client.post("/api/command/play-song",
                json={"name": "Evening Loop", "sequence": want})
    assert fake.get_status().sequence_name == want


def test_next_sequence_follows_the_running_order(client, fake):
    fake.randomize = True
    fake.start_playlist("Evening Loop")
    running = [e.sequence_name for e in fake.get_running_playlist().entries]
    assert client.get("/api/status").json()["next_sequence"] == running[1]


# --- FPP 10.3+: an item number is a row of the saved playlist ---------------
@pytest.mark.parametrize("randomize", [True, False])
def test_play_song_lands_on_the_right_song_on_fpp_10(client, fake, randomize):
    fake._version, fake.randomize = "10.6", randomize
    fake.start_playlist("Evening Loop")
    for want in [e.sequence_name for e in fake.playlists["Evening Loop"]]:
        client.post("/api/command/play-song",
                    json={"name": "Evening Loop", "sequence": want})
        assert fake.get_status().sequence_name == want


def test_play_song_starts_a_stopped_show_on_fpp_10(client, fake):
    fake._version, fake.randomize = "10.6", True
    for want in [e.sequence_name for e in fake.playlists["Evening Loop"]]:
        fake.stop_now()
        client.post("/api/command/play-song",
                    json={"name": "Evening Loop", "sequence": want})
        assert fake.get_status().sequence_name == want
