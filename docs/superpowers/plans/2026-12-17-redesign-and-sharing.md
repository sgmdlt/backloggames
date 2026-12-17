# Redesign and Sharing Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship the approved table + side panel design, cached covers and descriptions, own source links, and a settings page that lets friends run their own copy.

**Architecture:** Keep the pure core / thin shell split: parsers stay pure in `backlog/sources/*`, `Sources` stays the stub seam, FastAPI renders HTMX fragments. Steam metadata is fetched in batch during Sync; cover files are cached on first display.

**Tech Stack:** Python 3.13, FastAPI, Jinja2, HTMX 2.0.4, Tailwind 4 browser build, Flowbite 2.5.2 JS, SQLite, wreq, pytest.

**Spec:** `docs/superpowers/specs/2026-12-17-redesign-and-sharing-design.md`

## Global Constraints

- Failing test first. Basic case only, plus the Review Focus cases.
- Manual `*_override` values always win; Sync never deletes games.
- No new Python dependencies, no JS build. UI copy in Russian.
- Query Context7 for FastAPI/HTMX/Tailwind before use; if it is not authenticated, use the official docs.
- Port markup from `prototype/templates/{base,_macros,b,d}.html`; drop the variant switcher and stubs.
- Tests never touch the network: new external calls go through `Sources` or an injected function.
- Full check: `uv run pytest -q` and `uvx pyright --pythonpath .venv/bin/python backlog`.

## Review Focus

- Existing `backlog.db` without the new columns: opens, keeps all data (Task 1).
- Game whose cover is missing on Steam: 404, no broken file cached (Task 2).
- Wrong or non-HLTB/Metacritic link: error shown, game unchanged (Task 3).
- Saving settings with empty key fields: stored keys survive (Task 6).
- Saving the machine unchanged: verdicts are not wiped (Task 6).

---

### Task 1: Columns, migration and batch metadata

**Files:** Modify `backlog/models.py`, `backlog/db.py`, `backlog/sources/steam.py`, `backlog/sync.py`. Test `tests/test_db.py`, `tests/test_steam.py`, `tests/test_sync.py`. Create fixture `tests/fixtures/steam_storeitems_meta.json`.

**Interfaces — Produces:**
- `Game.description`, `Game.cover_url`, `Game.hltb_url`, `Game.score_url`: all `str | None = None`
- `steam.StoreMeta(description: str, cover_url: str | None)`
- `steam.parse_meta(data: dict) -> dict[int, StoreMeta]`, `steam.fetch_meta(appids: list[int]) -> dict[int, StoreMeta]`
- `Sources.meta: Callable[[list[int]], Awaitable[dict[int, StoreMeta]]]`

- [ ] **Step 0:** `prototype/` is untracked on `prototype/ui-tables`: commit it there, then create `feat/redesign` from `main` in a worktree with the spec and this plan.
- [ ] **Step 1: Failing tests**

```python
def test_connect_adds_missing_columns(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    cols = [f.name for f in fields(Game) if f.name not in ("id", "description", "cover_url", "hltb_url", "score_url")]
    old.execute(f"CREATE TABLE games (id INTEGER PRIMARY KEY, {', '.join(cols)})")
    old.execute("INSERT INTO games (title, list, status, platform) VALUES ('Hades', 'backlog', 'done', 'PC')")
    old.commit()
    g = db.all_games(db.connect(path))[0]
    assert (g.title, g.status, g.description) == ("Hades", "done", None)

def test_parse_meta():  # fixture: live GetItems response for 683320 and 3373660, language russian
    meta = steam.parse_meta(load("steam_storeitems_meta.json"))
    assert meta[683320].description.startswith("Грис")
    assert meta[3373660].cover_url == ("https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/3373660/"
                                       "7af754cc405af7db9396a0c1bedff8e7fd213198/header.jpg?t=1789016414")

async def test_sync_fetches_meta_once(conn):
    db.save(conn, Game("GRIS", steam_appid=1))
    stub = Stub(meta_items={1: StoreMeta("О девочке", "https://x/header.jpg")})
    for _ in range(2):
        await sync.sync_all(conn, stub.sources(), EMULATORS, sync.Progress())
    assert db.by_appid(conn, 1).description == "О девочке"
    assert stub.calls["meta"] == 1
```

