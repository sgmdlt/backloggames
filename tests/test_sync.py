import asyncio
import sqlite3
from types import SimpleNamespace

import pytest

from backlog import db, sync
from backlog.models import Game
from backlog.sources import Match, SourceHTTPError
from backlog.sources.gfn import GfnIndex
from backlog.sources.hardware import Verdict
from backlog.sources.steam import ASSETS, OwnedGame, PriceInfo, StoreInfo, StoreMeta

EMULATORS = {"Switch": {"name": "Ryujinx", "requirements": "8 GB RAM"}}


class Stub:
    """Configurable fake sources; counts calls per source."""

    def __init__(self, owned=(), wishlist=(), store=None, review=None, hltb=None, meta=None,
                 meta_items=None, cover=None, fallback="",
                 hltb_page=None, mc_page=None):
        self.calls: dict[str, int] = {}
        self._owned, self._wishlist = list(owned), list(wishlist)
        self._store, self._review, self._hltb, self._meta = store, review, hltb, meta
        self._meta_items, self._cover, self._fallback = meta_items or {}, cover, fallback
        self._hltb_page, self._mc_page = hltb_page, mc_page

    def _hit(self, name, value):
        self.calls[name] = self.calls.get(name, 0) + 1
        return value

    def sources(self) -> sync.Sources:
        async def owned(): return self._hit("owned", self._owned)
        async def wishlist(): return self._hit("wishlist", self._wishlist)
        async def appdetails(appid): return self._hit("appdetails", self._store)
        async def review_pct(appid): return self._hit("review", self._review)
        async def hltb(title, appid=None): return self._hit("hltb", self._hltb)
        async def metacritic(title): return self._hit("metacritic", self._meta)
        async def gfn(): return self._hit("gfn", GfnIndex(set(), set()))
        async def hardware(req): return self._hit("hardware", Verdict(verdict="runs", reason="ok"))
        async def prices(appids): return self._hit("prices", {})
        async def meta(appids): return self._hit("meta", self._meta_items)
        async def cover(url): return self._hit("cover", self._cover)
        async def fallback_cover(title, score_url): return self._hit("fallback_cover", self._fallback)
        async def hltb_page(url): return self._hit("hltb_page", self._hltb_page)
        async def metacritic_page(url): return self._hit("metacritic_page", self._mc_page)
        return sync.Sources(owned, wishlist, appdetails, review_pct, hltb, metacritic, None, gfn, hardware, prices, meta,
                            cover, fallback_cover, hltb_page, metacritic_page)


def store(metacritic=None, released=True):
    return StoreInfo("Game", metacritic, "$9.99", 0, released, "Memory: 4 GB RAM")


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "t.db")


async def test_sync_preserves_user_edits(conn):
    g = db.save(conn, Game("Hades", steam_appid=1, hype="High", status="done", hours_override=3))
    await sync.sync_library(conn, Stub().sources())
    assert db.get(conn, g.id) == g

    await sync.sync_library(conn, Stub(owned=[OwnedGame(1, "Hades", 90)]).sources())
    after = db.get(conn, g.id)
    assert after.playtime_min == 90
    assert (after.hype, after.status, after.hours_override) == ("High", "done", 3)


async def test_bought_wishlist_moves_to_backlog(conn):
    db.save(conn, Game("Celeste", list="wishlist", steam_appid=2, hype="Low"))
    await sync.sync_library(conn, Stub(owned=[OwnedGame(2, "Celeste", 0)]).sources())
    games = db.all_games(conn)
    assert len(games) == 1
    assert (games[0].list, games[0].hype) == ("backlog", "Low")


async def test_wishlist_is_imported_without_a_request_per_game(conn):
    stub = Stub(wishlist=[3, 4], meta_items={i: StoreMeta("", "u", name=f"Game {i}") for i in (3, 4)})
    src = stub.sources()

    async def prices(appids):
        return {a: PriceInfo("$9.99", 0, False) for a in appids}
    src.prices = prices
    src.hardware = None
    await sync.sync_all(conn, src, EMULATORS, sync.Progress())
    assert [(g.title, g.list, g.released, g.price) for g in db.all_games(conn)] == [
        ("Game 3", "wishlist", False, "$9.99"), ("Game 4", "wishlist", False, "$9.99")]
    assert stub.calls["appdetails"] == 2  # one per game, for the score


