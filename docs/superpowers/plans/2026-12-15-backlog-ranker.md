# Backlog Ranker Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Local web app that imports a Steam library + wishlist (plus manual entries), enriches games with length/score/availability, and ranks them by a normalized weighted score.

**Architecture:** Pure core (`models`, `scoring`) holds all decision logic. Source modules each expose a pure `parse_*` function (tested on saved fixtures) plus a thin async fetch. `sync` is the imperative shell that merges sources into SQLite; `web` is a thin FastAPI+HTMX layer over `db` + `scoring`.

**Tech Stack:** Python 3.13, uv, FastAPI, Jinja2, HTMX (CDN), uvicorn, sqlite3, wreq, anthropic, tomllib, pytest + pytest-asyncio.

**Spec:** `docs/superpowers/specs/2026-12-15-backlog-ranker-design.md`

## Global Constraints

- Python ≥3.13, deps via `uv add`; no ORM, no JS build step, HTMX from CDN.
- Query Context7 before using FastAPI, HTMX, anthropic SDK, wreq (user rule). For the anthropic SDK also load the `claude-api` skill.
- Claude model id: `claude-haiku-5-5`.
- Secrets only from `.env`: `STEAM_API_KEY`, `STEAM_ID`, `ANTHROPIC_API_KEY`, optional `OPENCRITIC_API_KEY`. `.env` and `backlog.db` in `.gitignore`.
- Strip `™ ® ©` from titles before any external search.
- 1.5 s delay between consecutive requests to the same external host.
- Manual override always wins over auto value.
- Sync never deletes games.
- Tests use real SQLite (tmp file), saved HTTP fixtures, stub sources — no mocking libraries.
- Bare implementation for the basic case first (user rule); no speculative edge handling beyond the Review Focus list.

## Review Focus

1. Game with no HLTB hours / no score / no hype → must still rank (features 0.5), not crash or drop out. → Task 1 test.
2. Availability not yet checked (`hw_verdict` None, GFN unknown) → `unknown`, ranked, NOT put in Impossible. → Task 1 test.
3. Re-sync after user edits → hype/status/overrides untouched; games removed from Steam still present. → Task 6 test.
4. Wishlist game bought → moves to backlog, keeps hype, no duplicate row. → Task 6 test.
5. Title with `™`/`:` from CSV import matches the Steam game (`NieR:Automata™` → appid entry). → Task 2 test.

---

### Task 0: Repo baseline

**Files:** Modify `.gitignore`

- [ ] **Step 1:** Add `node_modules/`, `.venv/`, `.env`, `backlog.db`, `__pycache__/` to `.gitignore`.
- [ ] **Step 2:** Initial commit of current files on `main` (`git add -A && git commit -m "chore: baseline scripts and backlog csv"`), then create branch `feat/backlog-ranker` (worktree per `superpowers:using-git-worktrees`).

---

### Task 1: Models + scoring core

**Files:**
- Create: `backlog/__init__.py`, `backlog/models.py`, `backlog/scoring.py`
- Test: `tests/test_scoring.py`
- Modify: `pyproject.toml` (add pytest, pytest-asyncio as dev deps; package `backlog`)

**Interfaces — Produces:**
```python
# models.py
ListName = Literal["backlog", "wishlist"]
@dataclass
class Game:
    title: str
    list: ListName = "backlog"
    id: int | None = None
    steam_appid: int | None = None
    platform: str = "PC"
    status: str = "backlog"            # backlog|done|dropped|ignored
    hype: str | None = None            # Low|Medium|High
    playtime_min: int | None = None
    hours_auto: float | None = None;  hours_override: float | None = None; hltb_name: str | None = None
    score_auto: int | None = None;    score_override: int | None = None
    score_source: str | None = None;  score_name: str | None = None
    started_override: bool | None = None
    released: bool = True
    price: str | None = None;         discount_pct: int | None = None
    gfn: bool | None = None
    hw_verdict: str | None = None;    hw_reason: str | None = None; hw_override: str | None = None  # runs|no
    @property hours -> float | None   # override or auto
    @property score -> int | None
    @property started -> bool         # override, else playtime_min >= 30

def clean_title(t: str) -> str        # strip ™®©, trim

# scoring.py
Weights = dict[str, float]            # keys: length, score, started, hype
DEFAULT_WEIGHTS: Weights              # all 1.0
def features(g: Game) -> dict[str, float | None]   # 'started' only when g.list == "backlog"
def availability(g: Game, emu: dict[str, str]) -> str  # native|gfn|emulation|impossible|unknown
@dataclass
class Ranked: game: Game; total: float | None; group: str; availability: str  # group: ranked|impossible|unreleased
def rank(games: list[Game], weights: Weights, emu: dict[str, str]) -> list[Ranked]
```
`emu` maps platform → emulator verdict (`runs`|`no`). Formulas: spec "Scoring" section verbatim. Availability rules: spec "Availability" (verdict = `hw_override or hw_verdict`; `impossible` only when the verdict is `no` AND `gfn is False`; any other combination involving a None → `unknown`). `rank` returns ranked group sorted by total desc, then unreleased, then impossible.

