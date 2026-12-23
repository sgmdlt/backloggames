# Add-Game Dialog with IGDB Matches Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** «+ Добавить игру» opens a modal that searches IGDB, lists one row per game × platform, saves the chosen row (or the typed title “как есть”) and immediately refreshes the new game.

**Architecture:** Pure `igdb.parse_search` turns an IGDB `/v4/games` response into `Candidate`s; `Client.search` is exposed through the `Sources` seam as `igdb_search`. `GET /games/search` renders the candidate rows; `POST /games` validates hidden fields, refuses duplicates and returns the game panel that triggers the existing refresh on load (its `recalc` header reloads the table).

**Tech Stack:** Python 3.13, FastAPI + Jinja + HTMX, `wreq`, SQLite, pytest, Playwright, precompiled Tailwind (`sh scripts/build-assets.sh`).

**Spec:** `docs/superpowers/specs/2026-12-23-add-game-dialog-design.md`. Approved prototype: `.scratch/add-game-prototype/index.html` (copy and behaviour of the dialog come from it).

## Global Constraints

- Without IGDB keys (`cfg.twitch_client_id`/`twitch_client_secret` empty) adding must work exactly as today, through «добавить как есть».
- One row per (game, platform); platform = `platforms.abbreviation`, else `platforms.name`; `Mac` and `Linux` become `PC`; duplicates per game collapse.
- Steam AppID only on the `PC` row, from `external_games` whose `external_game_source` equals `Client.check()`.
- Cover URL: `https://images.igdb.com/igdb/image/upload/t_cover_big/<image_id>.jpg`; thumbnail in the dialog: `t_thumb`.
- `POST /games` accepts `steam_appid` only as int > 0 and `cover_url` only with prefix `https://images.igdb.com/`; anything else is dropped silently.
- A game already in the profile's library (either list) is never added twice.
- IGDB query: `search "<clean_title(q)>"; fields name,first_release_date,cover.image_id,platforms.abbreviation,platforms.name,external_games.uid,external_games.external_game_source; limit 10;` — no `version_parent` filter.
- Copy (Russian) exactly as in the prototype: «Добавить игру», «Название игры», «Начните вводить название», «В IGDB ничего не нашлось по «…»», «Поиск недоступен: ключи IGDB не заданы в настройках.», «Поиск IGDB не ответил», «уже в библиотеке», «Нет моей игры — добавить как есть», «Выберите строку», «Это моя игра», tooltip «Доступность не оценить: нет эмулятора в config.toml».
- After any template class change run `sh scripts/build-assets.sh`.

## Review Focus

1. A query that is only `™`/punctuation or one letter must not call IGDB (shows «Начните вводить название») — test in Task 3.
2. IGDB raising (timeout/429) must render «Поиск IGDB не ответил» with the “как есть” block open, never a 500 — test in Task 3.
3. A game in IGDB with no platforms or no release date must still produce a row (platform `""` is skipped, year blank) — test in Task 1.
4. Posting a Steam AppID already in the wishlist from the backlog tab must open that game's panel, not move it or create a row — test in Task 2.
5. Panel save of a game on an unknown platform (`X360`) must keep `X360` — test in Task 2.

---

### Task 1: IGDB title search

**Files:**
- Modify: `backlog/sources/igdb.py`
- Modify: `backlog/sync.py` (`Sources`, `real_sources`)
- Create: `tests/fixtures/igdb_search.json` (hand-written, shape per IGDB docs: list of games with nested `cover`, `platforms`, `external_games`; include Batman: Arkham City with PC/Mac/PS3/X360 and Steam uid `"57400"`, the GOTY edition with Steam uid `"200260"`, and one game with no `platforms` and no `first_release_date`)
- Test: `tests/test_igdb.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class Candidate: title: str; year: int | None; platform: str; steam_appid: int | None; cover_url: str | None; thumb_url: str | None`
  - `def parse_search(rows: list[dict], steam_source: int) -> list[Candidate]` — order: IGDB order of games, then platform order within a game.
  - `async def Client.search(self, title: str) -> list[Candidate]` — uses `_query("games", …)`, `check()`, the same lock/retry as `lookup`.
  - `Sources.igdb_search: Callable[[str], Awaitable[list[Candidate]]] | None = None`, set in `real_sources` from the same `igdb.Client` instance as `igdb` when keys exist.