async def test_owned_game_attaches_to_manual_entry_with_same_title(conn):
    db.save(conn, Game("NieR:Automata", hype="High"))
    await sync.sync_library(conn, Stub(owned=[OwnedGame(524220, "NieR:Automata™", 5)]).sources())
    games = db.all_games(conn)
    assert len(games) == 1 and games[0].steam_appid == 524220 and games[0].hype == "High"


async def test_enrich_fills_only_missing(conn):
    stub = Stub(store=store(metacritic=88), hltb=Match("X", 10))
    g = db.save(conn, Game("X", steam_appid=4, hours_auto=5))
    g = await sync.enrich(conn, g, stub.sources(), GfnIndex(set(), set()), EMULATORS)
    assert "hltb" not in stub.calls
    assert (g.score_auto, g.score_source) == (88, "steam")
    assert (g.hw_verdict, g.gfn) == ("runs", False)


async def test_score_fallback_chain(conn):
    stub = Stub(store=store(metacritic=None), review=82)
    g = await sync.enrich(conn, db.save(conn, Game("X", steam_appid=5)), stub.sources(), GfnIndex(set(), set()), EMULATORS)
    assert (g.score_auto, g.score_source) == (82, "steam_reviews")


async def test_failing_source_does_not_abort(conn):
    stub = Stub(store=store(metacritic=70))
    src = stub.sources()

    async def boom(title, appid=None):
        raise RuntimeError("403")
    src.hltb = boom
    g = await sync.enrich(conn, db.save(conn, Game("X", steam_appid=6)), src, GfnIndex(set(), set()), EMULATORS)
    assert g.hours_auto is None and g.score_auto == 70


async def test_emulator_verdict_cached_per_platform(conn):
    stub = Stub()
    for t in ("A", "B"):
        await sync.enrich(conn, db.save(conn, Game(t, platform="Switch")), stub.sources(), GfnIndex(set(), set()), EMULATORS)
    assert stub.calls["hardware"] == 1
    assert sync.emu_verdicts(conn, EMULATORS) == {"Switch": "runs"}


async def test_sync_all_reports_progress(conn):
    stub = Stub(owned=[OwnedGame(1, "A", 0), OwnedGame(2, "B", 0)], store=store(70), hltb=Match("A", 4))
    progress = sync.Progress()
    await sync.sync_all(conn, stub.sources(), EMULATORS, progress)
    assert (progress.done, progress.total, progress.running) == (2, 2, False)
    assert all(g.hours_auto == 4 for g in db.all_games(conn))


async def test_missing_hours_survive_reopening_db_and_refresh_bypasses_cache(tmp_path):
    path = tmp_path / "game.db"
    conn = db.connect(path)
    game = db.save(conn, Game("Unlisted"))
    stub = Stub()
    await sync.sync_all(conn, stub.sources(), EMULATORS, sync.Progress())
    conn.close()
    conn = db.connect(path)
    await sync.sync_all(conn, stub.sources(), EMULATORS, sync.Progress())
    assert stub.calls["hltb"] == 1
    await sync.refresh(conn, game.id, stub.sources(), EMULATORS)
    assert stub.calls["hltb"] == 2


async def test_rate_limited_search_retries_when_retry_after_expires(conn, monkeypatch):
    seconds = 1000
    monkeypatch.setattr(db, "time", SimpleNamespace(time=lambda: seconds))
    game = db.save(conn, Game("Rated"))
    src = Stub().sources()
    calls = 0

    async def hours(title, appid):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise SourceHTTPError(429, "120")
        return Match(title, 5)

    src.hltb = hours
    await sync.sync_all(conn, src, EMULATORS, sync.Progress())
    seconds += 119
    await sync.sync_all(conn, src, EMULATORS, sync.Progress())
    assert calls == 1
    seconds += 1
    await sync.sync_all(conn, src, EMULATORS, sync.Progress())
    assert calls == 2 and db.get(conn, game.id).hours == 5