- [ ] **Step 1: Write failing tests**
```python
def test_length_log_scale():
    assert features(Game("a", hours_auto=1))["length"] == 1
    assert features(Game("a", hours_auto=100))["length"] == 0
    assert features(Game("a", hours_auto=10))["length"] == pytest.approx(0.5)
def test_score_scale():
    assert features(Game("a", score_auto=75))["score"] == 0.5
    assert features(Game("a", score_auto=40))["score"] == 0
def test_override_wins():
    assert Game("a", hours_auto=10, hours_override=2).hours == 2
def test_started_progress():
    g = Game("a", playtime_min=600, hours_auto=20)
    assert features(g)["started"] == pytest.approx(0.75)
    assert features(Game("a", playtime_min=20))["started"] == 0
def test_wishlist_has_no_started():
    assert "started" not in features(Game("a", list="wishlist"))
def test_missing_data_ranks_neutral():          # Review Focus 1
    r = rank([Game("a")], DEFAULT_WEIGHTS, {})
    assert r[0].group == "ranked" and r[0].total == pytest.approx(0.5 + 0.5 + 0 + 0.5)
def test_availability_rules():
    assert availability(Game("a", hw_verdict="runs"), {}) == "native"
    assert availability(Game("a", hw_verdict="no", gfn=True), {}) == "gfn"
    assert availability(Game("a", hw_verdict="no", gfn=False), {}) == "impossible"
    assert availability(Game("a", platform="Switch"), {"Switch": "runs"}) == "emulation"
    assert availability(Game("a", hw_verdict="runs", hw_override="no", gfn=False), {}) == "impossible"
def test_unchecked_is_unknown_and_ranked():     # Review Focus 2
    r = rank([Game("a"), Game("b", hw_verdict="no")], DEFAULT_WEIGHTS, {})
    assert all(x.availability == "unknown" and x.group == "ranked" for x in r)
def test_groups_order():
    games = [Game("imp", hw_verdict="no", gfn=False), Game("soon", list="wishlist", released=False), Game("ok")]
    assert [r.game.title for r in rank(games, DEFAULT_WEIGHTS, {})] == ["ok", "soon", "imp"]
def test_clean_title():
    assert clean_title("NieR:Automata™") == "NieR:Automata"
```
- [ ] **Step 2:** `uv run pytest tests/test_scoring.py -v` → FAIL (ImportError).
- [ ] **Step 3:** Implement `models.py` and `scoring.py` per Interfaces.
- [ ] **Step 4:** `uv run pytest tests/test_scoring.py -v` → PASS.
- [ ] **Step 5:** Commit `feat: scoring core`.

---

### Task 2: SQLite store + CSV import

**Files:**
- Create: `backlog/db.py`, `backlog/import_csv.py`
- Test: `tests/test_db.py`, `tests/test_import_csv.py`

**Interfaces — Consumes:** `Game`, `clean_title`. **Produces:**
```python
def connect(path: str | Path) -> sqlite3.Connection         # creates tables `games` (one column per Game field, steam_appid UNIQUE) and `settings(key TEXT PK, value TEXT json)`
def save(conn, g: Game) -> Game                               # insert or update by id; returns with id
def get(conn, game_id: int) -> Game | None
def by_appid(conn, appid: int) -> Game | None
def all_games(conn, list_name: ListName | None = None) -> list[Game]
def delete(conn, game_id: int) -> None
def get_setting(conn, key: str, default: Any) -> Any
def set_setting(conn, key: str, value: Any) -> None
def import_csv(conn, csv_path: Path) -> int                   # returns rows imported
```
Import mapping: `Time to complete`→`hours_override`, `Metascore`→`score_override`, `Already started?`=="Yes"→`started_override=True`, `Hype` as-is (empty→None), list=backlog. If a backlog game with the same `clean_title(...).casefold()` exists (from Steam), update it instead of inserting.