- [ ] **Step 1: Write the failing tests**

```python
def test_parse_search_one_row_per_platform():
    rows = json.loads((FX / "igdb_search.json").read_text())
    c = igdb.parse_search(rows, steam_source=1)
    city = [x for x in c if x.title == "Batman: Arkham City"]
    assert [x.platform for x in city] == ["PC", "PS3", "X360"]          # Mac folded into PC
    assert city[0].steam_appid == 57400 and city[1].steam_appid is None
    assert city[0].year == 2011
    assert city[0].cover_url == "https://images.igdb.com/igdb/image/upload/t_cover_big/co1abc.jpg"
    assert city[0].thumb_url == "https://images.igdb.com/igdb/image/upload/t_thumb/co1abc.jpg"
    goty = next(x for x in c if x.title.endswith("Game of the Year Edition") and x.platform == "PC")
    assert goty.steam_appid == 200260

def test_parse_search_tolerates_missing_fields():
    c = igdb.parse_search([{"id": 5, "name": "Bare"}], steam_source=1)
    assert c == []                                                     # no platform -> no row
    c = igdb.parse_search([{"id": 5, "name": "Bare", "platforms": [{"name": "Arcade"}]}], steam_source=1)
    assert c == [igdb.Candidate("Bare", None, "Arcade", None, None, None)]
```

- [ ] **Step 2: Run** `uv run pytest tests/test_igdb.py -q` — Expected: FAIL (`parse_search` missing).
- [ ] **Step 3: Implement `Candidate`, `parse_search`, `Client.search`** in `backlog/sources/igdb.py`; add `igdb_search` to `Sources` and `real_sources` (build one `igdb.Client` and pass both `.lookup` and `.search`).
- [ ] **Step 4: Run** `uv run pytest -q` and `uvx pyright --pythonpath .venv/bin/python backlog` — Expected: all pass, 0 errors.
- [ ] **Step 5: Commit** `git add backlog/sources/igdb.py backlog/sync.py tests/test_igdb.py tests/fixtures/igdb_search.json && git commit -m "Search IGDB games by title"`

### Task 2: `POST /games` saves a chosen match and opens its panel

**Files:**
- Modify: `backlog/web/app.py` (`add_game`, `panel`)
- Modify: `backlog/web/templates/_panel.html` (refresh button, platform select)
- Modify: `backlog/web/templates/page.html` (existing dropdown form: `hx-target="#panel"`, keep `hx-include="#filters"`)
- Test: `tests/test_web.py`

**Interfaces:**
- Consumes: nothing from Task 1.
- Produces:
  - `POST /games` form: `title` (required), `f_list` (required), `platform="PC"`, `steam_appid=""`, `cover_url=""`. Response: `_panel.html` of the new game with header `HX-Trigger: recalc` and `autorefresh=True`; if a duplicate exists, the existing game's panel without autorefresh.
  - `def find_in_library(games: list[Game], title: str, platform: str, steam_appid: int | None) -> Game | None` in `backlog/web/app.py` module scope (pure): match by `steam_appid` when given, else `clean_title(title).casefold()` + same platform among games without AppID. Task 3 reuses it.
  - `panel(..., autorefresh: bool = False)`; in `_panel.html` the «Обновить данные» button gets `hx-trigger="click, load"` when `autorefresh`.
  - Panel platform select options: `["PC", *cfg.emulators]` plus `g.platform` if missing, `g.platform` selected.

- [ ] **Step 1: Write the failing tests**