async def test_library_requests_overlap_and_import_uses_one_transaction(conn):
    src = Stub().sources()
    owned_started, wishlist_started = asyncio.Event(), asyncio.Event()

    async def owned():
        owned_started.set()
        await wishlist_started.wait()
        return [OwnedGame(1, "Bought", 0)]

    async def wishlist():
        wishlist_started.set()
        await owned_started.wait()
        return [1, 2]

    src.owned, src.wishlist = owned, wishlist
    statements = []
    conn.set_trace_callback(statements.append)
    await asyncio.wait_for(sync.sync_library(conn, src), 2)
    assert statements.count("COMMIT") == 1
    assert [(g.steam_appid, g.list) for g in db.all_games(conn)] == [(1, "backlog"), (2, "wishlist")]


async def test_import_rolls_back_a_failed_batch(conn):
    previous = db.save(conn, Game("Existing"))
    conn.execute("""CREATE TRIGGER reject_insert BEFORE INSERT ON games
                    WHEN NEW.steam_appid = 2 BEGIN SELECT RAISE(ABORT, 'invalid'); END""")
    src = Stub(owned=[OwnedGame(1, "Valid", 0), OwnedGame(2, "Invalid", 0)]).sources()
    with pytest.raises(sqlite3.IntegrityError, match="invalid"):
        await sync.sync_library(conn, src)
    assert db.all_games(conn) == [previous]


async def test_import_does_not_restore_game_deleted_while_steam_was_fetching(conn):
    removed = db.save(conn, Game("Removed", steam_appid=42))
    ready, resume = asyncio.Event(), asyncio.Event()
    src = Stub(wishlist=[42]).sources()

    async def owned():
        ready.set()
        await resume.wait()
        return [OwnedGame(42, "Removed", 0)]

    src.owned = owned
    importing = asyncio.create_task(sync.sync_library(conn, src))
    try:
        await asyncio.wait_for(ready.wait(), 2)
        db.delete(conn, removed.id)
        db.save(conn, Game("Replacement"))
    finally:
        resume.set()
        await importing
    assert [(g.title, g.steam_appid) for g in db.all_games(conn)] == [("Replacement", None)]


async def test_slow_gfn_does_not_delay_metadata_and_prices(conn):
    src = Stub(wishlist=[12], meta_items={12: StoreMeta("Desc", "cover", name="New")}).sources()
    ready, release, prices_started, meta_finished = [asyncio.Event() for _ in range(4)]
    initial_meta = src.meta

    async def gfn():
        ready.set()
        await release.wait()
        return GfnIndex(set(), set())

    async def prices(appids):
        prices_started.set()
        await meta_finished.wait()
        return {12: PriceInfo("$10.00", 0, True)}

    async def meta(appids):
        await prices_started.wait()
        meta_finished.set()
        return await initial_meta(appids)

    src.gfn, src.prices, src.meta = gfn, prices, meta
    progress = sync.Progress()
    task = asyncio.create_task(sync.sync_all(conn, src, EMULATORS, progress))
    try:
        await asyncio.wait_for(ready.wait(), 2)
        await asyncio.wait_for(meta_finished.wait(), 2)
        async with asyncio.timeout(2):
            while not (game := db.by_appid(conn, 12)) or game.price is None:
                await asyncio.sleep(.005)
        assert (game.title, game.cover_url, game.price) == ("New", "cover", "$10.00")
        assert progress.running
    finally:
        release.set()
        await task


async def test_slow_hours_do_not_block_scores_for_later_games(conn):
    for i in range(30):
        db.save(conn, Game(f"Game {i}"))
    release, later_score = asyncio.Event(), asyncio.Event()
    src = Stub().sources()

    async def hltb(title, appid):
        await release.wait()
        return Match(title, 2)

    async def score(title):
        if title == "Game 29":
            later_score.set()
        return Match(title, 80)

    src.hltb, src.metacritic = hltb, score
    task = asyncio.create_task(sync.sync_all(conn, src, EMULATORS, sync.Progress()))
    try:
        await asyncio.wait_for(later_score.wait(), 2)
        assert db.all_games(conn)[-1].score == 80
    finally:
        release.set()
        await task


async def test_enrich_does_not_revert_concurrent_user_edits(conn):
    g = db.save(conn, Game("X", steam_appid=7))
    stale = db.get(conn, g.id)
    edited = db.get(conn, g.id)
    edited.status, edited.hours_override = "done", 12
    db.save(conn, edited)
    await sync.enrich(conn, stale, Stub(store=store(70)).sources(), GfnIndex(set(), set()), EMULATORS)
    after = db.get(conn, g.id)
    assert (after.status, after.hours_override, after.score_auto) == ("done", 12, 70)


