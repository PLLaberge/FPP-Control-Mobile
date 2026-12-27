# Vendored from New-FPP-Voting

`src/fppctl/fpp/` and the contract-test scaffolding are **copied** from the
sister project [New-FPP-Voting](https://github.com/PLLaberge/New-FPP-Voting),
not imported. FPP's plugin manager runs a plain `git clone` (no `--recursive`),
so a submodule would not populate on install; a shared PyPI package is overkill
for two consumers. See that repo's `CLAUDE.md` §"Companion plugin" and this
repo's `CLAUDE.md` decision 1.

## Files that must be kept in step

| This repo | Source in New-FPP-Voting |
|---|---|
| `src/fppctl/fpp/__init__.py` | `src/fppvote/fpp/__init__.py` — **verbatim** |
| `src/fppctl/fpp/adapter.py` | `src/fppvote/fpp/adapter.py` — verbatim **+ the playback-control additions marked below** |
| `src/fppctl/fpp/http.py` | `src/fppvote/fpp/http.py` — verbatim **+ playback-control impls** |
| `src/fppctl/fpp/mqtt.py` | `src/fppvote/fpp/mqtt.py` — verbatim **+ HTTP pass-throughs for the new methods** |
| `src/fppctl/fpp/fake.py` | `src/fppvote/fpp/fake.py` — verbatim **+ playback-control impls** |
| `tests/test_adapter.py` | `tests/test_adapter.py` — see divergences below |
| `tests/fixtures/fpp_responses.py` | `tests/fixtures/fpp_responses.py` — verbatim |
| `tests/fixtures/captured/*` | `tests/fixtures/captured/*` — verbatim (real Pi captures, FPP 9.3) |

## Deliberate divergences

1. **Playback-control write methods + `raw_status()`.** This plugin is a
   *controller*; the voting app only ever needs `start_at_item` and the parsed
   `get_status()`. `adapter.py`, `http.py`, `fake.py` and `mqtt.py` here add:
   `play`, `pause`, `stop_gracefully`, `stop_now`, `next_item`, `prev_item`,
   `restart_playlist`, `start_playlist`, `start_playlist_at`, `set_repeat`, `get_volume`,
   `set_volume`, `extend_playlist`, and `raw_status()` (the whole
   `/api/fppd/status` dict — the poller reads volume / repeat_mode / scheduler
   / position off it). Each addition is fenced with a
   `# --- FPP-Control-Mobile: ... ---` comment.
   The `HttpFppAdapter` endpoints are the exact calls FPP master's own Status
   page makes (referenced in `http.py`), smoke-tested on the real Pi via
   `tools/probe_controls.py` (stage 2). `set_repeat` is the one with no clean
   HTTP path — `HttpFppAdapter` re-starts the current item, `MqttFppAdapter`
   overrides with a clean publish. If any of these land upstream too, move the
   fence comments but keep the code identical.

2. **`tests/test_adapter.py`** drops
   `test_the_sequence_name_is_what_identity_is_built_from` — it depended on
   `fppvote.catalog.parser.slugify`, and this plugin does no song keying. The
   field-mapping it guarded (status returns `sequenceName`, not `mediaName`)
   is still covered by `test_status_reports_what_is_playing`. New tests for
   the write methods are added at the end.

3. **Running-order reads (2026-12-07).** `RunningPlaylist`,
   `parse_running_playlist` and `get_running_playlist()` are copied verbatim
   from New-FPP-Voting (its CLAUDE.md section 17). `start_at_item`'s newer
   `repeat`/`fresh` arguments are *not* copied: this plugin jumps with
   `start_playlist_at`, which already takes `repeat`. The fake gained
   `randomize` to model FPP's shuffle.

4. **FPP 10.3+ item numbers (2026-12-27).** `jumps_by_saved_row` and
   `items_are_saved_rows()` are copied from New-FPP-Voting (its CLAUDE.md
   section 18): from 10.3 an item number is a row of the saved playlist.
   `_play_sequence` and the HTTP `set_repeat` fallback use it. On the `fpp10`
   branch, `pluginInfo.json` sends FPP 10 installs to `fpp10`; set it back to
   `main` on merge.

## Syncing

When New-FPP-Voting's `fpp/` changes, re-copy the file and re-apply the fenced
additions (they are small and self-contained). Run `pytest` here afterward —
the contract tests are the check that nothing moved.
