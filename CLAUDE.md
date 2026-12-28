# FPP-Control-Mobile — project context

Read this before making changes. It records decisions that were made
deliberately and that look arbitrary without the reasoning. Written in the same
style as the sister project **FPP Voting** (`New-FPP-Voting`), which this plugin
is a companion to.

Owner: Paulin Laberge. Runs a Raspberry Pi Christmas / New Year's / (planned)
Halloween light show on FPP. This plugin is the phone-sized controller he uses
on a show night instead of FPP's own Player-Mode dashboard.

Status: **design settled 2026-08-27. Stages 1–6 done** (1–3 2026-08-30, pages
2026-09-01, packaging 2026-09-05). `fpp/` vendored; playback-control writes
verified against the real Pi; FastAPI service + `control.html` /
`settings.html` browser-verified; packaged as an FPP plugin (`pluginInfo.json`,
`menu.inc`, `scripts/`, `deploy/`). 171 tests pass. **Next: stage 7 — install
on the Pi, `control.songvote.ca` tunnel, admin token, MQTT.** One stretch goal
("play this song next") is deliberately deferred — see "Future".

## What this is

FPP's Status / Player-Mode page works badly on a phone and is served only over
the Pi's own WiFi, which is a separate network from the house WiFi — Paulin's
phone drifts onto house WiFi or cellular mid-show and loses the page. This
plugin solves both: a mobile-first layout, served through the **same Cloudflare
Tunnel as FPP Voting** so the URL works from any network.

It is a **controller, not a status screen** — it can stop the show from a
phone. It is private, token-gated, and never handed out as a QR code. Same
trust level as FPP Voting's `/admin`.

### MVP function list (from Paulin's annotated screenshot — the un-crossed items)

Read:
- Currently-playing playlist name
- Currently-playing sequence/song + elapsed / remaining + progress bar
- Next in playlist (sequence name)
- **Most votes** — song name + vote count (from FPP Voting)
- Playlist started at
- Graceful stop at (scheduled stop time)

Write:
- Transport: Play, Previous, Next, Stop Gracefully, Stop Now
- Restart current playlist (from the top)
- Volume: set + mute
- Playlist selector (dropdown) + Repeat toggle
- Extend current playlist / +5 min
- **Quick-switch playlist buttons (configurable)** — a small set of
  Paulin-defined shortcuts, each one tap to jump straight to a named playlist.
  For events where the playlist changes on a schedule and Paulin needs to make
  the switch from his phone, not the desk. See decision 8.

Settings:
- A **Settings screen** within the app (same auth, not a separate privilege
  tier) to define the quick-switch buttons — label + target playlist +
  repeat-on-start per button. This is the `/admin`-flavoured surface Paulin
  flagged; it is small and lives behind the same login as everything else.

"Additional functions as we work through the design" — expected; the layout
should leave room.

---

## Relationship to FPP Voting

**Separate everything.** New repo, new plugin, new systemd unit, new port, new
venv. The two share no process state.

- The **only** runtime link is one HTTP call: this plugin does
  `GET {voting_url}/api/leader` (see decision 2) to get the current vote
  leader. Read-only, and **optional** — if FPP Voting is not installed, is
  down, or the call fails, the vote-leader line shows "—" and everything else
  keeps working.
- This plugin **never opens `fppvote.db`**. That database is FPP Voting's
  private storage; coupling at the schema level is exactly what the HTTP API
  exists to avoid.
- The `fpp/` adapter package is **shared code, copied in** (see decision 1).

**Fully independent, confirmed (Paulin, 2026-08-27).** FPP Voting being
installed, running, or reachable is never a precondition for anything here. The
vote-leader line is the one feature that degrades; nothing else knows FPP
Voting exists.

---

## Architecture decisions

### 1. `fpp/` adapter: copy the files in, document the sync point.

FPP's plugin manager runs a plain `git clone` — no `--recursive` — so a git
submodule or subtree pointing at FPP Voting would not populate on install. A
separately published `fpp-adapter` package is overkill for two consumers.

So: **copy `adapter.py`, `http.py`, `mqtt.py`, `fake.py` and
`tests/test_adapter.py` from FPP Voting into this repo**. The contract tests
come along so "did FPP 10 move something" is answerable here too;
`TESTED_FPP_VERSIONS` discipline carries over unchanged.