async def test_steam_failure_does_not_abort_sync(conn):
    db.save(conn, Game("Manual"))
    src = Stub(hltb=Match("Manual", 4)).sources()

    async def boom():
        raise RuntimeError("500")
    src.owned = src.wishlist = boom
    await sync.sync_all(conn, src, EMULATORS, sync.Progress())
    assert db.all_games(conn)[0].hours_auto == 4


async def test_placeholder_title_replaced_by_store_name(conn):
    g = db.save(conn, Game("1145360", list="wishlist", steam_appid=1145360))
    info = StoreInfo("Hades", 93, None, None, True, None)
    g = await sync.enrich(conn, g, Stub(store=info).sources(), GfnIndex(set(), set()), EMULATORS)
    assert g.title == "Hades"


async def test_owned_game_not_attached_to_non_pc_manual_entry(conn):
    db.save(conn, Game("Hollow Knight", platform="Switch"))
    await sync.sync_library(conn, Stub(owned=[OwnedGame(367520, "Hollow Knight", 0)]).sources())
    assert len(db.all_games(conn)) == 2


async def test_sync_all_processes_games_concurrently(conn):
    src = Stub(owned=[OwnedGame(i, f"G{i}", 0) for i in range(5)], store=store(70)).sources()
    all_started = asyncio.Event()
    started = set()

    async def slow_hltb(title, appid=None):
        started.add(title)
        if len(started) == 5:
            all_started.set()
        await all_started.wait()
        return Match(title, 3)

    src.hltb = slow_hltb
    await asyncio.wait_for(sync.sync_all(conn, src, EMULATORS, sync.Progress()), 3)
    assert all(g.hours_auto == 3 for g in db.all_games(conn))


async def test_throttle_serializes_concurrent_calls():
    import asyncio
    import time as _time
    calls = []

    async def hit():
        calls.append(_time.monotonic())
    throttled = sync._throttled(hit, delay=0.1)
    await asyncio.gather(*(throttled() for _ in range(3)))
    assert calls[2] - calls[0] >= 0.2


async def test_complete_backlog_game_skips_store_request(conn):
    stub = Stub(store=store(70))
    g = db.save(conn, Game("Done", steam_appid=8, hours_auto=5, score_auto=80, hw_verdict="runs",
                           requirements_checked_at="2026-12-19"))
    await sync.enrich(conn, g, stub.sources(), GfnIndex(set(), set()), EMULATORS)
    assert "appdetails" not in stub.calls


async def test_wishlist_prices_come_from_one_batch_call(conn):
    for appid in (11, 12):
        db.save(conn, Game(f"W{appid}", list="wishlist", steam_appid=appid, score_auto=80, hw_verdict="runs",
                           hours_auto=5, requirements_checked_at="2026-12-19"))
    stub = Stub(store=store(70))
    src = stub.sources()
    batches = []

    async def prices(appids):
        batches.append(sorted(appids))
        return {a: PriceInfo("$1.00", 50, True) for a in appids}
    src.prices = prices
    await sync.sync_all(conn, src, EMULATORS, sync.Progress())
    assert batches == [[11, 12]]
    assert "appdetails" not in stub.calls
    assert {(g.price, g.discount_pct) for g in db.all_games(conn)} == {("$1.00", 50)}


async def test_sync_all_enriches_games_in_every_status(conn):
    for status in ("backlog", "done", "dropped", "ignored", "online"):
        db.save(conn, Game(f"G-{status}", status=status))
    await sync.sync_all(conn, Stub(hltb=Match("x", 7)).sources(), EMULATORS, sync.Progress())
    assert {g.status: g.hours_auto for g in db.all_games(conn)} == dict.fromkeys(
        ("backlog", "done", "dropped", "ignored", "online"), 7)


async def test_sync_fetches_meta_once(conn):
    db.save(conn, Game("GRIS", steam_appid=1))
    stub = Stub(meta_items={1: StoreMeta("О девочке", "https://x/header.jpg")})
    for _ in range(2):
        await sync.sync_all(conn, stub.sources(), EMULATORS, sync.Progress())
    g = db.by_appid(conn, 1)
    assert (g.description, g.cover_url) == ("О девочке", "https://x/header.jpg")
    assert stub.calls["meta"] == 1


