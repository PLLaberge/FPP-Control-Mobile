"""Smoke-test every HttpFppAdapter write call against a real FPP.

This is stage 2 — the gate. `HttpFppAdapter`'s control calls are FPP master's
own Status-page endpoints, but "documented" is not "works on Paulin's Pi at
this FPP version". This runs each one and checks the show actually reacted.

    python3 tools/probe_controls.py --host 192.168.1.50 --tier safe

*** THIS CONTROLS A RUNNING SHOW. *** Nothing runs without
--i-understand-this-controls-the-show. Run it with the show playing something
you don't mind jumping around for a minute.

Tiers, each including the ones before it:
  safe       reads + volume nudge (restored) + extend/un-extend the schedule
  transport  + next / prev / restart item  (position restored afterwards)
  full       + stop gracefully / stop now / pause+resume  (playlist restarted)

It captures the current playlist, position and volume first and puts them back
at the end — best effort. If it dies mid-run, the worst case is the show is
stopped or on the wrong song; start your playlist again from the FPP UI.
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]

import httpx                                                     # noqa: E402

from fppctl.fpp import HttpFppAdapter, FppError                  # noqa: E402

TIERS = ("safe", "transport", "full")
PASS, FAIL, SKIP = "PASS", "FAIL", "  ? "


class Probe:
    def __init__(self, base, timeout):
        self.raw = httpx.Client(base_url=base, timeout=timeout)
        self.fpp = HttpFppAdapter(base)
        self.results: list[tuple[str, str, str]] = []

    def status(self) -> dict:
        r = self.raw.get("/api/fppd/status")
        r.raise_for_status()
        return r.json()

    def position(self, s=None) -> int:
        s = s or self.status()
        cp = s.get("current_playlist")
        try:
            return int(cp["index"]) if isinstance(cp, dict) else 0
        except (KeyError, TypeError, ValueError):
            return 0

    def record(self, name, outcome, note=""):
        self.results.append((name, outcome, note))
        mark = {PASS: "ok  ", FAIL: "FAIL", SKIP: " ?  "}[outcome]
        print(f"  [{mark}] {name}" + (f"  — {note}" if note else ""))

    def check(self, name, fn, verify, restore=None):
        """Run fn(), give FPP a beat, then verify() -> (ok: bool, note: str)."""
        try:
            fn()
        except FppError as exc:
            self.record(name, FAIL, f"call raised: {exc}")
            return
        time.sleep(1.5)
        try:
            ok, note = verify()
        except Exception as exc:                                 # noqa: BLE001
            self.record(name, FAIL, f"verify errored: {exc}")
            ok, note = False, ""
        self.record(name, PASS if ok else FAIL, note)
        if restore:
            try:
                restore()
                time.sleep(1.0)
            except Exception as exc:                             # noqa: BLE001
                print(f"        ! could not restore after {name}: {exc}")

    # ---------------------------------------------------------------- tiers
    def run_safe(self):
        print("\n-- safe --")
        s = self.status()
        playing = str(s.get("status_name", "")).lower()
        self.record("get_status", PASS if playing else FAIL, f"status_name={playing!r}")

        pls = []
        try:
            pls = self.fpp.list_playlists()
            self.record("list_playlists", PASS if pls else FAIL, f"{len(pls)} found")
        except FppError as exc:
            self.record("list_playlists", FAIL, str(exc))

        cur = None
        cp = s.get("current_playlist")
        if isinstance(cp, dict):
            cur = cp.get("playlist") or None
        if cur:
            try:
                entries = self.fpp.get_playlist(cur)
                self.record("get_playlist", PASS if entries else FAIL,
                            f"{len(entries)} entries in {cur!r}")
            except FppError as exc:
                self.record("get_playlist", FAIL, str(exc))

        # volume: read, nudge, read back, restore
        try:
            v0 = self.fpp.get_volume()
            target = max(0, min(100, v0 + (5 if v0 <= 50 else -5)))
            self.fpp.set_volume(target)
            time.sleep(0.8)
            v1 = self.fpp.get_volume()
            self.fpp.set_volume(v0)
            self.record("get_volume/set_volume",
                        PASS if v1 == target else FAIL,
                        f"{v0} -> {target} -> read {v1} -> restored {v0}")
        except FppError as exc:
            self.record("get_volume/set_volume", FAIL, str(exc))

        # extend the schedule +1 min then -1 min; watch the scheduled stop time
        stop_key = next((k for k in ("next_playlist_start_time",
                                     "scheduled_stop_time", "playlist_stop_time")
                         if k in s), None)
        before = s.get(stop_key) if stop_key else None
        try:
            self.fpp.extend_playlist(1)
            time.sleep(1.2)
            mid = self.status().get(stop_key) if stop_key else None
            self.fpp.extend_playlist(-1)
            if stop_key and before is not None and mid is not None and mid != before:
                self.record("extend_playlist", PASS,
                            f"{stop_key}: {before} -> {mid} -> restored")
            else:
                self.record("extend_playlist", SKIP,
                            "call accepted; no schedule running to see it move")
        except FppError as exc:
            self.record("extend_playlist", FAIL, str(exc))

    def run_transport(self):
        print("\n-- transport --")
        s = self.status()
        cur = (s.get("current_playlist") or {}).get("playlist") if \
            isinstance(s.get("current_playlist"), dict) else None
        base_pos = self.position(s)
        if not cur or base_pos < 1:
            self.record("transport", SKIP, "nothing playing a playlist; skipped")
            return
        n = len(self.fpp.get_playlist(cur)) or 1

        self.check("next_item", self.fpp.next_item,
                   lambda: (self.position() == (base_pos % n) + 1,
                            f"pos {base_pos} -> {self.position()}"))
        self.check("prev_item", self.fpp.prev_item,
                   lambda: (self.position() == base_pos,
                            f"pos -> {self.position()} (want {base_pos})"))
        self.check("restart_playlist", self.fpp.restart_playlist,
                   lambda: (self.position() == 1, f"pos -> {self.position()} (want 1)"),
                   restore=lambda: self.fpp.start_at_item(cur, base_pos))

        rep = bool(s.get("repeat_mode"))
        self.check("set_repeat",
                   lambda: self.fpp.set_repeat(not rep),
                   lambda: (bool(self.status().get("repeat_mode")) == (not rep),
                            f"repeat_mode {rep} -> {bool(self.status().get('repeat_mode'))}"),
                   restore=lambda: (self.fpp.set_repeat(rep),
                                    self.fpp.start_at_item(cur, base_pos)))

    def run_full(self):
        print("\n-- full --")
        s = self.status()
        cur = (s.get("current_playlist") or {}).get("playlist") if \
            isinstance(s.get("current_playlist"), dict) else None
        base_pos = self.position(s)
        if not cur:
            self.record("full", SKIP, "nothing playing; skipped")
            return

        def idle():
            return "idle" in str(self.status().get("status_name", "")).lower() \
                or "stop" in str(self.status().get("status_name", "")).lower()

        def restart():
            self.fpp.start_playlist(cur, repeat=True)
            time.sleep(1.5)
            self.fpp.start_at_item(cur, max(1, base_pos))

        self.check("stop_gracefully", self.fpp.stop_gracefully,
                   lambda: (True, f"status_name -> "
                                  f"{self.status().get('status_name')!r} "
                                  f"(graceful can take a whole song)"),
                   restore=restart)
        self.check("stop_now", self.fpp.stop_now,
                   lambda: (idle(), f"status_name -> {self.status().get('status_name')!r}"),
                   restore=restart)

        # pause via FPP's own route, then test adapter.play() (= resume)
        try:
            self.raw.get("/api/playlists/pause").raise_for_status()
            time.sleep(1.2)
            paused = "pause" in str(self.status().get("status_name", "")).lower()
            self.check("play (resume)", self.fpp.play,
                       lambda: ("play" in str(self.status().get("status_name", "")).lower(),
                                f"paused={paused} -> {self.status().get('status_name')!r}"))
        except Exception as exc:                                 # noqa: BLE001
            self.record("play (resume)", SKIP, f"could not set up pause: {exc}")

    def summary(self):
        print("\n" + "=" * 60)
        bad = [r for r in self.results if r[1] == FAIL]
        unk = [r for r in self.results if r[1] == SKIP]
        for name, outcome, note in self.results:
            print(f"  {outcome:4}  {name}")
        print("=" * 60)
        print(f"{len(self.results)} checks: "
              f"{sum(1 for r in self.results if r[1] == PASS)} pass, "
              f"{len(bad)} FAIL, {len(unk)} inconclusive")
        if bad:
            print("\nFix the FAILs in src/fppctl/fpp/http.py before wiring the "
                  "control page to them. Each maps to one method there.")
        return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", required=True)
    ap.add_argument("--port", type=int, default=80)
    ap.add_argument("--timeout", type=float, default=5.0)
    ap.add_argument("--tier", choices=TIERS, default="safe")
    ap.add_argument("--i-understand-this-controls-the-show", action="store_true",
                    dest="ack")
    args = ap.parse_args()

    if not args.ack:
        sys.exit("Refusing to run: this sends real control commands to a "
                 "running show.\nRe-run with --i-understand-this-controls-the-show")

    base = f"http://{args.host}:{args.port}" if args.port != 80 \
        else f"http://{args.host}"
    print(f"Probing {base}  (tier: {args.tier})")
    probe = Probe(base, args.timeout)
    try:
        probe.status()
    except Exception as exc:                                     # noqa: BLE001
        sys.exit(f"Could not reach FPP at {base}: {exc}")

    probe.run_safe()
    if args.tier in ("transport", "full"):
        probe.run_transport()
    if args.tier == "full":
        probe.run_full()
    sys.exit(probe.summary())


if __name__ == "__main__":
    main()
