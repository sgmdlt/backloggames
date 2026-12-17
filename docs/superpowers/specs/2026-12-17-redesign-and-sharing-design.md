# Redesign, game panel and running at friends' machines

## Why
The table is hard to scan, wrong HLTB/Metacritic matches cannot be fixed, and the app only fits its author's PC. Friends should be able to run their own copy.

## What was decided with the user
- Look: prototype variant D (branch `prototype/ui-tables`, `prototype/templates/d.html`): Flowbite "advanced table" plus a side panel that opens on row click.
- The panel shows cover, description, matched sources with "Не та игра?" → paste own link, and the edit form.
- Covers must also show in the table; descriptions and covers are cached, not downloaded each time.
- Hardware is entered by hand or detected by the app.
- Each friend runs the app locally, with their own DB and keys. No accounts, no hosting.

## Approaches considered
- Look: A daisyUI dense table, B Flowbite, C HyperUI with side panel. Picked: B's table with C's panel.
- Sharing: local copies (picked) or one hosted site (needs accounts, hosting, and cannot read hardware).
- CSS: CDN Tailwind (picked: no build, same as HTMX today) or a compiled stylesheet. Needs internet on page load.

## Facts found
- Empty covers: the prototype's table guessed `/steam/apps/<id>/capsule_184x69.jpg`. Newer games have a hash in the path, so that URL is 404. `IStoreBrowseService/GetItems` with `include_assets` + `include_basic_info` returns the real path and the Russian short description, 100 games per request.
- A direct HLTB game page gives `game_name` and `comp_main`; a direct Metacritic game page gives the Metascore.
- `db.connect` only creates tables, so new `Game` fields need `ALTER TABLE` on existing DBs.
- Hardware verdicts are never reset when the hardware text changes.

## Design
**Cover and description.** `description` (NULL = not fetched, "" = Steam has none) and `cover_url` are columns filled in batch during Sync. One image per game, `header.jpg`, is used in both table and panel. It is downloaded on first display to `covers/<game id>.jpg` and served locally from then on. If Steam has no image or the game is not from Steam, the cover comes from its Metacritic page, then OpenCritic (needs a key). Only if all fail, a grey placeholder.

**Own links.** `hltb_url`, `score_url` columns. Linking fetches that page at once, stores value, name and URL, and clears the manual override of that value. Later refreshes use the stored page and never search for that source. A bad link or a page without data shows an error in the panel and changes nothing.

**Table.** Columns: #, Игра (cover, platform, missing-data badge), Часы, Оценка (with its source: MC, OC, ST), Начата/Цена, Хайп, Доступность, Балл, Статус. Sticky header, no paging. Search and availability filter run in the browser. Hardware reason and GFN presence move to the panel. Inline hype/status edits still save without re-sorting; saving in the panel re-sorts and keeps the selection.

**Settings page `/settings`.** Machine: CPU, GPU, RAM, OS, with "Определить" that fills the fields but does not save. Keys: Steam ID, Steam, Gemini, Anthropic, OpenCritic. Saved values live in SQLite; `.env` stays as fallback. Saved keys are never sent back to the page; an empty key field keeps the old value. `/` opens settings until Steam ID and machine are set.

**Detection.** Windows: PowerShell. Linux: `/proc`, `nvidia-smi`, else `lspci`. Other systems: manual entry.

**Changing the machine** clears automatic hardware and emulator verdicts and starts a Sync. Manual overrides stay. With Gemini's 4 s spacing, rechecking a library of ~300 games takes about 20 minutes.

**`hardware` leaves `config.toml`**, so friends do not inherit someone else's machine. Without a machine, hardware checks are skipped.

## Not doing
Genres (Steam's batch API has no names), descriptions for non-Steam games, unlinking a link, cover expiry, macOS detection, installers, phone layout.