async def test_steam_requirements_are_shared_and_failed_refresh_keeps_cache(tmp_path):
    path = tmp_path / "library.db"
    alice, bob = db.connect(path), db.connect(path, "bob")
    game = db.save(alice, Game("Shared", steam_appid=11, score_auto=88, hours_auto=5, description="", cover_url=""))
    other = db.save(bob, Game("Shared", steam_appid=11, hype="High", hours_override=13))
    info = StoreInfo("Shared", 88, None, None, True, "Memory: 8 GB RAM", "Memory: 16 GB RAM")
    stub = Stub(store=info)
    src = stub.sources()
    src.hardware = None
    await sync.sync_all(alice, src, EMULATORS, sync.Progress())
    await sync.sync_all(bob, src, EMULATORS, sync.Progress())
    assert stub.calls["appdetails"] == 1
    alice_game, bob_game = db.get(alice, game.id), db.get(bob, other.id)
    assert alice_game.requirements_checked_at == bob_game.requirements_checked_at
    assert bob_game.requirements_min == "Memory: 8 GB RAM"
    assert bob_game.requirements_recommended == "Memory: 16 GB RAM"

    unavailable = Stub().sources()
    unavailable.hardware = None
    await sync.refresh(bob, other.id, unavailable, EMULATORS)
    assert db.get(bob, other.id).requirements_recommended == "Memory: 16 GB RAM"
    src.appdetails = Stub(store=StoreInfo("Shared", 88, None, None, True, None,
                                          requirements_complete=False)).sources().appdetails
    await sync.refresh(bob, other.id, src, EMULATORS)
    assert db.get(alice, game.id).requirements_recommended == "Memory: 16 GB RAM"
    src.appdetails = Stub(store=StoreInfo("Shared", 88, None, None, True, "Memory: 12 GB RAM")).sources().appdetails
    await sync.refresh(bob, other.id, src, EMULATORS)
    assert db.get(alice, game.id).requirements_min == "Memory: 12 GB RAM"
    assert db.get(alice, game.id).requirements_recommended is None
    assert db.get(bob, other.id).hours == 13 and db.get(bob, other.id).hype == "High"


async def test_missing_steam_score_does_not_refetch_cached_requirements(tmp_path):
    path = tmp_path / "library.db"
    alice, bob = db.connect(path), db.connect(path, "bob")
    db.save(alice, Game("Shared", steam_appid=11, requirements_checked_at="2026-12-19", requirements_min="Memory: 8 GB"))
    db.save(bob, Game("Shared", steam_appid=11))
    stub = Stub()
    await sync.sync_all(bob, stub.sources(), EMULATORS, sync.Progress())
    assert stub.calls.get("appdetails", 0) == 0


async def test_fallback_cover_when_steam_has_none(conn):
    db.save(conn, Game("Has", steam_appid=1))
    db.save(conn, Game("Bare", steam_appid=2))
    db.save(conn, Game("Zelda", platform="Switch"))
    stub = Stub(meta_items={1: StoreMeta("", "https://steam/1.jpg"), 2: StoreMeta("", None)}, fallback="https://mc/x.jpg")
    for _ in range(2):
        await sync.sync_all(conn, stub.sources(), EMULATORS, sync.Progress())
    assert {g.title: g.cover_url for g in db.all_games(conn)} == {
        "Has": "https://steam/1.jpg", "Bare": "https://mc/x.jpg", "Zelda": "https://mc/x.jpg"}
    assert stub.calls["fallback_cover"] == 2


async def test_missing_cover_is_searched_again_only_on_refresh(conn):
    g = db.save(conn, Game("Zelda", platform="Switch"))
    stub = Stub()
    for _ in range(2):
        await sync.sync_all(conn, stub.sources(), EMULATORS, sync.Progress())
    assert (db.get(conn, g.id).cover_url, stub.calls["fallback_cover"]) == ("", 1)
    await sync.refresh(conn, g.id, stub.sources(), EMULATORS)
    assert stub.calls["fallback_cover"] == 2