Use the live values if the recorded fixture's hash or `t=` differ. Adapt `load` to the file's existing fixture helper.

- [ ] **Step 2:** Run the three tests. Expected: FAIL.
- [ ] **Step 3:** In `db.connect`, after `CREATE TABLE`, compare `PRAGMA table_info(games)` with `_COLS` and `ALTER TABLE games ADD COLUMN` the missing ones.
- [ ] **Step 4:** Add `parse_meta`/`fetch_meta`. Request like `fetch_prices` (batches of `PRICE_BATCH`) with `"language": "russian"` and `data_request` `{"include_assets": True, "include_basic_info": True}`. URL = `https://shared.akamai.steamstatic.com/store_item_assets/` + `asset_url_format` with `${FILENAME}` replaced by `assets.header`; no header → `None`. Missing description → `""`.
- [ ] **Step 5:** In `sync_all`, after `_update_wishlist_prices`, call `src.meta` once for games with `steam_appid` and `description is None`; write only `description` and `cover_url` via `update_fields`. No call when the list is empty.
- [ ] **Step 6:** Full check passes. Commit `feat: fetch covers and descriptions from Steam in batch`.

### Task 2: Cover cache

**Files:** Modify `backlog/sources/steam.py`, `backlog/sync.py`, `backlog/web/app.py`, `.gitignore` (`covers/`). Test `tests/test_web.py`.

**Interfaces — Consumes:** `Game.cover_url`. **Produces:** `Sources.cover: Callable[[str], Awaitable[bytes | None]]` (`steam.fetch_cover`; `None` on non-2xx); route `GET /covers/{game_id}`; files in `db_path.parent / "covers" / f"{game_id}.jpg"`.

- [ ] **Step 1: Failing tests** (`Stub` gets `cover: bytes | None`)

```python
def test_cover_downloaded_once(...):   # game with cover_url, stub cover=b"jpg"
    assert client.get("/covers/1").content == client.get("/covers/1").content == b"jpg"
    assert stub.calls["cover"] == 1

def test_missing_cover_is_404_and_not_cached(...):  # stub cover=None
    assert client.get("/covers/1").status_code == 404
    assert not (tmp_path / "covers" / "1.jpg").exists()
```

- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement with `game_id: int`. Look up `cover_url` through `db.get`, never from the request. Return `FileResponse` with `Cache-Control: public, max-age=604800`.
- [ ] **Step 4:** Fallback when Steam has no image, or the game is not from Steam. `metacritic.parse_cover(html) -> str | None` (`og:image`), `metacritic.parse_first_link(html) -> str | None` (first `search-item` game page), `opencritic.parse_cover(data) -> str | None` (`https://img.opencritic.com/` + `images.banner.og`, else `images.box.og`). `Sources.fallback_cover: Callable[[str, str | None], Awaitable[str | None]]` takes title and `score_url`: Metacritic first, then OpenCritic if a key is set. `cover_url`: NULL = not looked up, `""` = nothing found, so each game is searched once. Tests: parsers on fixtures; `test_fallback_cover_when_steam_has_none` (called for a game without Steam image, not for one with it, and not again on the next Sync). "Обновить данные" retries `""`.
- [ ] **Step 5:** Full check passes. Commit `feat: cache covers on disk`.

### Task 3: Own HLTB and Metacritic links

**Files:** Modify `backlog/sources/hltb.py`, `backlog/sources/metacritic.py`, `backlog/sync.py`. Test `tests/test_score_sources.py`, `tests/test_sync.py`. Extend fixture `hltb_game_page.html` with the live page's `"comp_main":85027` game object; create `metacritic_game_page.html` (trimmed `/game/hades/`).