```python
def test_add_chosen_match_saves_ids_and_opens_refreshing_panel(setup):
    client, conn = setup
    r = client.post("/games", data={"title": "Batman: Arkham City - Game of the Year Edition", "f_list": "backlog",
                                    "platform": "PC", "steam_appid": "200260",
                                    "cover_url": "https://images.igdb.com/igdb/image/upload/t_cover_big/x.jpg"},
                    headers={"X-Profile": "me"})
    g = db.by_appid(conn, 200260)
    assert g and g.platform == "PC" and g.cover_url.endswith("/x.jpg")
    assert r.headers["HX-Trigger"] == "recalc"
    assert f'hx-post="/games/{g.id}/refresh"' in r.text and 'hx-trigger="click, load"' in r.text

def test_add_drops_untrusted_hidden_fields(setup):
    client, conn = setup
    client.post("/games", data={"title": "X", "f_list": "backlog", "steam_appid": "-3",
                                "cover_url": "http://169.254.169.254/"}, headers={"X-Profile": "me"})
    g = next(g for g in db.all_games(conn) if g.title == "X")
    assert g.steam_appid is None and g.cover_url is None

def test_add_existing_appid_from_other_list_opens_existing(setup):
    client, conn = setup
    old = db.save(conn, Game("Wish", list="wishlist", steam_appid=200260))
    r = client.post("/games", data={"title": "Other", "f_list": "backlog", "steam_appid": "200260"},
                    headers={"X-Profile": "me"})
    assert r.status_code == 200 and f'data-game="{old.id}"' in r.text and "load" not in r.text
    assert [g.list for g in db.all_games(conn) if g.steam_appid == 200260] == ["wishlist"]

def test_panel_keeps_unknown_platform(setup):
    client, conn = setup
    g = db.save(conn, Game("Old", platform="X360"))
    html = client.get(f"/games/{g.id}/panel", headers={"X-Profile": "me"}).text
    assert re.search(r"<option[^>]*selected[^>]*>X360</option>", html)
```

(Adjust the `data-game` assertion to whatever attribute `_panel.html` already uses for the game id — `markCurrent()` reads `[data-game]`.)

- [ ] **Step 2: Run** `uv run pytest tests/test_web.py -q -k "add_ or unknown_platform"` — Expected: 4 FAIL.
- [ ] **Step 3: Implement** `find_in_library`, the new `add_game` (validate → duplicate check over `db.all_games(conn)` → `db.save` → `panel(..., recalc=True, autorefresh=True)`), `autorefresh` in `panel`/`_panel.html`, the platform option, and the old dropdown's `hx-target="#panel"`.
- [ ] **Step 4: Run** `uv run pytest -q` — Expected: all pass (fix any existing test that asserted the old table response of `POST /games`).
- [ ] **Step 5: Commit** `git commit -am "Open a refreshing panel after adding a game, keep rare platforms"`

### Task 3: `GET /games/search` renders candidate rows

**Files:**
- Modify: `backlog/web/app.py`
- Create: `backlog/web/templates/_add_results.html`
- Test: `tests/test_web.py`

**Interfaces:**
- Consumes: `Candidate`, `Sources.igdb_search` (Task 1); `find_in_library` (Task 2).
- Produces: `GET /games/search?q=` → `_add_results.html`. Context: `state` ∈ `"short" | "nokeys" | "error" | "empty" | "hits"`, `q`, `rows: list[tuple[Candidate, bool]]` (bool = already in library), `known = ["PC", *cfg.emulators]`. Each hit row is a `<button type="button" class="add-row" data-title data-platform data-appid data-cover data-year …>`; owned rows have `disabled` and «уже в библиотеке». The fragment root carries `data-state="{{ state }}"` so the dialog opens the “как есть” block for `nokeys|error|empty`.

- [ ] **Step 1: Write the failing tests** (use `dataclasses.replace(stub.sources(), igdb_search=fake)` in a local fixture modelled on `setup`)

```python
def test_search_lists_rows_and_marks_owned(search_client):
    client, conn = search_client          # fake returns PC(57400) and PS3 rows of Arkham City
    db.save(conn, Game("Batman: Arkham City", steam_appid=57400))
    html = client.get("/games/search", params={"q": "batman"}, headers={"X-Profile": "me"}).text
    assert 'data-state="hits"' in html and html.count('class="add-row') == 2
    assert html.count("уже в библиотеке") == 1

def test_search_short_query_does_not_call_igdb(search_client):
    client, _ = search_client
    html = client.get("/games/search", params={"q": " ™ "}, headers={"X-Profile": "me"}).text
    assert 'data-state="short"' in html and search_client.calls == 0

def test_search_without_keys_and_on_error(setup, failing_search_client):
    client, _ = setup                      # default Stub: igdb_search is None
    assert 'data-state="nokeys"' in client.get("/games/search", params={"q": "batman"}, headers={"X-Profile": "me"}).text
    client, _ = failing_search_client      # fake raises RuntimeError
    html = client.get("/games/search", params={"q": "batman"}, headers={"X-Profile": "me"}).text
    assert 'data-state="error"' in html and "Поиск IGDB не ответил" in html
```