async def test_refresh_fetches_description_of_new_game(conn):
    g = db.save(conn, Game("GRIS", steam_appid=1))
    g = await sync.refresh(conn, g.id, Stub(meta_items={1: StoreMeta("О девочке", "u")}).sources(), EMULATORS)
    assert (g.description, g.cover_url) == ("О девочке", "u")


async def test_link_replaces_value_and_survives_refresh(conn):
    g = db.save(conn, Game("GRIS", hours_auto=99, hours_override=5))
    stub = Stub(hltb=Match("Wrong", 99), hltb_page=Match("GRIS", 3.5))
    assert await sync.link(conn, g.id, "https://www.howlongtobeat.com/game/1/x", stub.sources()) is None
    g = db.get(conn, g.id)
    assert (g.hours, g.hours_override, g.hltb_name) == (3.5, None, "GRIS")
    g = await sync.refresh(conn, g.id, stub.sources(), EMULATORS)
    assert (g.hours, g.hltb_name, g.hltb_url) == (3.5, "GRIS", "https://howlongtobeat.com/game/1")
    assert "hltb" not in stub.calls


async def test_linked_score_beats_store_score_on_refresh(conn):
    g = db.save(conn, Game("GRIS", steam_appid=1, score_auto=50, score_override=10))
    stub = Stub(store=store(metacritic=50), meta=Match("Wrong", 40), mc_page=Match("GRIS", 84))
    assert await sync.link(conn, g.id, "https://www.metacritic.com/game/gris/", stub.sources()) is None
    g = await sync.refresh(conn, g.id, stub.sources(), EMULATORS)
    assert (g.score, g.score_source, g.score_name, g.score_url) == (
        84, "metacritic", "GRIS", "https://www.metacritic.com/game/gris/")
    assert "metacritic" not in stub.calls


async def test_failing_linked_page_never_falls_back_to_search(conn):
    g = db.save(conn, Game("GRIS", steam_appid=1, hltb_url="u", score_url="u"))
    stub = Stub(store=store(metacritic=50), hltb=Match("Wrong", 9), meta=Match("Wrong", 40), review=30)
    g = await sync.enrich(conn, g, stub.sources(), GfnIndex(set(), set()), EMULATORS)
    assert (g.hours, g.score) == (None, None)


@pytest.mark.parametrize("url", ["https://example.com/game/x", "https://howlongtobeat.com/game/1",
                                 "https://www.metacritic.com/game/gris/"])
async def test_bad_link_changes_nothing(conn, url):
    g = db.save(conn, Game("GRIS", hours_auto=4, score_auto=80))
    assert await sync.link(conn, g.id, url, Stub().sources())
    assert db.get(conn, g.id) == g


@pytest.mark.parametrize("before, after", [("https://mc/wrong.jpg", "https://mc/right.jpg"),
                                           (f"{ASSETS}/steam/1.jpg", f"{ASSETS}/steam/1.jpg")])
async def test_linking_metacritic_replaces_only_non_steam_cover(conn, before, after):
    g = db.save(conn, Game("GRIS", cover_url=before))
    stub = Stub(mc_page=Match("GRIS", 84), fallback="https://mc/right.jpg")
    await sync.link(conn, g.id, "https://www.metacritic.com/game/gris/", stub.sources())
    assert db.get(conn, g.id).cover_url == after


async def test_link_added_during_sync_is_not_reverted(conn, monkeypatch):
    monkeypatch.setattr(sync, "CONCURRENCY", 1)
    db.save(conn, Game("First"))
    second = db.save(conn, Game("Second", hours_auto=99, hltb_name="Wrong"))
    src = Stub(hltb_page=Match("Second", 3.5)).sources()

    async def hltb(title, appid=None):
        await sync.link(conn, second.id, "https://howlongtobeat.com/game/1", src)
    src.hltb = hltb
    await sync.sync_all(conn, src, EMULATORS, sync.Progress())
    assert db.get(conn, second.id).hours_auto == 3.5


async def test_fallback_cover_for_game_steam_no_longer_lists(conn):
    db.save(conn, Game("Titan Quest", steam_appid=4540))
    stub = Stub(meta_items={1: StoreMeta("", None)}, fallback="https://mc/x.jpg")
    await sync.sync_all(conn, stub.sources(), EMULATORS, sync.Progress())
    g = db.by_appid(conn, 4540)
    assert (g.description, g.cover_url) == ("", "https://mc/x.jpg")


