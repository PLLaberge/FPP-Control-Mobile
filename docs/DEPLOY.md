# Deploying to the Pi

Stages 1–6 ran on a laptop against `FakeFppAdapter`. This is the stage that
needs the real Pi — I have no access to it, so these are steps for you to run.
Come back with what you saw at each **Check**; that's usually enough to unblock
the next step.

Most of the infrastructure already exists from the FPP Voting deploy — the Pi,
`cloudflared`, and the `songvote.ca` domain. This adds:

1. **The plugin itself**, a second systemd service (`fppctl`) on port **8001**.
2. **A second tunnel hostname** — `control.songvote.ca` — pointed at it.
3. **MQTT** (Mosquitto on the Pi) — optional, but it un-hides the Repeat
   toggle and makes both plugins event-driven instead of polling.

Do 1 and confirm it works **on home WiFi** before touching 2. A tunnel in
front of something broken just makes the breakage public.

---

## Part 1 — Install the plugin

### Install

FPP's Plugin Manager installs anything it can `git clone`. The "paste a URL"
box only recognises a URL ending literally in `pluginInfo.json` (a bare repo
URL is silently treated as a search term):

1. **UI Level 3+** in FPP Settings — same as when you installed FPP Voting.
2. **Content Setup → Plugin Manager**.
3. Paste:
   `https://raw.githubusercontent.com/PLLaberge/FPP-Control-Mobile/main/pluginInfo.json`
4. Install. FPP clones into `/home/fpp/media/plugins/FPP-Control-Mobile/` and
   runs `scripts/fpp_install.sh`, which:
   - creates a venv **inside the plugin folder** (never FPP's system Python)
   - makes `/home/fpp/media/plugindata/FPP-Control-Mobile/` and `chown`s it to
     `fpp` — the service writes `config.json` (quick-switch buttons) and
     `secret` (session key) there itself on first use; there is no database
   - installs and starts a systemd service, `fppctl`, on port **8001**

If the Plugin Manager won't take it, SSH in and do it by hand — `-E` matters,
`sudo` otherwise drops `$FPPDIR` and `fpp_install.sh` can't find
`${FPPDIR}/scripts/common`:

```bash
cd /home/fpp/media/plugins
git clone https://github.com/PLLaberge/FPP-Control-Mobile.git
sudo -E bash FPP-Control-Mobile/scripts/fpp_install.sh
```

### Check

```bash
systemctl status fppctl          # active (running)
curl -s http://localhost:8001/api/health | python3 -m json.tool
```

Expect `"ok": true`, `"fpp_reachable": true`, and `"voting_configured": true`
(the service template points `FPPCTL_VOTING_URL` at `http://localhost:8000`).
`"mqtt": false` for now — that's Part 3.

Then, from a phone **on home WiFi**, open `http://<pi-ip>:8001/` — the real
control page against real hardware. Start a playlist on the Pi and check:

- the **now-playing** card tracks it (title, progress, "Next")
- **Previous / Next** move the show
- the **volume** slider changes FPP's volume (watch FPP's own status page)
- **+5 min** — if a schedule is running, its stop time should move

If you want the full sweep again: from your laptop,
`.venv/bin/python tools/probe_controls.py --host <pi-ip> --tier full
--i-understand-this-controls-the-show`.

### Set an admin token — before Part 2

`/` is wide open until you set one, and this page can **stop the show**. Do it
now:

```bash
sudo systemctl edit fppctl
```

Add:

```ini
[Service]
Environment=FPPCTL_ADMIN_TOKEN=<pick something long and random>
```

`sudo systemctl restart fppctl`, then reload `/` — it should show a login gate
before anything else.

### If something's wrong

- **`systemctl status fppctl` failed** — `journalctl -u fppctl -n 50`. Most
  likely `python3-venv` missing on an older FPP: `sudo apt install
  python3-venv` and re-run `scripts/fpp_install.sh` by hand.
- **`"fpp_reachable": false`** — `FPPCTL_FPP_URL` in the unit should be
  `http://localhost`, not the LAN IP.
- **`"voting_configured": false`** — `FPPCTL_VOTING_URL` should be
  `http://localhost:8000`; the FPP Voting service must also be running.
