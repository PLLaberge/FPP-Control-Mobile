"""control.html and settings.html, checked without a browser.

No npm on the Pi, no build step, no JS test runner. What is still worth
checking statically: every element the script reaches for exists, every URL it
calls is a real route, the confirm/degrade behaviour the design calls for is
actually wired, and elements hidden from JS have the CSS override that makes
`el.hidden = true` do anything.

Same shape as New-FPP-Voting's tests/test_vote_page.py.
"""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fppctl.fpp import from_catalog
from fppctl.service import Config, create_app

STATIC = Path(__file__).resolve().parents[1] / "src" / "fppctl" / "web" / "static"
CONTROL = (STATIC / "control.html").read_text()
SETTINGS = (STATIC / "settings.html").read_text()


def _script(html: str) -> str:
    return html[html.rindex("<script>"):html.rindex("</script>")]


CONTROL_JS = _script(CONTROL)
SETTINGS_JS = _script(SETTINGS)


@pytest.fixture
def client(tmp_path):
    fake = from_catalog({
        "Evening Loop": [("a.fseq", "A", "2:00"), ("b.fseq", "B", "3:00")],
        "Countdown": [("c.fseq", "C", "1:00")],
    })
    fake.start_at_item("Evening Loop", 1)
    cfg = Config(config_path=tmp_path / "config.json",
                 secret_path=tmp_path / "secret", status_ttl_seconds=0.0)
    return TestClient(create_app(cfg, adapter=fake))


# ------------------------------------------------------------- id wiring
def _ids_used(js: str) -> set[str]:
    used = set(re.findall(r'\$\("#([A-Za-z0-9_-]+)"\)', js))
    used |= set(re.findall(r'getElementById\("([A-Za-z0-9_-]+)"\)', js))
    # showRow("rowId", "valId", ...) builds "#" + those
    for a, b in re.findall(r'showRow\("(\w+)",\s*"(\w+)"', js):
        used |= {a, b}
    # for(const id of ["a","b",...]) $("#" + id)
    for arr in re.findall(r'for\(const id of \[([^\]]+)\]\)', js):
        used |= set(re.findall(r'"([A-Za-z0-9_-]+)"', arr))
    return used


@pytest.mark.parametrize("html,js", [(CONTROL, CONTROL_JS), (SETTINGS, SETTINGS_JS)])
def test_every_element_the_script_reaches_for_exists(html, js):
    defined = set(re.findall(r'id="([^"]+)"', html))
    missing = _ids_used(js) - defined
    assert missing == set(), f"script uses ids with no element: {missing}"


@pytest.mark.parametrize("js", [CONTROL_JS, SETTINGS_JS])
def test_every_url_the_page_calls_is_a_real_route(client, js):
    routes = {getattr(r, "path", None) for r in client.app.routes}
    called = set(re.findall(r'"(/api/[a-z/-]+)"', js))
    # the command routes are hit as "/api/command/" + action — normalise to
    # the one real path parameter route
    # likewise "/api/playlist/" + name + "/songs"
    def norm(c):
        if c.startswith("/api/command"):
            return "/api/command/{action}"
        if c.startswith("/api/playlist"):
            return "/api/playlist/{name}/songs"
        return c.rstrip("/")
    called = {norm(c) for c in called}
    assert called, "expected the page to call the API"
    assert called <= routes, f"page calls routes that do not exist: {called - routes}"


# ------------------------------------------------------------- serving
def test_the_service_serves_both_pages(client):
    r = client.get("/")
    assert r.status_code == 200 and "Show Control" in r.text
    assert "no-cache" in r.headers.get("cache-control", "")
    r = client.get("/settings")
    assert r.status_code == 200 and "Quick-Switch Buttons" in r.text
    assert "no-cache" in r.headers.get("cache-control", "")


def test_no_request_either_page_makes_can_404(client):
    for path in ("/", "/settings", "/api/status", "/api/config", "/api/auth", "/api/health"):
        assert client.get(path).status_code == 200, path


def test_the_status_payload_carries_what_the_control_page_renders(client):
    s = client.get("/api/status").json()
    for field in ("status", "paused", "fpp_reachable", "playlist", "title",
                  "sequence", "seconds_elapsed", "seconds_remaining",
                  "seconds_total", "next_sequence", "volume", "repeat",
                  "started_at", "graceful_stop_at", "leader", "playlists",
                  "voting_configured", "mqtt"):
        assert field in s, f"control.html renders {field} but /api/status omits it"


def test_the_config_payload_carries_buttons_and_playlists(client):
    c = client.get("/api/config").json()
    assert set(c) == {"buttons", "playlists"}
    assert c["playlists"] == ["Countdown", "Evening Loop"]