**Interfaces — Produces:**
- `hltb.page_url(url: str) -> str | None`: canonical `https://howlongtobeat.com/game/<id>`, `None` unless host is `howlongtobeat.com` or `www.` and path starts `/game/<digits>`
- `metacritic.page_url(url: str) -> str | None`: same idea, `https://www.metacritic.com/game/<slug>/`
- `hltb.parse_game_page(html) -> Match | None`, `metacritic.parse_game_page(html) -> Match | None`
- `Sources.hltb_page`, `Sources.metacritic_page`: `Callable[[str], Awaitable[Match | None]]`, throttled through the same wrapper instance as that site's search
- `sync.link(conn, game_id: int, url: str, src: Sources) -> str | None`: returns error text, or `None` on success

- [ ] **Step 1: Failing tests**

```python
def test_page_urls():
    assert hltb.page_url("https://howlongtobeat.com/game/62941?x=1") == "https://howlongtobeat.com/game/62941"
    assert metacritic.page_url("https://www.metacritic.com/game/hades/critic-reviews/") == "https://www.metacritic.com/game/hades/"
    assert hltb.page_url("https://evil.com/howlongtobeat.com/game/1") is None

def test_game_pages():
    assert hltb.parse_game_page(HLTB_HTML) == Match("Hades", 23.5)
    assert metacritic.parse_game_page(META_HTML) == Match("Hades", 93)

async def test_link_replaces_value_and_survives_refresh(conn):
    g = db.save(conn, Game("GRIS", hours_auto=99, hours_override=5))
    stub = Stub(hltb=Match("Wrong", 99), hltb_page=Match("GRIS", 3.5))
    assert await sync.link(conn, g.id, "https://howlongtobeat.com/game/1", stub.sources()) is None
    g = await sync.refresh(conn, g.id, stub.sources(), EMULATORS)
    assert (g.hours, g.hltb_name, g.hltb_url) == (3.5, "GRIS", "https://howlongtobeat.com/game/1")
    assert "hltb" not in stub.calls

@pytest.mark.parametrize("url", ["https://example.com/game/x", "https://howlongtobeat.com/game/1"])
async def test_bad_link_changes_nothing(conn, url):  # second case: hltb_page returns None
    g = db.save(conn, Game("GRIS", hours_auto=4))
    assert await sync.link(conn, g.id, url, Stub().sources())
    assert db.get(conn, g.id) == g
```

Add the score twin of the refresh test: linked `score_url` wins over Steam's `appdetails` Metacritic value, and `metacritic` search is not called.

- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement. HLTB hours = first unquoted `"comp_main":(\d+)`, rounded like `_to_match`; 0 → `None`. Metacritic uses `_SCORE` and the `<title>… Reviews` name.
- [ ] **Step 4:** `sync.link` writes only value, name, URL and override (plus `score_source="metacritic"`) via `update_fields`. Errors: `Нужна ссылка вида howlongtobeat.com/game/… или metacritic.com/game/…` and `На этой странице нет данных`. Use `_safe` for fetches.
- [ ] **Step 5:** Linking Metacritic also replaces a cover that did not come from Steam, and drops its cached file.
- [ ] **Step 5b:** `enrich`: with `hltb_url`/`score_url` set, use only that page for the source; `_apply_store` skips its score when `score_url` is set. If the page fails, the value stays empty.
- [ ] **Step 6:** Full check passes. Commit `feat: link games to exact HLTB and Metacritic pages`.

### Task 4: New table

**Files:** Modify `backlog/web/templates/page.html`, `_table.html`, `_sync.html`, `backlog/web/app.py`. Test `tests/test_web.py`.

**Interfaces — Produces:** `<tr id="g{id}" data-title data-av hx-get="/games/{id}/panel" hx-target="#panel">`; `<aside id="panel">`; `#table` reloads itself on the `recalc` event from `body`; `AVAIL` labels dict in `app.py` (values as in the prototype).