- **Port 8001 taken** — edit `--port` in
  `/etc/systemd/system/fppctl.service`, `daemon-reload`, restart, and set
  `Environment=FPPCTL_PORT=<newport>` too so `menu.inc`'s link follows.
- **"cannot write session key" / 500 on first load** — the plugindata dir is
  root-owned. `sudo chown -R fpp:fpp /home/fpp/media/plugindata/FPP-Control-Mobile`.

---

## Part 2 — Add `control.songvote.ca` to the tunnel

Reuse the existing tunnel (the one serving `songvote.ca` — `cloudflared
tunnel list` shows its name; call it `<TUNNEL>` below). No new tunnel, no new
`cloudflared` service.

```bash
cloudflared tunnel route dns <TUNNEL> control.songvote.ca
```

Edit `/etc/cloudflared/config.yml` — add the new hostname **above** the
catch-all, leaving the existing `songvote.ca` rule untouched:

```yaml
ingress:
  - hostname: songvote.ca
    service: http://localhost:8000
  - hostname: control.songvote.ca      # <-- add this pair
    service: http://localhost:8001
  - service: http_status:404
```

```bash
sudo systemctl restart cloudflared
```

### Check

```bash
systemctl status cloudflared
curl -sI https://control.songvote.ca/api/health
```

From your phone, **off WiFi** (cellular), `https://control.songvote.ca` should
load the control page and prompt for the admin token.

**No QR code for this one** — it's private. Bookmark it / add it to your home
screen.

### If something's wrong

- **404 for everything** — the `hostname:` in `config.yml` must match the DNS
  record exactly. `cloudflared tunnel route dns` can take a few minutes.
- **`songvote.ca` broke** — you edited or reordered its ingress line. The
  catch-all `http_status:404` must stay last; every real hostname goes above
  it.

---

## Part 3 — MQTT (optional, recommended)

Un-hides the Repeat toggle on the control page and makes both plugins react to
song changes instantly instead of polling. ~15 minutes.

### Broker

```bash
sudo apt install mosquitto        # auto-starts, listens on localhost:1883, no auth
systemctl status mosquitto        # active (running)
```

No auth and localhost-only is fine — nothing off the Pi needs to reach it.

### Tell FPP to use it

FPP web UI → **Status/Control → MQTT** (name varies slightly by version):

- Broker / host: `localhost`, port `1883`
- Note the **topic prefix** it shows — usually `falcon/player/<hostname>`.
  Whatever the **last path segment** is (the `<hostname>` part — likely
  `MasterFPP` on your Pi), you need it in the next step.
- Save. Restart fppd if it asks.

### Wire both plugins

```bash
sudo systemctl edit fppctl
```
```ini
[Service]
Environment=FPPCTL_MQTT_HOST=localhost
Environment=FPPCTL_MQTT_FPP_HOSTNAME=MasterFPP
```
(use whatever the prefix's last segment actually is)

```bash
sudo systemctl edit fppvote
```
```ini
[Service]
Environment=FPPVOTE_MQTT_HOST=localhost
Environment=FPPVOTE_MQTT_FPP_HOSTNAME=MasterFPP
```

```bash
sudo systemctl restart fppctl fppvote
```

### Check

```bash
curl -s http://localhost:8001/api/status | python3 -m json.tool | grep mqtt
```

`"mqtt": true`. Reload the control page — a **Repeat playlist** toggle now
appears below the volume slider, and it flips repeat with no cut.

If `"mqtt": true` but the now-playing card looks stale or wrong, the
`*_MQTT_FPP_HOSTNAME` is probably wrong — the plugins are subscribed to a
prefix FPP isn't publishing on. Both fall back to HTTP polling automatically,
so nothing breaks; fix the hostname and restart.

---

## Part 4 — Quick-switch buttons

Once the control page is up and you're logged in: open **Settings** (top
right), add a row per shortcut (label + playlist + repeat), Save. They appear
as one-tap buttons on the control page. A button's playlist must be one FPP
currently knows — Settings rejects an unknown name at save time.

---

## After this works

The build order is done. A real bug that `FakeFppAdapter` never exercised is
what `tools/capture_fpp.py` output and a note back are for — the contract
tests catch it once, not the Pi again for the same class of problem.