async def test_link_made_while_game_is_being_enriched_wins(conn):
    g = db.save(conn, Game("GRIS"))
    src = Stub(hltb_page=Match("GRIS", 3.5), mc_page=Match("GRIS", 84), fallback="https://mc/right.jpg").sources()

    async def slow_hltb(title, appid=None):
        await sync.link(conn, g.id, "https://howlongtobeat.com/game/1", src)
        return Match("Wrong", 99)

    async def slow_metacritic(title):
        await sync.link(conn, g.id, "https://www.metacritic.com/game/gris/", src)
        return Match("Wrong", 10)
    src.hltb, src.metacritic = slow_hltb, slow_metacritic
    await sync.enrich(conn, g, src, GfnIndex(set(), set()), EMULATORS)
    after = db.get(conn, g.id)
    assert (after.hltb_name, after.hours_auto, after.score_name, after.score_auto) == ("GRIS", 3.5, "GRIS", 84)
    assert after.gfn is False  # the rest is still saved


async def test_game_deleted_while_being_enriched_does_not_abort_sync(conn):
    g = db.save(conn, Game("Gone"))
    db.save(conn, Game("Stays"))
    src = Stub().sources()

    async def hltb(title, appid=None):
        db.delete(conn, g.id)
        return Match(title, 3)
    src.hltb = hltb
    progress = sync.Progress()
    await sync.sync_all(conn, src, EMULATORS, progress)
    assert [(x.title, x.hours_auto) for x in db.all_games(conn)] == [("Stays", 3)]
    assert progress.done == 2


async def test_without_hardware_check_verdict_is_kept_and_store_not_asked(conn):
    g = db.save(conn, Game("X", steam_appid=1, score_auto=80, hours_auto=5, hw_verdict="no", hw_reason="weak"))
    fresh = db.save(conn, Game("Y", steam_appid=2, score_auto=80, hours_auto=5, requirements_checked_at="2026-12-19"))
    stub = Stub(store=store(70))
    src = stub.sources()
    src.hardware = None
    await sync.enrich(conn, fresh, src, GfnIndex(set(), set()), EMULATORS)
    assert "appdetails" not in stub.calls
    g = await sync.refresh(conn, g.id, src, EMULATORS)
    assert (g.hw_verdict, g.hw_reason) == ("no", "weak")


async def test_failure_log_hides_url_parameters(caplog):
    async def fetch():
        raise RuntimeError("connect error, uri: https://api.steampowered.com/x?key=SECRET&steamid=1, source: dns")
    assert await sync.safe(fetch) is None
    assert "SECRET" not in caplog.text and "api.steampowered.com/x" in caplog.text


@pytest.mark.parametrize("kind, played_min, status", [
    ("game", 8 * 60, "done"), ("game", 7 * 60, "backlog"), ("game", 0, "backlog"),
    ("online", 600 * 60, "online"), ("software", 600 * 60, "ignored")])
async def test_new_library_game_gets_status(conn, kind, played_min, status):
    stub = Stub(owned=[OwnedGame(1, "X", played_min)], hltb=Match("X", 10), meta_items={1: StoreMeta("", "u", kind)})
    await sync.sync_all(conn, stub.sources(), EMULATORS, sync.Progress())
    assert db.by_appid(conn, 1).status == status


@pytest.mark.parametrize("meta_items", [{}, {1: StoreMeta("", "u")}])
async def test_multiplayer_title_is_online_without_hours_or_online_tags(conn, meta_items):
    stub = Stub(owned=[OwnedGame(1, "Example: MULTIPLAYER", 0)], meta_items=meta_items)
    await sync.sync_all(conn, stub.sources(), EMULATORS, sync.Progress())
    game = db.by_appid(conn, 1)
    assert (game.status, game.auto_status) == ("online", False)


async def test_relabel_uses_multiplayer_in_saved_or_steam_title(conn):
    saved = db.save(conn, Game("Example Multiplayer", steam_appid=1, status="done"))
    steam_title = db.save(conn, Game("Example", steam_appid=2, status="dropped"))
    utility = db.save(conn, Game("Multiplayer SDK", steam_appid=3))
    stub = Stub(meta_items={2: StoreMeta("", "u", name="Example – MultiPlayer"),
                            3: StoreMeta("", None, "software")})
    assert await sync.relabel(conn, stub.sources()) == {"online": 2, "ignored": 1}
    assert [db.get(conn, g.id).status for g in (saved, steam_title, utility)] == ["online", "online", "ignored"]