- [ ] **Step 1: Failing tests.** Change the tests that pin old markup: `test_incomplete_rows_highlighted` expects one `нет: часы, оценка, доступность`; `test_hardware_and_gfn_columns` expects the labels `GFN` and `Эмулятор`. Add `test_table_shows_cached_cover`: a game with `cover_url` renders `src="/covers/1"` and never the Steam URL; one without renders no `<img`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Port prototype D's page and table. Keep existing routes, the weights form, add-game form, `nohype` and status links, yellow marking of inline edits. Sync button and progress sit in the toolbar, "Пересчитать" and "В Steam: top-20" (with its cookie field) in "Действия". Selects stop click propagation. Load `https://cdn.jsdelivr.net/npm/@tailwindcss/browser@4` and `https://cdn.jsdelivr.net/npm/flowbite@2.5.2/dist/flowbite.min.js`.
- [ ] **Step 4:** Search, availability filter and selected-row highlight are re-applied on `htmx:afterSwap` of `#table`.
- [ ] **Step 5:** Full check passes. Commit `feat: redesign the table`.

### Task 5: Game panel

**Files:** Create `backlog/web/templates/_panel.html`. Modify `backlog/web/app.py`, `page.html`. Test `tests/test_web.py`.

**Interfaces — Consumes:** `sync.link`, `#panel`, `recalc`. **Produces:** `GET /games/{id}/panel`; `POST /games/{id}/link` (form `url`) returning the panel, with `HX-Trigger: recalc` on success.

- [ ] **Step 1: Failing tests**

```python
def test_panel_shows_description_and_sources(setup):
    g = db.save(conn, Game("GRIS", steam_appid=1, description="О девочке", hltb_name="Gris", hw_reason="ok", gfn=True))
    html = client.get(f"/games/{g.id}/panel").text
    assert all(s in html for s in ("О девочке", "Gris", "Не та игра?", "ok"))

def test_link_from_panel(...):  # stub hltb_page=Match("GRIS", 3.5)
    r = client.post(f"/games/{g.id}/link", data={"url": "https://howlongtobeat.com/game/1"})
    assert r.headers["HX-Trigger"] == "recalc" and "3.5" in r.text

def test_bad_link_shows_error(...):
    r = client.post(f"/games/{g.id}/link", data={"url": "https://example.com"})
    assert "Нужна ссылка" in r.text and "HX-Trigger" not in r.headers
```

- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Port the prototype panel as a server-rendered fragment. Source name links to the stored URL if there is one; "Не та игра?" reveals the site's search link and the URL form, already open when that value is missing. Form posts to the existing `PATCH /games/{id}` (still 204) and triggers `recalc` after success. Refresh, "В бэклог" and delete keep their routes; refresh also reloads the panel, the other two close it. Esc and ✕ close it.
- [ ] **Step 4:** Full check passes. Commit `feat: game panel with description and own links`.

### Task 6: Settings page and machine

**Files:** Create `backlog/sources/machine.py`, `backlog/web/templates/settings.html`, `tests/test_machine.py`, `tests/test_settings.py`. Modify `backlog/config.py`, `backlog/sync.py`, `backlog/web/app.py`, `config.toml`, existing tests that build `Config`.

**Interfaces — Produces:**
- `machine.Machine(cpu: str, gpu: str, ram_gb: int, os: str)`, `machine.describe(m: Machine) -> str` → `"CPU: …. GPU: …. RAM: 16 GB. OS: …."`
- `machine.parse_windows(data: dict) -> Machine`, `machine.parse_linux(cpuinfo: str, meminfo: str, gpu: str, os_name: str) -> Machine`, `machine.detect() -> Machine | None`
- `Config` loses `hardware`; `config.with_saved(cfg: Config, saved: dict[str, str]) -> Config` (non-empty saved values win)
- DB settings keys `machine` (dict) and `keys` (dict with `steam_id`, `steam_api_key`, `gemini_api_key`, `anthropic_api_key`, `opencritic_api_key`)
- `real_sources(cfg: Config, hardware: str | None)`; with `None`, `Sources.hardware` is `None` and `enrich` skips checks
- `sync.reset_verdicts(conn, emulators) -> None`
- Routes `GET /settings`, `POST /settings`, `GET /settings/detect`, all declared before `/{list_name}`; `create_app(..., detect=machine.detect)`