(Expose the fake's call count however is simplest, e.g. a list the fixture yields alongside the client.)

- [ ] **Step 2: Run** `uv run pytest tests/test_web.py -q -k search_` — Expected: FAIL (404).
- [ ] **Step 3: Implement** the route: `clean_title(q).strip()` shorter than 2 → `short`; `src().igdb_search is None` → `nokeys`; exception → `error` (log via existing `error_text`); `[]` → `empty`; else `hits`. Template uses the prototype's row layout, badge colours (PC grey, known emulator purple, other amber + tooltip).
- [ ] **Step 4: Run** `uv run pytest -q` — Expected: all pass.
- [ ] **Step 5: Commit** `git add backlog/web/app.py backlog/web/templates/_add_results.html tests/test_web.py && git commit -m "Search IGDB matches for a new game"`

### Task 4: The dialog

**Files:**
- Create: `backlog/web/templates/_add_game.html` (`<dialog id="add-game" class="marking-dialog …">`)
- Modify: `backlog/web/templates/page.html` (button opens the dialog; the old dropdown form is removed; include `_add_game.html`)
- Modify: `scripts/tailwind.css` only if a needed style is not expressible in utility classes; then `sh scripts/build-assets.sh`
- Test: `tests/test_browser.py`

**Interfaces:**
- Consumes: `GET /games/search` (Task 3), `POST /games` (Task 2).
- Produces: the user-facing flow from the prototype:
  - input `name="q"` with `hx-get="/games/search" hx-trigger="input changed delay:500ms" hx-target="#add-results" hx-sync="this:replace" hx-indicator`;
  - a hidden `<form hx-post="/games" hx-target="#panel" hx-include="#filters">` with `title/platform/steam_appid/cover_url`, filled from the selected row's `data-*`; «Это моя игра» submits it, disabled until a row is selected; double-click and Enter submit too; on `htmx:afterRequest` success the dialog closes;
  - «Нет моей игры — добавить как есть» `<details>` with title (prefilled from `q`) + platform select (`platforms`), posting to the same `/games`; opened automatically when the results root has `data-state` in `nokeys|error|empty`;
  - closes on ×, Esc, backdrop click; opening resets the input and results and focuses the input.

- [ ] **Step 1: Write the failing browser test** (start the app like `test_offline_ui_preserves_view_during_sync`, with `igdb_search` returning Arkham City PC 57400 and PS3)

```python
def test_add_dialog_picks_match_and_refreshes(tmp_path, browser):
    ...
    page.get_by_role("button", name="+ Добавить игру").click()
    page.get_by_placeholder("Название игры").fill("batman")
    page.locator(".add-row", has_text="PS3").click()
    expect(page.get_by_text("Batman: Arkham City · 2011 · PS3")).to_be_visible()
    page.get_by_role("button", name="Это моя игра").click()
    expect(page.locator("#add-game")).not_to_be_visible()
    expect(page.locator("#panel")).to_contain_text("Batman: Arkham City")
    expect(page.locator("#table")).to_contain_text("Batman: Arkham City")
    assert stub.calls.get("hltb", 0) >= 1                     # refresh ran
```

- [ ] **Step 2: Run** `uv run pytest tests/test_browser.py -q -k add_dialog` — Expected: FAIL (no button/dialog).
- [ ] **Step 3: Implement** `_add_game.html`, the page changes and the small script (selection, submit, auto-open of “как есть”, close handlers); run `sh scripts/build-assets.sh`.
- [ ] **Step 4: Run** `uv run pytest -q` and `uvx pyright --pythonpath .venv/bin/python backlog` — Expected: all pass, 0 errors. Then `uv run backlog` and check the flow by hand with real IGDB keys (Batman: Arkham City GOTY → PC row with Steam 200260 → panel fills hours).
- [ ] **Step 5: Commit** `git add backlog/web tests/test_browser.py scripts && git commit -m "Add a game through an IGDB match dialog"`