# ------------------------------------------------- design decisions, wired
def test_the_repeat_toggle_is_gated_on_mqtt():
    """CLAUDE.md decision 11 / stage-4 call: no live Repeat toggle over plain
    HTTP (it would cost a restart). Shown only when the server reports MQTT."""
    assert "state.mqtt" in CONTROL_JS
    assert '$("#repeatRow").hidden = !state.mqtt' in CONTROL_JS
    assert 'id="repeatRow" hidden' in CONTROL, "must start hidden"
    assert re.search(r'\.row\[hidden\]\s*\{\s*display:\s*none', CONTROL), \
        "a .row rule sets display, so .row[hidden]{display:none} is required"


def test_destructive_buttons_need_a_second_tap():
    """Decision 7: Stop Now, Stop Gracefully, Restart and the playlist switch
    confirm; Play/Pause, Prev, Next do not."""
    for bid in ("btnStopNow", "btnStopGraceful", "btnRestart", "btnStartPl"):
        assert re.search(rf'id="{bid}"[^>]*data-confirm=', CONTROL), f"{bid} has no confirm"
        assert f'armable($("#{bid}")' in CONTROL_JS
    assert 'armable($("#btnPlay")' not in CONTROL_JS
    assert '$("#btnPrev").addEventListener("click", () => cmd("previous"))' in CONTROL_JS


def test_transport_play_is_a_play_pause_toggle():
    """Paulin, 2026-09-05: the Transport Play button pauses a running show and
    resumes a paused one — starting a stopped show is the Playlist Start
    button's job."""
    assert 'cmd(state.last && state.last.paused ? "play" : "pause")' in CONTROL_JS
    assert "#i-pause" in CONTROL and "#i-play" in CONTROL
    assert "snap.paused" in CONTROL_JS


def test_the_playlist_select_is_not_yanked_back_after_the_viewer_picks_one():
    """It reset to whatever was playing on the next 1.5s poll, so a switch
    looked like it did nothing (Paulin, 2026-09-05)."""
    assert 'sel.dataset.userPicked' in CONTROL_JS
    assert 'delete $("#plSelect").dataset.userPicked' in CONTROL_JS


def test_quick_switch_buttons_light_arm_before_firing():
    assert 'cmd("quick-switch", {index:i})' in CONTROL_JS
    assert "Tap again" in CONTROL_JS


def test_the_page_has_a_message_for_a_dead_fpp():
    assert "Can't reach FPP" in CONTROL_JS


def test_the_login_gate_appears_only_when_a_token_is_required():
    assert "a.required && !a.authed" in CONTROL_JS
    assert 'id="loginGate" hidden' in CONTROL
    assert re.search(r'\.gate\[hidden\]\s*\{\s*display:\s*none', CONTROL)


def test_volume_slider_is_debounced_and_mute_remembers_the_level():
    assert "clearTimeout(volT)" in CONTROL_JS
    assert "state.lastVolume" in CONTROL_JS


def test_a_command_reply_updates_the_page_without_a_second_poll():
    assert "if(r.status) apply(r.status)" in CONTROL_JS


def test_the_pages_announce_themselves_and_carry_a_favicon():
    for html, tag in ((CONTROL, "fppctl: control page ready"),
                      (SETTINGS, "fppctl: settings page ready")):
        assert tag in html
        assert 'rel="icon"' in html
    for html in (CONTROL, SETTINGS):
        assert 'name="robots" content="noindex"' in html, "private page — keep it out of search"


# ------------------------------------------------- settings page specifics
def test_settings_enforces_the_button_cap_client_side():
    assert "const MAX = 12" in SETTINGS_JS
    assert '$("#addBtn").disabled' in SETTINGS_JS


def test_settings_saves_through_the_admin_route(client):
    routes = {getattr(r, "path", None) for r in client.app.routes}
    assert "/api/admin/config" in SETTINGS_JS
    assert "/api/admin/config" in routes


def test_settings_round_trips_a_button(client):
    r = client.put("/api/admin/config", json={"buttons": [
        {"label": "NYE", "playlist": "Countdown", "repeat": False}]})
    assert r.status_code == 200
    assert client.get("/api/config").json()["buttons"][0]["label"] == "NYE"


def test_hidden_elements_have_the_css_override_that_makes_hidden_work():
    """A class rule with its own display: beats [hidden]{display:none} at equal
    specificity, so el.hidden = true silently does nothing without an explicit
    .class[hidden]{display:none}. Same lesson as vote.html's meter."""
    hidden_ids = set(re.findall(r'\$\("#(\w+)"\)\.hidden\s*=', CONTROL_JS))
    for eid in hidden_ids:
        classes = re.findall(rf'id="{eid}"[^>]*class="([^"]+)"', CONTROL) \
                + re.findall(rf'class="([^"]+)"[^>]*id="{eid}"', CONTROL)
        for cls in " ".join(classes).split():
            if re.search(rf'\.{re.escape(cls)}\s*\{{[^}}]*display:', CONTROL):
                assert re.search(rf'\.{re.escape(cls)}\[hidden\]', CONTROL), \
                    f"#{eid}.{cls} is hidden from JS but has no .{cls}[hidden] override"