- [ ] **Step 1: Failing tests:** `test_save_roundtrip` (save → get equal, id set); `test_settings_roundtrip` (`set_setting(c,"w",{"a":1})` → `get_setting` returns dict); `test_import_csv_counts` (real `games backlog.csv` → 46 games, overrides and empty hype are read); `test_import_matches_steam_title` (pre-save `Game("NieR:Automata", steam_appid=524220)`, import CSV row `NieR:Automata™` → still one row with that appid, `hype == "High"`) — Review Focus 5.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement. Schema generated from `dataclasses.fields(Game)` is fine; bools stored as INTEGER.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: sqlite store and csv import`.

---

### Task 3: Steam source

**Files:**
- Create: `backlog/sources/__init__.py`, `backlog/sources/steam.py`, `backlog/config.py`
- Test: `tests/test_steam.py`, fixtures `tests/fixtures/steam_owned.json`, `steam_wishlist.json`, `steam_appdetails_1145360.json`, `steam_appdetails_coming_soon.json`, `steam_reviews.json`

Capture fixtures once with real requests (owned games: trim to 3 entries; never commit keys).

**Interfaces — Produces:**
```python
# config.py
@dataclass
class Config: steam_api_key: str | None; steam_id: str | None; anthropic_api_key: str | None; opencritic_api_key: str | None; hardware: str; emulators: dict[str, dict]  # platform -> {"name","requirements"}
def load_config(root: Path = Path(".")) -> Config   # reads .env (KEY=VALUE lines) + config.toml (tomllib)
# config.toml shipped with: hardware = "Intel Core i5-9400F, 16 GB RAM, NVIDIA RTX 2060 6GB, Windows 11", and [emulators] entries for Switch, PS3, PS2, PSP, 3DS (emulator name + minimum requirements text from emulator docs)

# steam.py
@dataclass
class OwnedGame: appid: int; name: str; playtime_min: int
@dataclass
class StoreInfo: name: str; metacritic: int | None; price: str | None; discount_pct: int | None; released: bool; requirements_min: str | None  # HTML stripped to text
def parse_owned(data: dict) -> list[OwnedGame]
def parse_wishlist(data: dict) -> list[int]
def parse_appdetails(data: dict, appid: int) -> StoreInfo | None
def parse_reviews(data: dict) -> int | None                  # % positive, None if 0 reviews
async def fetch_owned(key: str, steam_id: str) -> list[OwnedGame]   # GetOwnedGames include_appinfo=1
async def fetch_wishlist(steam_id: str) -> list[int]
async def fetch_appdetails(appid: int) -> StoreInfo | None   # cc=us
async def fetch_review_pct(appid: int) -> int | None          # store.steampowered.com/appreviews/<id>?json=1&language=all&num_per_page=0&purchase_type=all
```
- [ ] **Step 1: Failing tests:** each `parse_*` against its fixture; Hades (1145360) → `metacritic == 93`, `released is True`, `"4 GB RAM" in requirements_min`, no `<` in it; coming-soon fixture → `released is False`; `load_config(tmp)` reads a temp `.env` + `config.toml`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: steam source`.

---

### Task 4: Length and score sources

**Files:**
- Create: `backlog/sources/hltb.py` (move client from `update-times.py`), `backlog/sources/metacritic.py` (from `update-metascore.py`), `backlog/sources/opencritic.py`
- Test: `tests/test_score_sources.py`, fixtures `hltb_search.json`, `metacritic_search.html`

