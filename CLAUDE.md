# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Local web app that ranks a Steam backlog and wishlist (plus manual entries from any platform) into "play first → play last".

## Commands

```bash
uv run backlog        # http://127.0.0.1:8000, DB in ./backlog.db
uv run pytest         # tests (real SQLite, saved HTTP fixtures, stub sources)
uvx pyright --pythonpath .venv/bin/python backlog   # typecheck
```

Keys and the machine are entered at `/settings` and stored in SQLite; `.env` (see `.env.example`) is the fallback for keys. Emulator requirements are in `config.toml`. Friends run their own copy, so nothing personal belongs in the repo.

## Architecture

- `backlog/models.py`, `backlog/scoring.py` — pure core: `Game`, normalized weighted score, availability (`native|gfn|emulation|impossible|unknown`), groups.
- `backlog/sources/*` — one module per external site; each has a pure `parse_*` (tested on `tests/fixtures`) plus a thin async fetch.
- `backlog/sync.py` — imperative shell; `Sources` dataclass is the seam tests stub.
- `backlog/sources/machine.py` — hardware detection (Windows: PowerShell + registry, Linux: `/proc`, `nvidia-smi`/`lspci`).
- `backlog/db.py` — SQLite, one column per `Game` field, missing columns are added on connect; `settings` table holds weights, keys, the machine and per-platform emulator verdicts.
- `backlog/web/` — FastAPI + Jinja + HTMX, precompiled Tailwind and local HTMX/Flowbite. Shared classes (`btn`, `field`, …) are in `scripts/tailwind.css`. Run `sh scripts/build-assets.sh` after template style changes. `recalc` event on `body` reloads the table.

Specs: `docs/superpowers/specs/`. Table design prototypes live on branch `prototype/ui-tables`. Scoring prototype (rank-sum vs normalized; normalized won) lives on branch `prototype/scoring`.

## Key constraints

- Manual overrides (`*_override`) always win over auto values; sync fills only missing data and never deletes games.
- HLTB: undocumented `/api/search/site` (+ `/init` token); needs `wreq` Chrome emulation (plain clients get 403). It ignores `rangeYear`, so the year filter is client-side; Steam games are verified via `profile_steam` on the game page. Metacritic is an HTML regex. Both are fragile; a failing source is logged and skipped.
- A friend's library is a separate database `profiles/<steam id>.db`; keys and the chosen profile stay in `backlog.db`. Pages send `X-Profile`, so a tab opened before a switch gets 409 and reloads.
- Status is guessed once for new library games (`auto_status`), never after the user has chosen one.
- `hltb_url` / `score_url` are pages the user linked by hand: that source is then read only from there, never searched.
- Covers: `cover_url` comes from Steam `GetItems` (new games have hashed paths, never guess the URL), else Metacritic/OpenCritic; NULL = not looked up, `""` = nothing found. Originals and versioned 160×75 WebP thumbnails are cached in `covers/` by URL hash.
- OpenCritic needs a RapidAPI key and is skipped without one.
- Hardware check: `gemini-2.5-flash-lite` if `GEMINI_API_KEY` is set, else Claude `claude-haiku-5-5`, against MINIMUM requirements; skipped without a key or a saved machine; results are cached per game / per emulator platform.
- Strip `™ ® ©` (`clean_title`) before any search.
