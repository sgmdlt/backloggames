# Backlog Ranker — Design

Local web tool that pulls a Steam library + wishlist, enriches each game, and sorts it into "play first → play last".

## Stack
Python ≥3.13 + uv, FastAPI + Jinja2 + HTMX, SQLite (stdlib `sqlite3`), `wreq` for HTTP, `anthropic` SDK. Runs on `localhost` only. Node scripts and `package.json` removed.

## Lists and statuses
- Two tabs: **Backlog** and **Wishlist**. Both accept manual entries from any platform (no `steam_appid`).
- Status: `backlog | done | dropped | ignored`. New imports get `backlog`. Status tabs filter the Backlog view (default: backlog).
- Hype: `Low | Medium | High | null`; `null` scores as Medium. Filter "no hype" for bulk tagging.
- Sync never deletes. A wishlist game that appears in the owned library moves to Backlog keeping hype/overrides. Manual wishlist entries move via a button.

## Data sources (priority order where several)
- Steam library + playtime: `IPlayerService/GetOwnedGames` (needs `STEAM_API_KEY`, `STEAM_ID`).
- Steam wishlist: `IWishlistService/GetWishlist/v1/?steamid=` (no key).
- Steam store: `store.steampowered.com/api/appdetails?appids=` → `metacritic.score`, `price_overview`, `release_date.coming_soon`, `pc_requirements.minimum`.
- Length: HowLongToBeat `comp_main` (seconds → hours, rounded to 0.5). Reuse `update-times.py` client.
- Score: Steam appdetails metacritic → Metacritic search scrape (`/Metascore (\d+) out/`) → OpenCritic (only if `OPENCRITIC_API_KEY` set) → Steam review % positive → missing.
- GeForce Now: `https://static.nvidiagrid.net/supported-public-game-list/locales/gfnpc-en-US.json`, match by appid parsed from `steamUrl`, `status == "AVAILABLE"`.
- Hardware check: Claude `claude-haiku-5-5` gets minimum requirements text + hardware from config → verdict `runs | no` + one-line reason. Cached per game; re-check by button.
- Emulators: config table `platform → emulator name + requirements text`; checked against hardware the same way, cached per platform. Per-game emulator compatibility is not checked.
- Title sanitization strips `™ ® ©` before any search.
- 1.5 s delay between requests to the same external site.

## Overrides
Manual value always wins over auto: hours, score, started, hardware verdict. The UI shows the name each source matched (HLTB/Metacritic) beside the title.

## Availability (both tabs)
- PC game: hardware `runs` → `native`; else GFN → `gfn`; else `impossible`.
- Non-PC game: emulator `runs` → `emulation`; else GFN → `gfn`; else `impossible`.
- Not yet checked → `unknown` (ranked normally, shown with "?").
- `impossible` games go to an "Impossible" group at the bottom, unscored. Unreleased wishlist games go to a "Not released" group, unscored.

## Scoring (normalized weighted sum, higher = play sooner)
- length = `max(0, 1 − ln(max(h,1)) / ln(100))`
- score = `clamp((s − 50) / 50, 0, 1)`
- started (backlog only) = 0 if not started, else `0.5 + 0.5 × min(1, playtime_h / hours)`; started = override, else playtime ≥ 30 min; progress = 0 when playtime or hours unknown.
- hype: High 1, Medium 0.5, Low 0.
- Missing feature → 0.5.
- total = Σ weight × feature. Default weights 1. Weights per tab, editable with sliders, stored in DB.
- Price and discount are shown but not scored.

## Hardware (config)
Set in `config.toml`. Threshold: minimum requirements.

## One-time import
`games backlog.csv` (Title, Time to complete, Hype, Already started?, Metascore) → Backlog entries as overrides (hours, score, started), hype as-is; title matched to an owned Steam game case-insensitively after sanitization, unmatched become manual entries.

## Sync
Button in UI, runs in a background task, progress shown via polling. Fills only missing auto fields; per-game "refresh" refetches that game's fields. No scheduled sync.