**Interfaces — Produces:**
```python
@dataclass
class Match: name: str | None; value: float      # hours or score
# hltb.py
def parse_search(data: dict) -> Match | None      # first hit, comp_main seconds -> hours rounded to 0.5; None if 0
class HltbClient:
    async def search(self, title: str) -> Match | None   # owns bootstrap/token refresh from update-times.py
# metacritic.py
def parse_search(html: str) -> Match | None       # /Metascore (\d+) out/, 0 -> None; name if extractable else None
async def search(title: str) -> Match | None
# opencritic.py
async def search(title: str, api_key: str) -> Match | None   # RapidAPI opencritic-api; check current endpoint via docs
```
- [ ] **Step 1: Failing tests:** `hltb.parse_search(fixture)` → expected name + hours; `comp_main: 0` → None; `metacritic.parse_search(fixture)` → expected score; HTML without match → None.
- [ ] **Step 2:** FAIL. **Step 3:** Implement (port, don't rewrite, the HLTB bootstrap logic). **Step 4:** PASS.
- [ ] **Step 5:** Delete `update-times.py`, `update-metascore.py`, `main.py`. Commit `feat: hltb, metacritic, opencritic sources`.

---

### Task 5: Availability sources (GFN + hardware check)

**Files:**
- Create: `backlog/sources/gfn.py`, `backlog/sources/hardware.py`
- Test: `tests/test_availability_sources.py`, fixture `gfn_sample.json` (5 entries from the real list, incl. one non-Steam store and one non-AVAILABLE)

**Interfaces — Produces:**
```python
# gfn.py
@dataclass
class GfnIndex: appids: set[int]; titles: set[str]   # titles casefolded clean_title, for non-Steam entries
    def has(self, g: Game) -> bool
def parse_gfn(data: list[dict]) -> GfnIndex           # only status == "AVAILABLE"; appid from steamUrl /app/<id>
async def fetch_gfn() -> GfnIndex
# hardware.py
@dataclass
class Verdict: verdict: str; reason: str             # runs|no
def build_prompt(requirements: str, hardware: str) -> str
async def check(requirements: str, hardware: str, client: anthropic.AsyncAnthropic) -> Verdict
```
`check` uses structured output (JSON schema `{verdict: enum[runs,no], reason: string}`), model `claude-haiku-5-5`, threshold = minimum requirements (say so in prompt).

- [ ] **Step 1: Failing tests:** `parse_gfn` → expected appid set, unavailable excluded; `GfnIndex.has(Game("x", steam_appid=…))` True; `build_prompt` contains both inputs and the word "minimum".
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS.
- [ ] **Step 5:** Manual smoke: `uv run python -c` calling `check` on Hades requirements → `runs`. Commit `feat: gfn and hardware check`.

---

### Task 6: Sync orchestration

**Files:**
- Create: `backlog/sync.py`
- Test: `tests/test_sync.py`

**Interfaces — Consumes:** Tasks 2–5. **Produces:**
```python
@dataclass
class Sources:                                   # injectable; tests pass stubs
    owned: Callable[[], Awaitable[list[OwnedGame]]]
    wishlist: Callable[[], Awaitable[list[int]]]
    appdetails: Callable[[int], Awaitable[StoreInfo | None]]
    review_pct: Callable[[int], Awaitable[int | None]]
    hltb: Callable[[str], Awaitable[Match | None]]
    metacritic: Callable[[str], Awaitable[Match | None]]
    opencritic: Callable[[str], Awaitable[Match | None]] | None
    gfn: Callable[[], Awaitable[GfnIndex]]
    hardware: Callable[[str], Awaitable[Verdict]]    # requirements -> verdict (hardware string bound in)
def real_sources(cfg: Config) -> Sources          # wires fetchers, adds 1.5 s per-host delay
@dataclass
class Progress: done: int = 0; total: int = 0; current: str = ""; running: bool = False
async def sync_library(conn, src: Sources) -> None            # owned -> backlog (update playtime/title; wishlist row with same appid -> list=backlog), wishlist appids -> new wishlist rows; never delete
async def enrich(conn, g: Game, src: Sources, gfn: GfnIndex, cfg: Config) -> Game  # fill only None auto fields; score chain per spec; hardware only for PC games with requirements; emulator verdict per platform cached in settings key f"emu:{platform}"
async def sync_all(conn, src: Sources, cfg: Config, progress: Progress) -> None    # sync_library, fetch gfn once, enrich every game with status backlog
async def refresh(conn, game_id: int, src: Sources, cfg: Config) -> Game            # clear auto fields of one game, enrich
```
- [ ] **Step 1: Failing tests (stub Sources, real tmp DB):**
  - `test_sync_preserves_user_edits` — Review Focus 3: save game appid 1 with `hype="High"`, `status="done"`, `hours_override=3`; stub owned returns `[]` → game still exists, fields unchanged; owned returns appid 1 with playtime 90 → playtime updated, hype/status/override unchanged.
  - `test_bought_wishlist_moves` — Review Focus 4: wishlist row appid 2 hype Low; owned now has appid 2 → one row, `list=="backlog"`, hype Low.
  - `test_enrich_fills_only_missing` — game with `hours_auto=5` → stub hltb not called (counter), score filled from appdetails metacritic, `score_source=="steam"`.
  - `test_score_fallback_chain` — appdetails metacritic None, metacritic stub None, opencritic None, reviews 82 → `score_auto==82`, `score_source=="steam_reviews"`.
  - `test_emulator_verdict_cached` — two Switch games → hardware stub called once.
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS.
- [ ] **Step 5:** Commit `feat: sync orchestration`.

---

### Task 7: Web UI — lists, editing, weights

**Files:**
- Create: `backlog/web/app.py`, `backlog/web/templates/page.html`, `backlog/web/templates/_table.html`
- Test: `tests/test_web.py`
- Modify: `pyproject.toml` — script `backlog = "backlog.web.app:run"` (uvicorn on 127.0.0.1:8000, DB `backlog.db`)

**Interfaces — Consumes:** `db.*`, `scoring.rank`, `DEFAULT_WEIGHTS`. **Produces:** `create_app(db_path: Path, cfg: Config, sources: Sources | None = None) -> FastAPI`.

Routes:
| Method | Path | Does |
|---|---|---|
| GET | `/` | redirect `/backlog` |
| GET | `/{list}` `?status=backlog&nohype=0` | full page: tabs Backlog/Wishlist, status tabs (backlog only), weight sliders, table |
| PATCH | `/games/{id}` form fields: hype, status, hours_override, score_override, started_override, hw_override, platform | save, return `_table.html` |
| DELETE | `/games/{id}` | delete, return `_table.html` |
| POST | `/weights/{list}` form length/score/started/hype | `set_setting(f"weights:{list}")`, return `_table.html` |

Table columns: #, title (+ HLTB/score matched names in small text when they differ), hours, score + source, progress (backlog), hype select, availability icon (🖥 native, ☁ gfn, 🎮 emulation, ? unknown), price + discount (wishlist), total, status select. Groups "Not released" / "Impossible" rendered as separate sections below. Sliders `hx-post` on `change` with `hx-target="#table"`.

- [ ] **Step 1: Failing tests (TestClient, tmp DB):** GET `/backlog` lists seeded games in score order; PATCH hype → response table reflects new order; POST weights then GET → slider values persisted; impossible game appears under "Impossible" heading; `nohype=1` filters.
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS.
- [ ] **Step 5:** Commit `feat: web ui lists and editing`.

---

### Task 8: Web UI — manual add, sync, refresh, CSV import

**Files:** Modify `backlog/web/app.py`, templates; Test `tests/test_web.py`

| Method | Path | Does |
|---|---|---|
| POST | `/games` form title, list, platform | save manual Game, return `_table.html` |
| POST | `/games/{id}/to-backlog` | list=backlog |
| POST | `/games/{id}/refresh` | `sync.refresh`, return `_table.html` |
| POST | `/sync` | start `sync_all` as `asyncio` background task if not running; return progress fragment |
| GET | `/sync/status` | progress fragment; polls itself (`hx-trigger="every 1s"`) while running, triggers table reload when done |
| POST | `/import-csv` | `import_csv(conn, Path("games backlog.csv"))` |

Platform select options: `PC` + `cfg.emulators` keys.

- [ ] **Step 1: Failing tests:** add manual wishlist game → appears in `/wishlist`; to-backlog moves it; POST `/sync` with stub Sources then poll `/sync/status` until not running → stub owned games present in `/backlog`.
- [ ] **Step 2:** FAIL. **Step 3:** Implement. **Step 4:** PASS.
- [ ] **Step 5:** Commit `feat: manual add, sync, refresh, import`.

---

### Task 9: Cleanup and docs

**Files:** Delete `update-times.js`, `update-metascore.js`, `package.json`, `package-lock.json`, `node_modules/`, `PROTOTYPE-scoring.html` (after archiving it on branch `prototype/scoring`); Modify `CLAUDE.md`, `README.md`; Create `.env.example`.

- [ ] **Step 1:** Archive prototype: `git switch -c prototype/scoring main`, commit `PROTOTYPE-scoring.html` with message "prototype: rank-sum vs normalized — verdict: normalized", switch back.
- [ ] **Step 2:** Delete Node files and prototype from feature branch; `.env.example` with the four keys empty.
- [ ] **Step 3:** Rewrite `CLAUDE.md` (run: `uv run backlog`; tests: `uv run pytest`; architecture = this plan's Architecture paragraph; key constraints: HLTB/Metacritic scraping fragile, manual overrides win, sync never deletes). README: setup in 4 lines.
- [ ] **Step 4:** `uv run pytest` → all PASS; `uv run backlog` starts, `/backlog` renders after `/import-csv`.
- [ ] **Step 5:** Commit `chore: remove node scripts, update docs`.
