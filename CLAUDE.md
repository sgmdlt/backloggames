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

Secrets go in `.env` (see `.env.example`). Hardware and emulator requirements are in `config.toml`.

## Architecture

- `backlog/models.py`, `backlog/scoring.py` — pure core: `Game`, normalized weighted score, availability (`native|gfn|emulation|impossible|unknown`), groups.
- `backlog/sources/*` — one module per external site; each has a pure `parse_*` (tested on `tests/fixtures`) plus a thin async fetch.
- `backlog/sync.py` — imperative shell; `Sources` dataclass is the seam tests stub.
- `backlog/db.py` — SQLite, one column per `Game` field; `settings` table holds weights and per-platform emulator verdicts.
- `backlog/web/` — FastAPI + Jinja + HTMX, no JS build.

Spec: `docs/superpowers/specs/2026-12-15-backlog-ranker-design.md`. Scoring prototype (rank-sum vs normalized; normalized won) lives on branch `prototype/scoring`.

## Key constraints

- Manual overrides (`*_override`) always win over auto values; sync fills only missing data and never deletes games.
- HLTB: undocumented `/api/search/site` (+ `/init` token); needs `wreq` Chrome emulation (plain clients get 403). It ignores `rangeYear`, so the year filter is client-side; Steam games are verified via `profile_steam` on the game page. Metacritic is an HTML regex. Both are fragile; a failing source is logged and skipped.
- OpenCritic needs a RapidAPI key and is skipped without one.
- Hardware check: `gemini-2.5-flash-lite` if `GEMINI_API_KEY` is set, else Claude `claude-haiku-5-5`, against MINIMUM requirements; results are cached per game / per emulator platform.
- Strip `™ ® ©` (`clean_title`) before any search.
