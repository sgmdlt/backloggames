# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Local web app that ranks a Steam backlog and wishlist (plus manual entries from any platform) into "play first → play last".

## Commands

```bash
uv run backlog        # http://127.0.0.1:8000, DB in ./backlog.db
uv run pytest         # tests (real SQLite, saved HTTP fixtures, stub sources)
sh scripts/check.sh   # all checks: tests + typecheck; the Stop hook and CI run it too
```

Keys and the machine are entered at `/settings` and stored in SQLite; `.env` (see `.env.example`) is the fallback for keys. Emulator requirements are in `config.toml`. The optional `uv run backlog-server` mode uses Steam OpenID and separate per-account libraries. Keep personal data and secrets out of the repo.

## Architecture

- `backlog/models.py`, `backlog/scoring.py` — pure core: `Game`, normalized weighted score, availability (`native|gfn|emulation|impossible|unknown`), groups.
- `backlog/sources/*` — one module per external site; each has a pure `parse_*` (tested on `tests/fixtures`) plus a thin async fetch.
- `backlog/sync.py` — imperative shell; `Sources` dataclass is the seam tests stub.
- `backlog/sources/machine.py` — hardware detection (Windows: PowerShell + registry, Linux: `/proc`, `nvidia-smi`/`lspci`).
- `backlog/db.py` — SQLite in WAL mode. Each connection reads a profile-scoped `library` view joining `user_games` to the shared `games` catalog by game_id. Game.id identifies a user_games row. Settings live in `user_settings`.
- `backlog/web/server.py` — Steam session gateway. Each authenticated Steam ID has a fixed library, sync state and application lifespan. The local-only router must stay unmounted here.
- `backlog/web/` — FastAPI + Jinja + HTMX, precompiled Tailwind and local HTMX/Flowbite. Shared classes (`btn`, `field`, …) are in `scripts/tailwind.css`. Run `sh scripts/build-assets.sh` after template style changes. `recalc` event on `body` reloads the table.

Specs: `docs/superpowers/specs/`. Table design prototypes live on branch `prototype/ui-tables`. Scoring prototype (rank-sum vs normalized; normalized won) lives on branch `prototype/scoring`.

## Key constraints

- Manual overrides (`*_override`) always win over auto values; sync fills only missing data and never deletes games.
- HLTB: undocumented `/api/search/site` (+ `/init` token); needs `wreq` Chrome emulation (plain clients get 403). It ignores `rangeYear`, so the year filter is client-side; Steam games are verified via `profile_steam` on the game page. Metacritic is an HTML regex. Both are fragile; a failing source is logged and skipped.
- Legacy `profiles/<steam id>.db` files are imported once into backlog.db. Profiles share Steam AppID metadata. Manual links and their results are personal. Keys and the chosen profile belong to the owner. Pages send `X-Profile`, so a tab opened before a switch gets 409 and reloads.
- Status is guessed once for new library games (`auto_status`), never after the user has chosen one.
- `hltb_url` / `score_url` are pages the user linked by hand: that source is then read only from there, never searched.
- Covers: `cover_url` is the HLTB/IGDB image picked in the add-game dialog, or comes from Steam `GetItems` (new games have hashed paths, never guess the URL), else Metacritic/OpenCritic; NULL = not looked up, `""` = nothing found. Originals and versioned 160×75 WebP thumbnails are cached in `covers/` by URL hash.
- OpenCritic needs a RapidAPI key and is skipped without one.
- Steam PC requirements live in the shared catalogue. Local compatibility combines RAM, CPU and GPU from the profile using a versioned Blender Open Data catalogue. Its explanations appear in the game panel. Gemini or Claude is an opt-in fallback for unknown results. Cached fallback verdicts are personal and tied to the machine, catalogue and minimum requirements.
- Strip `™ ® ©` (`clean_title`) before any search.