Done 2026-08-28. **`VENDORED.md` at the repo root is the sync record** — which
files are verbatim, which carry the fenced playback-control additions, and how
to re-sync when FPP Voting's `fpp/` changes. FPP Voting's own `CLAUDE.md` gained
a matching "Companion plugin" pointer.

### 2. Auth is mandatory, and built first. Token → session cookie.

FPP Voting's `/admin` uses a static `X-Admin-Token` header. That works at a
desk but is awkward on a phone (paste the token on every fresh browser
session). This plugin adds a **token → session-cookie login**: enter the token
once, get a signed cookie good for ~90 days, same as the voter token's
lifetime. The raw `X-Admin-Token` header is still accepted for scripting/curl.

- Cookie signing key: a random secret generated on first install into
  `$MEDIADIR/plugindata/FPP-Control-Mobile/secret`, so it survives a plugin
  reinstall (same reasoning as FPP Voting keeping `fppvote.db` outside the
  git-managed plugin dir).
- Empty token by default = open, for laptop runs where nothing else is
  listening — same default as FPP Voting. **Must be set before the tunnel goes
  up.** `fpp_install.sh` prints the reminder.
- No QR code, ever. The `menu.inc` entry (LAN, behind FPP's own login) is the
  intended way in from the Pi.
- The **Settings screen** (decision 8) sits behind this same login — it is a
  config panel, not a higher privilege tier. Anyone who can work the controls
  can edit the quick-switch buttons.

### 3. The vote leader comes from `GET /api/leader` on FPP Voting.

Landed in FPP Voting **first**, as a standalone additive change, before this
project starts — it is small, self-contained, read-only, and independently
testable, so it has no reason to ride along with this repo's history, and
starting against an endpoint that already exists beats chasing a moving target.

Shape: `GET /api/leader` → `{"title": str|null, "votes": int, "round_id":
int|null}`. `title` is the display title of the current round's top song by the
same tie-break FPP Voting's `winner()` uses; `null` when no round is open or no
votes are in. No auth (same as `/api/state`).

This plugin calls it on each status poll, caches the last good answer, and
shows "—" if it has never had one. A failure here is never logged louder than
`debug` — FPP Voting being absent is a supported configuration, not an error.

### 4. The adapter grows write methods. This is the bulk of the new backend.

FPP Voting's `FppAdapter` Protocol is read-biased: `version`, `get_status`,
`list_playlists`, `get_playlist`, plus the single write `start_at_item`. This
plugin adds, each as a new Protocol method with an `HttpFppAdapter` impl, a
`FakeFppAdapter` impl, and a contract test:

- `play()` / `stop_gracefully()` / `stop_now()`
- `next_item()` / `prev_item()`
- `restart_playlist()` — start the current playlist again from item 1
- `set_volume(int)` / `get_volume()` (mute = set 0, remembering the prior level
  client-side or via a toggle command if FPP has one)
- `start_playlist(name, *, repeat: bool)`
- `set_repeat(bool)` (if FPP exposes it independently of start)
- `extend_playlist(minutes)` — the scheduler "extend" action

`start_at_item` is already flagged as the least-verified call in FPP Voting.
**Every method above is in that same category.** Decision 6 is how we de-risk
it.

### 5. Read side: independent polling. MQTT optional, added later.

Do **not** subscribe to FPP Voting's `/ws` or lean on its follower for state.
This plugin polls `/api/fppd/status` itself (current playlist, sequence,
elapsed/remaining, scheduler block for start/stop times) and
`/api/playlist/<current>` for next-in-playlist. MQTT can be added afterward the
same way FPP Voting layers it (`MqttFppAdapter(HttpFppAdapter(...))`), but HTTP
polling is the baseline.

**Independence is the feature.** The controller has to work when FPP Voting is
down — that is exactly the moment Paulin might be on this page trying to fix
things.

### 6. Verify every FPP write call against the real Pi before trusting the UI.

**Stage 2, the gate.** Two tools:

- `tools/capture_fpp.py` — ported from FPP Voting, plus it grabs
  `/api/system/volume`, `/api/system/status`, `/api/schedule` and
  `/api/commands` (the list of command names this FPP accepts), and warns if
  any command string this plugin sends is missing from it.
- `tools/probe_controls.py` — sends each write call to the real Pi and checks
  the show actually reacted, tiered `safe` / `transport` / `full`, with
  before/after state capture and restore. Gated behind
  `--i-understand-this-controls-the-show`.

The `HttpFppAdapter` write calls (2026-08-30) are **the exact endpoints FPP
master's own Status page uses** — sourced from `www/index.php`, `www/js/fpp.js`
and `www/api/controllers/*.php`, referenced inline in `http.py`. No longer
guesses. Still not run against Paulin's Pi — that is what `probe_controls.py`
is for, and no control-page wiring is trusted until it passes there.

| Method | FPP call it makes | Source |
|---|---|---|
| `play` (resume) | `GET /api/playlists/resume` | playlist.php |
| `stop_now` | `GET /api/playlists/stop` | fpp.js `StopNow` |
| `stop_gracefully` | `GET /api/playlists/stopgracefully` | fpp.js `StopGracefully` |
| `next_item` / `prev_item` | `POST /api/command` `Next` / `Prev Playlist Item` | index.php |
| `start_playlist` | `POST /api/command` `Start Playlist` `[name,repeat,false,false]` | fpp.js `PlayPlaylist` + PlaylistCommands.cpp |
| `restart_playlist` | reads status, `Start Playlist At Item` `[name,1,…]` | (no FPP one-shot exists) |
| `set_repeat` | **no clean HTTP** — restarts current item; MQTT overrides | PlaylistCommands.cpp / MQTT.md |
| `get_volume` / `set_volume` | `GET` / `POST /api/system/volume` `{"volume":n}` | system.php |
| `extend_playlist` | `POST /api/command` `Extend Schedule` `[minutes*60]`, clamp ±(180,720) | fpp.js `ExtendSchedule` |

`restart_playlist` and `set_repeat` cause a brief cut when they fire (both
re-start a playlist item). `set_repeat` over pure HTTP is the one genuinely
awkward control — flagged for Paulin.

### 7. Destructive actions confirm; cheap ones don't.

- **Full confirm** (two-tap "Sure?" or tap-and-hold): Stop Now, Stop
  Gracefully, and the generic playlist **dropdown** switch.
- **Light arm** (tap once → button shows "Tap again for &lt;name&gt;", ~3s
  window): the **quick-switch buttons**. Their whole purpose is speed, so a
  full confirm defeats them, but a bare single tap is too easy to trigger from
  a pocket mid-event. The light arm is the compromise.
- **No confirm:** Play/Pause / Next / Previous / volume / Extend — reversible
  in one tap. Restart *does* confirm (it cuts the show) even though the design
  screenshot grouped it with transport.
- **Transport Play is a Play/Pause toggle** (Paulin, 2026-09-05, from Pi
  feedback — a Play button that does nothing 90% of the time is confusing).
  It pauses a running show and resumes a paused one (`pause` / `play` →
  `/api/playlists/{pause,resume}`); it is *disabled* when the show is fully
  stopped. Starting a stopped playlist is the **Playlist "Start"** button's
  job. A pause keeps `status == "playing"` (parse_status maps FPP's status 4
  that way); the controller's `paused` flag comes off `status_name` in
  `raw_status()`.
- **Repeat toggle: shown only when MQTT is configured** (Paulin, 2026-09-01).
  Over plain HTTP `set_repeat` has no clean path — `HttpFppAdapter` fakes it
  with a re-start of the current item, a brief cut, which is not something to
  hand a viewer a live switch for. With MQTT the change is seamless
  (`MqttFppAdapter` publishes `set/playlist/<name>/repeat`). So the control
  page renders the toggle iff `/api/status` reports `mqtt:true`; otherwise
  repeat is set only when starting a playlist (the dropdown's checkbox, and
  per quick-switch button). MQTT install is a post-deploy follow-up (build
  order step 7).

### 8. Quick-switch buttons + a tiny config file. The only persistent state.

Paulin runs events where the playlist changes on a schedule and he needs to
make the switch from his phone. The generic dropdown (decision 6) does this but
is slow and fiddly on a phone; the quick-switch buttons are 3–6 pre-labelled
one-tap shortcuts for exactly the playlists that night uses.

- **Storage: one JSON file**, `$MEDIADIR/plugindata/FPP-Control-Mobile/config.json`,
  holding the button list (`[{label, playlist, repeat}]`) and any later
  settings. Created empty on install, edited only through the Settings screen,
  survives a plugin reinstall (same dir as the cookie secret). A JSON file is
  proportionate to "a list of 3–6 rows edited a few times a season" — no
  SQLite, no `Store` layer, no migrations. If a second, structurally different
  kind of state ever appears, revisit then (and FPP Voting's `db/store.py` is
  the template).
- **Routes:** `GET /api/config` (button list, sent to the control page) and
  `PUT /api/admin/config` (Settings screen writes). Both behind the same auth
  as everything else.
- **The Settings screen validates** each button's target against
  `list_playlists()` at save time, so a typo'd or deleted playlist name is
  caught then, not on a live tap during an event.
- **A quick-switch (and the Playlist "Start" button) stops the running
  playlist first**, then starts the new one, with a `switch_gap_seconds`
  (0.4s, `FPPCTL_SWITCH_GAP`) pause between. FPP's "Start Playlist" is
  *documented* to replace a running playlist, but Paulin's 2026-09-05 Pi test
  showed his setup wouldn't swap cleanly without the stop — and switching is
  the plugin's whole point, so it pays the gap. `server._switch_playlist`.

### 9. Look: lift FPP Voting's theme wholesale.

Same CSS custom properties, same `Outfit` font, same card + backdrop-blur
style, same dark background. Paulin already approved that look. This being a
control surface, the primary content is a **vertical stack of large labelled
buttons**; a status card at the top mirrors the voter page's "now playing"
card (title, progress bar, elapsed/remaining), with the vote-leader line
directly under it.

### 10. Packaging mirrors FPP Voting exactly, minus the database.

**Done 2026-09-05.** All at the repo root, ported from FPP Voting:

- `pluginInfo.json` — `repoName` `FPP-Control-Mobile`, same 8/9/10 version
  bands, `python3-venv` system dep, no `dependencies.python` (ship-a-venv).
- `menu.inc` — one `status` entry linking to `:$FPPCTL_PORT/` (the control
  page IS the UI; there is no `/admin`), plus a `help` entry to the repo. FPP
  renders `http://` entries as plain external links.
- `scripts/fpp_install.sh` — fresh `venv/` inside the plugin dir, `pip install
  -r requirements.txt`, **no seed step** (no database; the service writes
  `config.json` and `secret` into plugindata itself on first use), `mkdir` +
  `chown $FPPUSER` the plugindata dir *before* the unit starts (a root-owned
  dir = "cannot write session key" on first page load — the sister plugin's
  2026-08-21 bug class), `sed` the unit template, `systemctl enable --now
  fppctl`.
- `deploy/fppctl.service.template` — `Restart=on-failure`, runs
  `$PLUGIN_DIR/venv/bin/uvicorn fppctl.service:app`, sets
  `FPPCTL_STATE_DIR`, `FPPCTL_FPP_URL=http://localhost`, and
  `FPPCTL_VOTING_URL=http://localhost:8000` (wires the sister plugin in by
  default; harmless if absent). `FPPCTL_ADMIN_TOKEN` is a documented
  add-it-yourself line, empty by default.
- `preStart.sh` / `preStop.sh` / `postStop.sh` no-ops, `postStart.sh`
  self-heal — same rationale as FPP Voting (survive an `fppd` hiccup).
- `tests/test_plugin_packaging.py` — 14 static checks (ported).
- `docs/DEPLOY.md` — written 2026-09-05: install via Plugin Manager, set
  `FPPCTL_ADMIN_TOKEN`, add `control.songvote.ca` to the *existing* tunnel's
  ingress, stand up Mosquitto + wire both plugins' `*_MQTT_HOST`. Steps for
  Paulin to run on the Pi.

Env prefix for this service is `FPPCTL_*` (e.g. `FPPCTL_ADMIN_TOKEN`,
`FPPCTL_FPP_URL`, `FPPCTL_VOTING_URL`, `FPPCTL_PORT`).

### 11. The status view is a TTL cache, not a follower loop.

New-FPP-Voting runs a background `Follower` task that ticks every second
because the vote handover must fire ~2s before a song ends. **Nothing here is
timing-critical** — the control page just wants fresh-ish numbers — so
`service/poller.py` is a plain cache instead: `GET /api/status` calls
`Poller.get()`, which refreshes at most once per `status_ttl_seconds` (default
1s) however many viewers poll, single-flighted by a `threading.Lock`. A
command route calls `poller.invalidate()` so the next read is immediate, and
returns the fresh snapshot in its own response so the page needn't re-poll.
No lifespan task, no `asyncio.create_task`, far less to break. If MQTT is added
later (decision 5) that becomes a real follower-shaped change and this gets
revisited.

One snapshot is built from **one `adapter.get_status()` + one
`adapter.raw_status()`** (the vendored `raw_status` addition — see
`VENDORED.md`): the parsed status for playing/idle/timing, the raw body for
volume, `repeat_mode`, the `scheduler` block (started-at / graceful-stop-at)
and position/count. Plus `get_playlist` (cached) for "next in playlist" and
one short-timeout GET to the voting `/api/leader`. Every one of those beyond
`get_status()` is guarded — a failure degrades one field, never the snapshot.

Auth (`service/auth.py`): the token is exchanged once at `POST /api/login` for
a signed session cookie (`hmac(secret, sentinel)`, 90 days) so a phone isn't
pasting `X-Admin-Token` every session; the header still works for scripting.
Empty `admin_token` = open, same as New-FPP-Voting's `/admin`. `/api/health`
is the only endpoint left unauthenticated.

---

## Build order

Mirrors FPP Voting's staged approach. Stages 1–5 run entirely on a laptop
against `FakeFppAdapter` — no Pi needed.

1. ~~**Vendored adapter + write methods + `FakeFppAdapter` support + contract
   tests.**~~ **Done 2026-08-28.** `src/fppctl/fpp/` + `tests/test_adapter.py`
   + `tests/fixtures/` copied from FPP Voting; 11 playback-control write
   methods (`play`, `stop_gracefully`, `stop_now`, `next_item`, `prev_item`,
   `restart_playlist`, `start_playlist`, `set_repeat`, `get_volume`,
   `set_volume`, `extend_playlist`) added to the Protocol + all three
   adapters; contract tests green (105 pass, 1 skip).
2. ~~**Confirm every write call against FPP.**~~ **Done 2026-08-30.**
   `HttpFppAdapter`'s calls rewritten from guesses to FPP master's own
   Status-page endpoints (decision 6 table); `tools/capture_fpp.py` +
   `tools/probe_controls.py` written; Paulin ran `probe_controls.py --tier
   full` against the Pi — 11/12 PASS, 0 FAIL (`extend_playlist` accepted,
   inconclusive with no schedule running); captures refreshed and committed.
3. ~~**Service**~~ **Done 2026-08-30.** `src/fppctl/service/`:
   `config.py` (`FPPCTL_*` env), `appconfig.py` (quick-switch JSON store),
   `auth.py` (token → signed session cookie), `poller.py` (a **TTL cache, not
   a follower loop** — see decision 11), `server.py` (`create_app`). Routes:
   `GET /api/status` `/api/health` `/api/config` `/api/auth`,
   `PUT /api/admin/config`, `POST /api/login` `/api/logout`
   `/api/command/{action}` (11 actions via a dispatch table). 137 tests pass.
   `GET /` / `GET /settings` return 503 until stage 4 builds the pages.
4. ~~**The pages**~~ **Done 2026-09-01.** `web/static/control.html` and
   `settings.html` — vanilla JS, New-FPP-Voting's dark theme, inline-SVG icon
   sprite (no third-party fetch, no build). Control page polls `/api/status`
   every 1.5s and applies a command's returned snapshot immediately;
   destructive buttons (Stop Now / Stop Gracefully / Restart / playlist Start)
   two-tap confirm, quick-switch buttons light-arm ("Tap again"), Play/Prev/
   Next fire straight away. Repeat toggle is rendered only when `/api/status`
   reports `mqtt:true` (Paulin's call 2026-09-01 — see decision 7 note).
   Login gate overlay when a token is required. `tests/test_pages.py` checks
   it headless (every id exists, every URL is a real route, the confirm/hidden
   wiring is present); verified in a real headless Chromium too. 157 tests
   pass.
5. **Vote-leader integration** — ~~poller already calls FPP Voting's
   `/api/leader` with graceful degradation~~ **wired in stage 3**; the control
   page's "Most votes" row is in `control.html` (shows only when
   `voting_configured` and a leader exists). Effectively done — nothing left
   but seeing it against a live voting service.
6. ~~**Package as a plugin**~~ **Done 2026-09-05** — the decision-10 file set,
   ported from FPP Voting. 14 static packaging checks pass. Not yet installed
   on a Pi.
7. **Install on the Pi, add to the tunnel, set the admin token, stand up
   MQTT.** Needs the real Pi. `docs/DEPLOY.md` is written (2026-09-05) — four
   parts: install, `control.songvote.ca` on the existing tunnel, Mosquitto +
   `*_MQTT_HOST` on both plugins, quick-switch buttons. Paulin runs it.

---

## Prerequisite in the sister repo

`GET /api/leader` must land in **FPP Voting** (`New-FPP-Voting`) before stage 5
here — ideally before stage 1, so it is never a moving target. See decision 3
for the shape.

---

## Future — not v1

### "Play this song next" (override the vote)

Paulin flagged this as a stretch goal. It is bigger than it looks because it
**flips the relationship with FPP Voting from read-only to a narrow write**,
and it needs a defined behaviour for when FPP Voting is not running.

Two implementation paths, to be chosen when this is actually scheduled:

- **Voting is running** — the clean path is a new authed endpoint on FPP
  Voting, e.g. `POST /api/admin/force-winner {song_key}`, that records a manual
  winner override on the current round so FPP Voting's *existing* handover
  machinery (`set_winner` + the follower's lead-time jump) plays it. No second
  piece of code racing the follower to command FPP.
- **Voting is not running** — FPP-Control-Mobile falls back to calling
  `start_at_item(playlist, index)` on FPP directly, at song-end, itself.

The race to avoid: both this plugin *and* FPP Voting's follower issuing
`start_at_item` for the same round from different logic. The override endpoint
is what keeps there being one driver. Design this properly before building it;
do not bolt a direct `start_at_item` onto the control page as a shortcut while
FPP Voting is also running.

### Play a specific song (shipped 2026-12-01)

The "Play a Song" card on the control page lists the songs of whichever
playlist the Playlist `<select>` shows (`GET /api/playlist/<name>/songs`) and
a two-tap **Play song** button fires `POST /api/command/play-song {name,
index, repeat}`. It calls the new adapter method `start_playlist_at` — FPP's
`Start Playlist At Item` with `repeat` and `scheduleProtected`, the same
command `restart_playlist`/`set_repeat` use — rather than the vote handover's
`start_at_item`, which carries neither flag. It stops the running playlist
first only when the song is on a *different* playlist (same gap as
`_switch_playlist`); inside the running one it just jumps.

This is "play this song **now**", a manual override like Next/Prev, not the
deferred "play this song **next**" above. FPP Voting's follower sees a new
song and opens a fresh round exactly as it does for Next, so there is no
second driver racing it for a round.

### Plugin icon for FPP 10's Plugin Manager

Asked for by Paulin 2026-12-28; same item in FPP Voting, so design the two as a
pair. Put an `icon.png` (128x128 or 256x256) in this repo's root; FPP 10 shows
it with no code change, and shows initials without one.

### FPP 11: use POST for the playlist controls

FPP 10.3 deprecated state-changing GET routes and FPP 11 will require POST.
Affected here: every `_rest()` call in `fpp/http.py` (`/api/playlists/stop`,
`stopgracefully`, `pause`, `resume`) and `tools/probe_controls.py`. The POST form
arrived in 10.3, so change it only once no player on 9.x is in use, or fall back
to GET. FPP 11 is expected around summer 2027, so do this in spring 2027.
Noted 2026-12-28; the vendored adapter in FPP Voting has one such call.

### Anything else

Name further "additional functions" as they come up, so the layout reserves
space rather than being retrofitted.

---

## Conventions (inherited from FPP Voting)

- Python 3.11+, FastAPI, vanilla JS. No build step, no npm on the Pi.
- Ship a venv inside the plugin folder. Do not touch system packages.
- `pytest` from the repo root. Tests must pass before a commit.
- All FPP access goes through the `fpp/` adapter. No exceptions.
- Prefer boring and observable over clever: systemd over `ps | grep`, a health
  endpoint, structured logs, graceful degradation when FPP is unreachable.
