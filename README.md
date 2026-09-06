# FPP-Control-Mobile

A phone-sized controller for an [FPP](https://github.com/FalconChristmas/fpp)
light-show player. It replaces FPP's Status / Player-Mode dashboard with a
mobile-first layout carrying just the controls needed on a show night —
transport, volume, playlist switching, scheduled-stop and extend — plus
one-tap **quick-switch** buttons for events where the playlist changes on a
schedule.

Companion to [New-FPP-Voting](https://github.com/PLLaberge/New-FPP-Voting): if
that plugin is also installed, this one shows the current vote leader for the
playing song. It works fine without it.

**This is a controller, not a status screen** — it can stop the show. It is
private and token-gated; it is never exposed without authentication and never
handed out as a QR code.

## Status

Stages 1–6 done: the FPP adapter (vendored from FPP Voting, verified against a
real Pi), the FastAPI service (`GET /api/status`, `POST /api/command/{action}`,
token→cookie auth, quick-switch config), the `control.html` / `settings.html`
pages, and the FPP plugin packaging (`pluginInfo.json`, `menu.inc`, `scripts/`,
`deploy/`). Not yet installed on a Pi. Try it locally:

```
FPPCTL_FAKE=1 uvicorn fppctl.service:app --port 8001
```

then open <http://localhost:8001/>. See [`CLAUDE.md`](CLAUDE.md) for the design
and [`VENDORED.md`](VENDORED.md) for what's shared with FPP Voting.

## Relationship to FPP Voting

- Separate service, separate systemd unit (`fppctl.service`), separate port
  (8001), separate venv.
- The only runtime link is one optional read-only HTTP call to FPP Voting's
  `GET /api/leader`.
- The `fpp/` adapter package is shared code, copied from FPP Voting and kept
  in step by hand.