- [ ] **Step 1: Failing parser tests**

```python
def test_parse_linux():
    m = parse_linux("model name\t: Intel(R) Core(TM) i5-9400F CPU @ 2.90GHz\n", "MemTotal:       16300000 kB\n",
                    "NVIDIA GeForce RTX 2060, 6144", "Linux")
    assert m == Machine("Intel(R) Core(TM) i5-9400F CPU @ 2.90GHz", "NVIDIA GeForce RTX 2060 6 GB", 16, "Linux")

def test_parse_windows_prefers_gpu_with_most_memory():
    m = parse_windows({"cpu": "AMD Ryzen 5 5600", "ram": 17095000064, "os": "Microsoft Windows 11 Pro",
                       "gpus": [{"name": "AMD Radeon Graphics", "vram": 536870912}, {"name": "RTX 3060", "vram": 12884901888}]})
    assert m == Machine("AMD Ryzen 5 5600", "RTX 3060 12 GB", 16, "Microsoft Windows 11 Pro")
```

- [ ] **Step 2:** Run, see FAIL, implement. RAM is rounded up to an even number of GB. `detect()` on Windows runs `powershell -NoProfile -Command` and parses JSON: `Win32_Processor.Name`, `Win32_ComputerSystem.TotalPhysicalMemory`, `Win32_OperatingSystem.Caption`, and GPUs from registry `HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0*` (`DriverDesc`, `HardwareInformation.qwMemorySize`), because `Win32_VideoController.AdapterRAM` caps at 4 GB. Linux GPU: `nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits`, else the `lspci` VGA line without memory. Any failure → `None`.
- [ ] **Step 3: Failing settings tests**

```python
def test_root_opens_settings_until_configured(...): "/" redirects to /settings; after saving steam_id and machine, to /backlog
def test_empty_key_field_keeps_saved_key(...): save steam_api_key="k", post again with "", stored value is still "k"
def test_keys_never_rendered(...): saved "secret-key" is absent from GET /settings
def test_detect_fills_form_without_saving(...): detect stub's CPU in response; settings key "machine" is unset
def test_changed_machine_resets_verdicts(...): hw_verdict and emu:Switch cleared, hw_override kept, sync started
def test_same_machine_keeps_verdicts(...): hw_verdict kept
```

Existing `test_root_redirects_to_backlog` now sets Steam ID and machine first.

- [ ] **Step 4:** Run, see FAIL, implement. Saving rebuilds `Sources` for the next call (but not injected stubs). Reuse the `/sync` start code for the recheck. If a Sync is running, do not save; show `Дождись конца синхронизации`. The page says rechecking can take about 20 minutes, links to https://steamcommunity.com/dev/apikey and https://aistudio.google.com/apikey, and shows "задан" for stored keys. Add a "Настройки" link to the main page. Remove `hardware` from `config.toml`.
- [ ] **Step 5:** Full check passes. Commit `feat: settings page with hardware detection`.

### Task 7: Docs and real check

**Files:** Modify `README.md`, `CLAUDE.md`.

- [ ] **Step 1:** README for friends, Windows first: install uv, download the repo, `uv run backlog`, open http://127.0.0.1:8000, fill settings, Sync. `.env` is described as optional.
- [ ] **Step 2:** CLAUDE.md: new columns, `covers/`, links, `machine.py`, settings in DB, CDN Tailwind.
- [ ] **Step 3:** Run the app on a copy of `backlog.db` in a temporary folder, with real network. Sync, then check in headless Chrome at 1440 px: games with a hashed cover path show covers in table and panel; a second page load makes no Steam image requests; linking works; "Определить" finds the CPU, GPU with memory and RAM.
- [ ] **Step 4:** Full check passes. Commit `docs: setup for friends`.

Windows detection can only be tested with sample data here; a friend's first run is the real check.