async def test_status_is_guessed_once(conn):
    stub = Stub(owned=[OwnedGame(1, "X", 60)], hltb=Match("X", 10), meta_items={1: StoreMeta("", "u")})
    await sync.sync_all(conn, stub.sources(), EMULATORS, sync.Progress())
    stub._owned = [OwnedGame(1, "X", 6000)]
    await sync.sync_all(conn, stub.sources(), EMULATORS, sync.Progress())
    assert db.by_appid(conn, 1).status == "backlog"


async def test_games_already_in_library_keep_status(conn):
    db.save(conn, Game("X Multiplayer", steam_appid=1, playtime_min=6000, hours_auto=10))
    stub = Stub(owned=[OwnedGame(1, "X Multiplayer", 6000)], meta_items={1: StoreMeta("", "u", "online")})
    await sync.sync_all(conn, stub.sources(), EMULATORS, sync.Progress())
    assert db.by_appid(conn, 1).status == "backlog"


async def test_relabel_replaces_statuses_of_steam_library_games_only(conn):
    def add(title, **kw):
        return db.save(conn, Game(title, **{"status": "dropped", "hype": "High", **kw})).id
    finished = add("Finished", steam_appid=1, playtime_min=600, hours_auto=10)
    online = add("Online", steam_appid=2, playtime_min=600, hours_auto=10)
    fresh = add("Fresh", steam_appid=3, hours_auto=10)
    unknown = add("No length yet", steam_appid=4)
    manual = add("Manual", platform="Switch")
    wish = add("Wish", steam_appid=5, list="wishlist")
    stub = Stub(meta_items={i: StoreMeta("", "u", "online" if i == 2 else "game") for i in range(1, 6)})
    assert await sync.relabel(conn, stub.sources()) == {"done": 1, "online": 1, "backlog": 2}
    status = {g.id: g.status for g in db.all_games(conn)}
    assert status == {finished: "done", online: "online", fresh: "backlog", unknown: "backlog", manual: "dropped", wish: "dropped"}
    assert db.get(conn, unknown).auto_status is True  # decided by the next sync
    assert db.get(conn, finished).hype == "High"


async def test_relabel_changes_nothing_when_steam_is_unavailable(conn):
    g = db.save(conn, Game("X", steam_appid=1, status="dropped"))
    assert await sync.relabel(conn, Stub().sources()) is None
    assert db.get(conn, g.id) == g


async def test_gate_allows_burst_then_waits_for_window():
    import asyncio
    import time as _time
    calls = []

    async def hit():
        calls.append(_time.monotonic())
    throttled = sync._throttled(hit, gate=sync._gate(delay=0, limit=2, window=0.2))
    await asyncio.gather(*(throttled() for _ in range(3)))
    assert calls[1] - calls[0] < 0.1
    assert calls[2] - calls[0] >= 0.2


async def test_games_to_play_are_enriched_first(conn, monkeypatch):
    monkeypatch.setattr(sync, "CONCURRENCY", 1)
    for status in ("done", "ignored", "backlog"):
        db.save(conn, Game(status, status=status))
    src, seen = Stub().sources(), []

    async def hltb(title, appid=None):
        seen.append(title)
    src.hltb = hltb
    await sync.sync_all(conn, src, EMULATORS, sync.Progress())
    assert seen[0] == "backlog"


async def test_add_game_search_does_not_queue_behind_sync_hltb(monkeypatch):
    from backlog.config import Config
    from backlog.sources import hltb
    async def search(self, title, appid=None): return None
    async def candidates(self, title): return []
    monkeypatch.setattr(hltb.HltbClient, "search", search)
    monkeypatch.setattr(hltb.HltbClient, "candidates", candidates)
    src = sync.real_sources(Config(None, None, None, None, {}), None)
    queued = [asyncio.create_task(src.hltb(f"Game {i}", None)) for i in range(4)]   # ~4.5 s of spacing
    await asyncio.sleep(0)
    await asyncio.wait_for(src.hltb_candidates("Batman"), 1)
    for t in queued: t.cancel()
