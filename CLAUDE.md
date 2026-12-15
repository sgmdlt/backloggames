# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Two standalone Node.js scripts that enrich a personal game backlog CSV with completion times and Metascores. No build step, no tests, no framework.

## Running the scripts

```bash
node update-times.js       # fill missing "Time to complete" from HowLongToBeat
node update-metascore.js   # fill missing "Metascore" from Metacritic
```

Both scripts are **incremental**: they skip rows that already have data and write results back to the same CSV in-place.

## Data file

`games backlog - Лист1.csv` — columns: `Title, Time to complete, Hype, Already started?, Metascore`

## Architecture

Both scripts share the same pattern:
1. Parse CSV manually (no library — the file has a fixed, simple structure)
2. Filter rows where the target field is empty
3. Hit the external API with a 1500 ms inter-request delay to avoid rate limiting
4. Write the updated CSV back in-place

**`update-times.js`** calls the HowLongToBeat undocumented API directly (not via the installed `howlongtobeat` npm package). It fetches an auth token from `/api/find/init` first and refreshes it on 403s. Time is stored in hours, rounded to nearest 0.5.

**`update-metascore.js`** scrapes Metacritic search results with a regex (`/Metascore (\d+) out/`) — fragile, will break if Metacritic changes its HTML.

## Key constraints

- The `howlongtobeat` npm package is installed but unused; the scripts call the API directly.
- `axios` is in dependencies but unused; both scripts use native `fetch` (Node 18+).
- Title sanitization strips `™`, `®`, `©` before searching — keep this when handling new titles.
