# Add-Game Dialog: HLTB Search Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The add-game dialog searches HowLongToBeat (no key needed), keeps IGDB as fallback, and a chosen row saves its exact HLTB page (and Steam AppID for PC).

**Architecture:** Pure `hltb.parse_candidates` turns `/api/search/site` JSON into the existing `igdb.Candidate` (gains `hltb_url`). `Sources` gets `hltb_candidates` and `hltb_steam_appid`; `/games/search` calls HLTB, falls back to `igdb_search` on exception. `POST /games` stores `hltb_url`; covers from HLTB are fetched server-side with Chrome emulation and previews go through `GET /covers/pick`.

**Tech Stack:** Python 3.13, FastAPI + Jinja + HTMX, `wreq` (Chrome emulation), pytest, Playwright.

**Spec:** `docs/superpowers/specs/2026-12-23-add-game-dialog-design.md`, section «Дополнение: поиск через HLTB».

## Global Constraints

- Only hits with `game_type == "game"`; one row per platform of `profile_platform` split by `", "`.
- Platform aliases (HLTB → stored): PlayStation 3→PS3, PlayStation 2→PS2, PlayStation 4→PS4, PlayStation 5→PS5, PlayStation→PS1, Nintendo Switch→Switch, Nintendo 3DS→3DS, Nintendo DS→NDS, Super Nintendo→SNES, Xbox 360→X360, Xbox One→XONE, Mac→PC, Linux→PC; others unchanged; duplicates per game collapse.
- `hltb_url = https://howlongtobeat.com/game/<game_id>`; cover `https://howlongtobeat.com/games/<game_image>`; year `release_world`.
- HLTB search size 10, retried with `base_title` when empty, through the shared HLTB throttle.
- `POST /games`: `hltb_url` accepted only if `hltb.page_url` returns it; `cover_url` prefixes allowed: `https://images.igdb.com/`, `https://howlongtobeat.com/games/`.
- Copy: «Ничего не нашлось по «…»», «Поиск не ответил»; the «ключи не заданы» state is removed.

## Review Focus

1. HLTB raising with IGDB keys present → IGDB rows shown; without keys → «Поиск не ответил» — test in Task 2.
2. Steam AppID lookup failing for a PC row → game still saved without AppID — test in Task 2.
3. A hit with empty `profile_platform` → no rows, no crash — test in Task 1.
4. `/covers/pick` with a foreign URL → 404, nothing fetched — test in Task 2.
5. Same game picked twice (same `hltb_url`, non-PC) → existing panel opens — covered by the existing title+platform duplicate rule; test in Task 2.

---

### Task 1: HLTB candidates source

**Files:**
- Modify: `backlog/sources/igdb.py` (`Candidate.hltb_url: str | None = None`, last field)
- Modify: `backlog/sources/hltb.py`, `backlog/sources/steam.py` (`fetch_cover` uses `emulation=hltb.EMULATION`), `backlog/sync.py` (`Sources`, `real_sources`)
- Create: `tests/fixtures/hltb_candidates.json` (recorded live `/api/search/site` response for «Batman Arkham City», trimmed to the fields used)
- Test: `tests/test_score_sources.py`

**Interfaces:**
- Produces:
  - `def parse_candidates(data: dict) -> list[Candidate]` in `hltb.py`
  - `async def HltbClient.candidates(self, title: str) -> list[Candidate]`
  - `async def fetch_steam_appid(url: str) -> int | None` in `hltb.py` (game page → `parse_steam_appid`)
  - `Sources.hltb_candidates: Callable[[str], Awaitable[list[Candidate]]] | None = None`, `Sources.hltb_steam_appid: Callable[[str], Awaitable[int | None]] | None = None`, both throttled by the HLTB gate in `real_sources`.

- [ ] **Step 1: Failing tests**

```python
def test_hltb_candidates_rows_per_platform_games_only():
    c = hltb.parse_candidates(json.loads((FX / "hltb_candidates.json").read_text()))
    assert all("Revenge" not in x.title and "Catwoman" not in x.title for x in c)       # dlc dropped
    goty = [x for x in c if x.title == "Batman: Arkham City GOTY"]
    assert [x.platform for x in goty] == ["PC", "PS3", "Wii U", "X360"]
    assert goty[0].year == 2012 and goty[0].hltb_url == "https://howlongtobeat.com/game/11963"
    assert goty[0].cover_url == "https://howlongtobeat.com/games/11963_Batman_Arkham_City_GOTY.jpg"
    assert goty[0].steam_appid is None

def test_hltb_candidates_without_platforms():
    assert hltb.parse_candidates({"data": [{"game_id": 1, "game_name": "X", "game_type": "game",
                                            "profile_platform": "", "release_world": 0}]}) == []
```

- [ ] **Step 2: Run** `uv run pytest tests/test_score_sources.py -q` — Expected: 2 FAIL.
- [ ] **Step 3: Implement** the interfaces above; `HltbClient.candidates` reuses `_hits`-style token refresh but with `size: 10` and without `_by_year` dropping; `release_world` 0 → `year=None`.
- [ ] **Step 4: Run** `uv run pytest -q` and pyright — Expected: all pass, 0 errors.
- [ ] **Step 5: Commit** "Search HLTB for add-game candidates"

### Task 2: Dialog uses HLTB, saves the HLTB page

**Files:**
- Modify: `backlog/web/app.py` (`search_games`, `add_game`, new `GET /covers/pick`), `backlog/web/templates/_add_results.html`, `_add_game.html` (hidden `hltb_url`, `data-hltb`), `scripts/build-assets.sh` run if classes change
- Test: `tests/test_web.py`, `tests/test_browser.py` (stub `hltb_candidates` instead of `igdb_search`)

**Interfaces:**
- Consumes: Task 1 interfaces.
- Produces: `GET /games/search` states `short|error|empty|hits` (no `nokeys`); row `data-hltb`; thumbnails `src="/covers/pick?u=<cover_url>"`; `POST /games` field `hltb_url`; `GET /covers/pick?u=` → original image or 404.

- [ ] **Step 1: Failing tests** (in `test_web.py`, `search_app` gains a `hltb_candidates` argument)

```python
def test_search_uses_hltb_and_falls_back_to_igdb(tmp_path):
    async def boom(q): raise RuntimeError("403")
    async def igdb(q): return CITY
    client, _ = search_app(tmp_path, igdb, hltb=boom)
    with client:
        assert client.get("/games/search", params={"q": "batman"}).text.count('class="add-row') == 2
    client, _ = search_app(tmp_path / "b", None, hltb=boom)
    with client:
        assert "Поиск не ответил" in client.get("/games/search", params={"q": "batman"}).text

def test_add_saves_hltb_page_and_pc_steam_appid(tmp_path):   # app with hltb_steam_appid returning 200260
    r = client.post("/games", data={"title": "Batman: Arkham City GOTY", "f_list": "backlog", "platform": "PC",
                                    "hltb_url": "https://howlongtobeat.com/game/11963"})
    g = db.by_appid(conn, 200260)
    assert g.hltb_url == "https://howlongtobeat.com/game/11963"

def test_add_survives_steam_lookup_failure(tmp_path):        # hltb_steam_appid raises
    ... # saved with steam_appid None, hltb_url kept, response 200

def test_add_rejects_foreign_hltb_url(setup):
    ... # hltb_url="https://evil.example/game/1" -> saved hltb_url None

def test_cover_pick_only_known_hosts(setup):
    assert client.get("/covers/pick", params={"u": "http://169.254.169.254/x"}).status_code == 404
```

- [ ] **Step 2: Run** `uv run pytest tests/test_web.py -q -k "hltb or cover_pick or steam_lookup"` — Expected: FAIL.
- [ ] **Step 3: Implement** route fallback order (HLTB → on exception IGDB if set → `error`), `add_game` (validate `hltb_url`, PC row with no AppID → `safe(src().hltb_steam_appid, url)`), `/covers/pick` (prefix check, `covers.get(u, "original", src().cover)`), template copy and hidden field; update existing tests that expected `nokeys`/IGDB copy; switch browser tests to stub `hltb_candidates`.
- [ ] **Step 4: Run** `uv run pytest -q`, pyright, then a live check: `HltbClient().candidates("Batman Arkham City GOTY")` returns the GOTY PC row and `fetch_steam_appid` on 11963 returns 200260.
- [ ] **Step 5: Commit** "Search HLTB in the add-game dialog, IGDB as fallback"
