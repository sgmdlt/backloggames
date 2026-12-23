"""Imperative shell: pull external data into the store. Never deletes games."""
import asyncio
import logging
import json
import sqlite3
import time
from collections import Counter, deque
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, datetime
from typing import Any

import anthropic
from google import genai
from google.genai import types

from backlog import db
from backlog.config import Config
from backlog.models import Game, STEAM_DATASET_SOURCE, clean_title
from backlog.sources import Candidate, SourceStats, active_source
from backlog.sources import Match, SourceHTTPError, error_text, gfn, hardware, hltb, igdb, metacritic, opencritic, steam
from backlog.sources.gfn import GfnIndex
from backlog.sources.hardware import Verdict
from backlog.sources.steam import OwnedGame, PriceInfo, StoreInfo, StoreMeta

log = logging.getLogger(__name__)
DELAY_S = 0.5  # between requests to one site
HLTB_DELAY_S = 1.5  # answers 429 at 0.5: one search makes up to four requests
STORE_LIMIT, STORE_WINDOW_S = 180, 300  # the Steam store refuses more than ~200 requests in 5 minutes
CONCURRENCY = 24  # maximum concurrent operations per source
GEMINI_DELAY_S = 4.0  # free tier allows ~15 requests/minute
Emulators = dict[str, dict]
BAD_LINK = "Нужна ссылка вида howlongtobeat.com/game/… или metacritic.com/game/…"
NO_DATA = "На этой странице нет данных"


@dataclass
class Sources:
    owned: Callable[[], Awaitable[list[OwnedGame]]]
    wishlist: Callable[[], Awaitable[list[int]]]
    appdetails: Callable[[int], Awaitable[StoreInfo | None]]
    review_pct: Callable[[int], Awaitable[int | None]]
    hltb: Callable[[str, int | None], Awaitable[Match | None]]
    metacritic: Callable[[str], Awaitable[Match | None]]
    opencritic: Callable[[str], Awaitable[Match | None]] | None
    gfn: Callable[[], Awaitable[GfnIndex]]
    hardware: Callable[[str], Awaitable[Verdict]] | None  # None: no machine or no LLM key
    prices: Callable[[list[int]], Awaitable[dict[int, PriceInfo]]]
    meta: Callable[[list[int]], Awaitable[dict[int, StoreMeta]]]
    cover: Callable[[str], Awaitable[bytes | None]]
    fallback_cover: Callable[[str, str | None], Awaitable[str]]  # title, linked score page -> image URL or ""
    hltb_page: Callable[[str], Awaitable[Match | None]]
    metacritic_page: Callable[[str], Awaitable[Match | None]]
    details: Callable[[list[int]], Awaitable[dict[int, StoreInfo]]] | None = None
    igdb: Callable[[list[int]], Awaitable[dict[int, float]]] | None = None
    igdb_search: Callable[[str], Awaitable[list[Candidate]]] | None = None
    hltb_candidates: Callable[[str], Awaitable[list[Candidate]]] | None = None
    hltb_steam_appid: Callable[[str], Awaitable[int | None]] | None = None
    hardware_context: Callable[[Game], str | None] | None = None


_report: ContextVar[dict[str, SourceStats] | None] = ContextVar("report", default=None)


def _measured(src: Sources, report: dict[str, SourceStats]) -> Sources:
    def wrap(name, fn):
        stats = report[name] = SourceStats()

        async def call(*args):
            token = active_source.set(stats)
            start = time.monotonic()
            stats.calls += 1
            try:
                return await fn(*args)
            except Exception:
                stats.errors += 1
                raise
            finally:
                stats.seconds += time.monotonic() - start
                active_source.reset(token)
        return call

    return replace(src, **{f.name: wrap(f.name, fn) for f in fields(src)
                           if f.name != "hardware_context" and (fn := getattr(src, f.name))})


@dataclass
class Progress:
    done: int = 0
    total: int = 0
    current: str = ""
    running: bool = False
    stage: str = ""
    revision: int = 0
    metrics: dict[str, SourceStats] = field(default_factory=dict)
    elapsed: float = 0
    ready: float = 0


_sync_db: ContextVar[sqlite3.Connection | None] = ContextVar("sync_db", default=None)


class RateGate:
    """Space request starts and respect a service-wide Retry-After."""
    def __init__(self, delay: float, limit: int | None, window: float, key: str = ""):
        self.key = "sync_gate:" + key if key else ""
        self.restored = False
        self.delay, self.limit, self.window = delay, limit, window
        self.lock = asyncio.Lock()
        self.passed: deque[float] = deque([float("-inf")], maxlen=limit or 1)
        self.resume_at = 0.0

    def checkpoint(self) -> None:
        if self.key and (conn := _sync_db.get()):
            offset = time.time() - time.monotonic()
            db.set_setting(conn, self.key, {
                "starts": [t + offset for t in self.passed if t >= 0],
                "resume": self.resume_at + offset,
            })

    def defer(self, delay: float) -> None:
        self.resume_at = max(self.resume_at, time.monotonic() + delay)
        self.checkpoint()

    async def wait(self) -> None:
        async with self.lock:
            if self.key and not self.restored and (conn := _sync_db.get()):
                state = db.get_setting(conn, self.key, {})
                offset = time.time() - time.monotonic()
                self.passed.extend(t - offset for t in state.get("starts", []))
                self.resume_at = max(self.resume_at, state.get("resume", 0) - offset)
                self.restored = True
            while True:
                ready = max(self.resume_at, self.passed[-1] + self.delay)
                if len(self.passed) == self.limit:
                    ready = max(ready, self.passed[0] + self.window)
                now = time.monotonic()
                if ready <= now:
                    self.passed.append(now)
                    self.checkpoint()
                    return
                await asyncio.sleep(ready - now)


def _gate(delay: float = DELAY_S, limit: int | None = None, window: float = 0, key: str = "") -> RateGate:
    return RateGate(delay, limit, window, key)


def _throttled(fn: Callable[..., Awaitable[Any]], delay: float = DELAY_S,
               gate: RateGate | None = None) -> Callable[..., Awaitable[Any]]:
    limiter = gate or _gate(delay)

    async def wrapper(*args):
        start = time.monotonic()
        await limiter.wait()
        if stats := active_source.get():
            stats.waiting += time.monotonic() - start
        try:
            return await fn(*args)
        except SourceHTTPError as error:
            if error.status == 429:
                limiter.defer(error.retry_delay())
            raise

    return wrapper


def real_sources(cfg: Config, machine: str | None) -> Sources:
    hltb_client = hltb.HltbClient()

    async def owned():
        if not (cfg.steam_api_key and cfg.steam_id):
            return []
        return await steam.fetch_owned(cfg.steam_api_key, cfg.steam_id)

    async def wishlist():
        return await steam.fetch_wishlist(cfg.steam_id) if cfg.steam_id else []

    async def oc(title: str):
        return await opencritic.search(title, cfg.opencritic_api_key or "")

    ui_gate = _gate(HLTB_DELAY_S, key="hltb-ui")
    hltb_gate, mc_gate, oc_gate = _gate(HLTB_DELAY_S, key="hltb"), _gate(key="mc"), _gate(key="oc")
    mc_find, mc_cover = _throttled(metacritic.find_page, gate=mc_gate), _throttled(metacritic.fetch_cover, gate=mc_gate)

    async def find_oc_cover(title: str):
        return await opencritic.find_cover(title, cfg.opencritic_api_key or "")
    oc_cover = _throttled(find_oc_cover, gate=oc_gate)

    async def fallback_cover(title: str, score_url: str | None) -> str:
        mc_error = None
        try:
            page = score_url or await mc_find(title)
            if page and (cover := await mc_cover(page)):
                return cover
        except Exception as error:
            mc_error = error
            log.warning("Metacritic cover lookup failed: %s", error_text(error))
        if cfg.opencritic_api_key:
            try:
                if cover := await oc_cover(title):
                    return cover
            except Exception as error:
                if isinstance(mc_error, SourceHTTPError) and mc_error.status == 429:
                    log.warning("OpenCritic cover lookup failed: %s", error_text(error))
                    raise mc_error from error
                raise
        if mc_error:
            raise mc_error
        return ""

    hw: Callable[[str], Awaitable[Verdict]] | None = None
    if machine and cfg.gemini_api_key:
        gemini = genai.Client(api_key=cfg.gemini_api_key, http_options=types.HttpOptions(api_version="v1beta"))

        async def check(req: str):
            return await hardware.check_gemini(req, machine, gemini)
        hw = _throttled(check, gate=_gate(GEMINI_DELAY_S, key="gemini"))
    elif machine and cfg.anthropic_api_key:
        claude = anthropic.AsyncAnthropic(api_key=cfg.anthropic_api_key)

        async def check_claude(req: str):
            return await hardware.check_claude(req, machine, claude)
        hw = check_claude

    catalog = igdb.Client(cfg.twitch_client_id, cfg.twitch_client_secret) \
        if cfg.twitch_client_id and cfg.twitch_client_secret else None
    return Sources(
        igdb=catalog.lookup if catalog else None, igdb_search=catalog.search if catalog else None,
        owned=owned, wishlist=wishlist, details=_throttled(steam.fetch_details, gate=_gate(key="details")),
        appdetails=_throttled(steam.fetch_appdetails, gate=_gate(limit=STORE_LIMIT, window=STORE_WINDOW_S, key="store")),
        review_pct=_throttled(steam.fetch_review_pct, gate=_gate(key="reviews")),
        hltb=_throttled(hltb_client.search, gate=hltb_gate), metacritic=_throttled(metacritic.search, gate=mc_gate),
        opencritic=_throttled(oc, gate=oc_gate) if cfg.opencritic_api_key else None,
        gfn=gfn.fetch_gfn, hardware=hw, prices=steam.fetch_prices, meta=steam.fetch_meta,
        cover=steam.fetch_cover, fallback_cover=fallback_cover,
        hltb_page=_throttled(hltb.fetch_page, gate=hltb_gate),
        # The add-game dialog has its own gate so a person never waits behind a sync's queue.
        hltb_candidates=_throttled(hltb_client.candidates, gate=ui_gate),
        hltb_steam_appid=_throttled(hltb.fetch_steam_appid, gate=ui_gate),
        metacritic_page=_throttled(metacritic.fetch_page, gate=mc_gate),
    )


async def safe(fn: Callable[..., Awaitable[Any]], *args) -> Any:
    try:
        return await fn(*args)
    except Exception as e:  # one failing site must not abort the whole sync
        log.warning("%s%r failed: %s", getattr(fn, "__name__", fn), args, error_text(e))
        return None


def _apply_store(g: Game, info: StoreInfo, *, force: bool = False) -> None:
    g.released, g.price, g.discount_pct = info.released, info.price, info.discount_pct
    if g.title == str(g.steam_appid):  # placeholder left by a failed appdetails call
        g.title = info.name
    if (force or g.score_auto is None) and info.metacritic and not g.score_url:
        g.score_auto, g.score_source, g.score_name = info.metacritic, "steam", info.name


async def sync_library(conn: sqlite3.Connection, src: Sources) -> bool:
    before = db.game_identities(conn)
    async with asyncio.TaskGroup() as tasks:
        owned = tasks.create_task(safe(src.owned))
        wishlist = tasks.create_task(safe(src.wishlist))
    remaining = db.game_identities(conn)

    def identity(row):
        if row:
            appid, title, _ = row
            return appid if appid is not None else clean_title(title).casefold()
        return None

    deleted = [row for game_id, row in before.items() if identity(remaining.get(game_id)) != identity(row)]
    deleted_appids = {appid for appid, _, _ in deleted if appid is not None}
    deleted_manual = {clean_title(title).casefold() for appid, title, platform in deleted
                      if appid is None and platform == "PC"}
    manual = {clean_title(title).casefold(): game_id for game_id, (appid, title, platform) in remaining.items()
              if appid is None and platform == "PC"}
    changed = False
    with conn:
        for o in owned.result() or []:
            title = clean_title(o.name)
            if o.appid in deleted_appids or title.casefold() in deleted_manual:
                deleted_appids.add(o.appid)
                continue
            g = db.by_appid(conn, o.appid)
            if g is None and (manual_id := manual.pop(title.casefold(), None)) is not None:
                g = db.get(conn, manual_id)
            g = g or Game(title, auto_status=True)
            if (g.steam_appid, g.list, g.playtime_min) != (o.appid, "backlog", o.playtime_min):
                g.steam_appid, g.list, g.playtime_min = o.appid, "backlog", o.playtime_min
                db.save(conn, g, commit=False)
                changed = True
        for appid in wishlist.result() or []:
            if appid not in deleted_appids and not db.by_appid(conn, appid):
                db.save(conn, Game(str(appid), list="wishlist", steam_appid=appid), commit=False)
                changed = True
    return changed


def emu_verdicts(conn: sqlite3.Connection, emulators: Emulators) -> dict[str, str]:
    return {p: v for p in emulators if (v := db.get_setting(conn, f"emu:{p}", None))}


async def _search(conn, game_id, source, fn, args, force):
    query = json.dumps(args, ensure_ascii=False)
    if game_id is not None and not force and db.retry_pending(conn, game_id, source, query):
        key = {"store": "appdetails", "steam_reviews": "review_pct", "cover": "fallback_cover"}.get(source, source)
        if (report := _report.get()) and key in report:
            report[key].cached += 1
        return None
    try:
        result = await fn(*args)
    except Exception as error:
        log.warning("%s failed: %s", source, error_text(error))
        limited = isinstance(error, SourceHTTPError) and error.status == 429
        if game_id is not None:
            delay = error.retry_delay() if isinstance(error, SourceHTTPError) and limited else 1800
            db.record_attempt(conn, game_id, source, query, "rate-limited" if limited else "error", delay)
        return None
    if game_id is not None:
        db.record_attempt(conn, game_id, source, query, None if result else "missing", 7 * 86400)
    return result


def _bounded_sources(src: Sources) -> Sources:
    def limited(fn, slots):
        async def call(*args):
            async with slots:
                return await fn(*args)
        return call

    overrides = {}
    for group in (("hltb", "hltb_page"), ("metacritic", "metacritic_page"), ("opencritic",),
                  ("appdetails",), ("review_pct",), ("fallback_cover",), ("hardware",)):
        slots = asyncio.Semaphore(CONCURRENCY)
        for name in group:
            if fn := getattr(src, name):
                overrides[name] = limited(fn, slots)
    return replace(src, **overrides)


async def enrich(conn: sqlite3.Connection, g: Game, src: Sources, gfn_index: GfnIndex | None,
                 emulators: Emulators, *, force: bool = False,
                 durations: asyncio.Task | None = None,
                 changed: Callable[[Game], None] | None = None,
                 emulator_locks: dict[str, asyncio.Lock] | None = None) -> Game:
    game_id = g.id

    def current():
        now = db.get(conn, game_id) if game_id is not None else None
        return now if now and (now.steam_appid, now.title) == (g.steam_appid, g.title) else None

    def publish(now, **fields):
        names = [name for name, value in fields.items() if getattr(now, name) != value]
        if not names:
            return
        for name in names:
            setattr(now, name, fields[name])
        db.update_many(conn, [(now, names)])
        if changed:
            changed(now)

    async def search(name, fn, *args):
        return await _search(conn, game_id, name, fn, args, force)

    async def store_info():
        requirement_key = json.dumps([g.steam_appid])
        if g.steam_appid is None or not (
            force or (g.score is None and g.requirements_checked_at is None) or g.title == str(g.steam_appid)
            or (g.platform == "PC" and g.requirements_checked_at is None and (
                game_id is None or not db.retry_pending(conn, game_id, "requirements", requirement_key)
            ))
        ):
            return None
        info = await search("store", src.appdetails, g.steam_appid)
        if info and (now := current()):
            copy = replace(now)
            _apply_store(copy, info, force=force)
            fields = dict(title=copy.title, score_auto=copy.score_auto,
                          score_source=copy.score_source, score_name=copy.score_name)
            if force or now.requirements_checked_at is None:
                if info.requirements_complete:
                    fields.update(requirements_min=info.requirements_min,
                                  requirements_recommended=info.requirements_recommended,
                                  requirements_checked_at=datetime.now(UTC).isoformat(timespec="seconds"))
                    if game_id is not None and db.source_outcome(conn, game_id, "requirements"):
                        db.record_attempt(conn, game_id, "requirements", requirement_key, None)
                elif game_id is not None:
                    db.record_attempt(conn, game_id, "requirements", requirement_key, "error", 1800)
            if now.list != "wishlist" or now.price is None or force:
                fields.update(released=copy.released, price=copy.price, discount_pct=copy.discount_pct)
            publish(now, **fields)
            g.title = copy.title
        return info

    # A failed refresh must leave the previous catalog values available to other libraries.
    def needs_hours(game: Game) -> bool:
        return game.hours_override is None and (force or game.hours_auto is None)

    def needs_score(game: Game) -> bool:
        return game.score_override is None and (force or game.score_auto is None)

    async def hours():
        if g.title == str(g.steam_appid):
            await store_task
        now = current()
        if now and now.auto_status and (status := _automatic_status(now)):
            publish(now, status=status, auto_status=False)
        if durations and now and needs_hours(now) and not now.hltb_url:
            values = await durations
            now = current()
            if now and needs_hours(now) and not now.hltb_url and values and now.steam_appid in values:
                publish(now, hours_auto=values[now.steam_appid], hours_source="igdb", hltb_name=None)
        if now and needs_hours(now):
            link = now.hltb_url
            match = (await search("hltb", src.hltb_page, link) if link else
                     await search("hltb", src.hltb, clean_title(now.title), now.steam_appid))
            if match and (now := current()) and now.hltb_url == link and needs_hours(now):
                publish(now, hours_auto=match.value, hltb_name=match.name, hours_source="hltb")
        if (now := current()) and now.hours is not None and now.auto_status:
            publish(now, status="done" if now.looks_finished else "backlog", auto_status=False)

    async def score():
        if not g.score_url:
            info = await store_task
            if info and info.metacritic:
                return
        now = current()
        if not now or not needs_score(now):
            return
        link, title = now.score_url, clean_title(now.title)
        match, source = None, "metacritic"
        if link:
            match = await search(source, src.metacritic_page, link)
        else:
            for source, fn in (("metacritic", src.metacritic), ("opencritic", src.opencritic)):
                if fn and (match := await search(source, fn, title)):
                    break
            if not match and now.steam_appid is not None:
                pct = await search("steam_reviews", src.review_pct, now.steam_appid)
                if pct:
                    source, match = "steam_reviews", Match(None, pct)
        if match and (now := current()) and now.score_url == link and needs_score(now):
            publish(now, score_auto=int(match.value), score_source=source, score_name=match.name)

    async def cover():
        if g.title == str(g.steam_appid):
            await store_task
        now = current()
        if not now or now.cover_url or (now.steam_appid is not None and now.description is None):
            return
        link = now.score_url
        url = await search("cover", src.fallback_cover, clean_title(now.title), link)
        if url is not None and (now := current()) and not now.cover_url and now.score_url == link:
            publish(now, cover_url=url)

    async def hardware_check():
        if src.hardware is None:
            return
        if g.platform == "PC":
            await store_task
            now = current()
            if not now or now.platform != "PC" or now.hw_override is not None or not now.requirements_min:
                return
            context = src.hardware_context(now) if src.hardware_context else None
            if src.hardware_context and (context is None or now.hw_context == context and now.hw_verdict is not None):
                return
            if not src.hardware_context and now.hw_verdict is not None:
                return
            requirements = now.requirements_min
            if verdict := await safe(src.hardware, requirements):
                now = current()
                if (now and now.platform == "PC" and now.hw_override is None and now.requirements_min == requirements
                        and (not src.hardware_context or src.hardware_context(now) == context)):
                    publish(now, hw_verdict=verdict.verdict, hw_reason=verdict.reason, hw_context=context)
        elif g.platform in emulators:
            lock = emulator_locks[g.platform] if emulator_locks is not None else asyncio.Lock()
            async with lock:
                if db.get_setting(conn, f"emu:{g.platform}", None) is None:
                    if verdict := await safe(src.hardware, emulators[g.platform]["requirements"]):
                        db.set_setting(conn, f"emu:{g.platform}", verdict.verdict)
                        if changed:
                            changed(g)

    async with asyncio.TaskGroup() as tasks:
        store_task = tasks.create_task(store_info())
        tasks.create_task(hours())
        tasks.create_task(score())
        tasks.create_task(cover())
        tasks.create_task(hardware_check())
    if now := current():
        if gfn_index is not None:
            publish(now, gfn=gfn_index.has(now))
        return now
    return g


def reset_verdicts(conn: sqlite3.Connection, emulators: Emulators) -> None:
    """Forget automatic hardware verdicts, leaving manual overrides in place."""
    db.reset_verdicts(conn, emulators)


async def _update_wishlist_prices(conn: sqlite3.Connection, src: Sources) -> bool:
    wishlist = [g for g in db.all_games(conn, "wishlist") if g.steam_appid is not None]
    ids = [g.steam_appid for g in wishlist if g.steam_appid is not None]
    prices = await safe(src.prices, ids) if ids else None
    updates = []
    for old in wishlist:
        if prices and (price := prices.get(old.steam_appid)) and old.id is not None:
            now = db.get(conn, old.id)
            if now and now.list == "wishlist" and now.steam_appid == old.steam_appid:
                values = (price.price, price.discount_pct, price.released)
                if (now.price, now.discount_pct, now.released) != values:
                    now.price, now.discount_pct, now.released = values
                    updates.append((now, ["price", "discount_pct", "released"]))
    db.update_many(conn, updates)
    return bool(updates)


def _automatic_status(game: Game, meta: StoreMeta | None = None) -> str | None:
    kind = meta.kind if meta else game.store_kind
    if kind == "software":
        return "ignored"
    titles = (game.title, meta.name if meta else "")
    if kind == "online" or any("multiplayer" in title.casefold() for title in titles):
        return "online"
    return None


async def _update_meta(conn: sqlite3.Connection, games: list[Game], src: Sources) -> bool:
    games = [g for g in games if g.steam_appid is not None
             and (g.description is None or (g.auto_status and g.store_kind is None))]
    ids = [g.steam_appid for g in games if g.steam_appid is not None]
    meta = await safe(src.meta, ids) if ids else None
    if not meta:
        return False
    updates = []
    for g in games:
        now = db.get(conn, g.id) if g.id is not None else None
        if not now or now.steam_appid != g.steam_appid or now.description != g.description:
            continue
        m = meta.get(g.steam_appid) or StoreMeta("", None)
        now.description = now.description or m.description
        now.store_kind = m.kind
        if m.cover_url and now.cover_url == g.cover_url:
            now.cover_url = m.cover_url
        if m.name and (now.title == str(now.steam_appid) or now.hours_source == STEAM_DATASET_SOURCE):
            now.title = clean_title(m.name)
        names = ["title", "description", "cover_url", "store_kind"]
        if now.auto_status and (status := _automatic_status(now, m)):
            now.status, now.auto_status = status, False
            names += ["status", "auto_status"]
        updates.append((now, names))
    db.update_many(conn, updates)
    return bool(updates)


def _known_details(g: Game) -> bool:
    return g.requirements_checked_at is not None and g.title != str(g.steam_appid)


def _batch_details(conn: sqlite3.Connection, src: Sources, games: list[Game], tasks: asyncio.TaskGroup) -> Sources:
    """Share each GetItems page between games while other sources keep running."""
    ids = [g.steam_appid for g in games if g.steam_appid is not None
           and not _known_details(g) and g.id is not None
           and not any(db.retry_pending(conn, g.id, source, json.dumps([g.steam_appid]))
                       for source in ("store", "requirements"))]
    slots = asyncio.Semaphore(2)

    details = src.details
    assert details is not None

    async def fetch(page):
        async with slots:
            return await safe(details, page) or {}

    pages = {}
    for i in range(0, len(ids), steam.BATCH):
        page = ids[i:i + steam.BATCH]
        task = tasks.create_task(fetch(page))
        pages.update(dict.fromkeys(page, task))

    async def lookup(appid):
        if appid in pages and (info := (await pages[appid]).get(appid)):
            return info
        return await src.appdetails(appid)

    return replace(src, appdetails=lookup)


async def sync_all(conn: sqlite3.Connection, src: Sources, emulators: Emulators, progress: Progress,
                   *, prefetch: Callable[[list[str]], None] | None = None) -> None:
    started = time.monotonic()
    progress.ready = progress.elapsed = 0
    progress.metrics = {}
    src = _measured(src, progress.metrics)
    db_token = _sync_db.set(conn)
    token = _report.set(progress.metrics)
    progress.running, progress.done, progress.total = True, 0, 0
    progress.current, progress.stage = "", "Steam"
    async def update_prices():
        if await _update_wishlist_prices(conn, src):
            progress.revision += 1

    async def update_gfn():
        index = await safe(src.gfn)
        if index is None:
            return
        await imported_games.wait()
        updates = []
        for game in db.all_games(conn):
            available = index.has(game)
            if game.gfn != available:
                game.gfn = available
                updates.append((game, ["gfn"]))
        if updates:
            db.update_many(conn, updates)
            progress.revision += 1

    imported_games = asyncio.Event()
    try:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(update_gfn())
            imported = await sync_library(conn, src)
            progress.stage = "Steam metadata"
            tasks.create_task(update_prices())
            metadata_changed = await _update_meta(conn, db.all_games(conn), src)
            games = sorted(db.all_games(conn), key=lambda g: g.status != "backlog")
            imported_games.set()
            progress.total = len(games)
            progress.ready = time.monotonic() - started
            if skipped := db.dataset_hours_rejections(conn):
                log.info("Steam Games Dataset skipped: %s", skipped)
            progress.metrics["appdetails"].cached = sum(
                g.steam_appid is not None and _known_details(g) for g in games)
            for g in games:
                key = {"steam": "appdetails", "steam_reviews": "review_pct"}.get(g.score_source or "", g.score_source)
                if key and key in progress.metrics and key != "appdetails" and g.score_auto is not None:
                    progress.metrics[key].cached += 1
            progress.metrics["hltb"].cached = sum(
                g.hours_auto is not None and g.hours_source != "igdb" and g.hours_override is None for g in games)
            if imported or metadata_changed:
                progress.revision += 1
            if prefetch:
                prefetch([g.cover_url for g in games if g.cover_url])
            progress.stage = "Enrichment"
            if src.details:
                src = _batch_details(conn, src, games, tasks)
            durations = {}
            if src.igdb:
                progress.metrics["igdb"].cached = sum(
                    g.hours_source == "igdb" and g.hours_auto is not None and g.hours_override is None for g in games)
                ids = [g.steam_appid for g in games if g.steam_appid is not None
                       and g.hours is None and not g.hltb_url]
                for page in igdb.batches(ids):
                    lookup = tasks.create_task(safe(src.igdb, page))
                    durations.update(dict.fromkeys(page, lookup))
            bounded = _bounded_sources(src)
            emulator_locks = {platform: asyncio.Lock() for platform in emulators}
            seen = {g.cover_url for g in games if g.cover_url}

            def changed(game):
                progress.revision += 1
                if prefetch and game.cover_url and game.cover_url not in seen:
                    seen.add(game.cover_url)
                    prefetch([game.cover_url])

            async def one(game):
                if game.id is not None and (fresh := db.get(conn, game.id)):
                    await enrich(conn, fresh, bounded, None, emulators,
                                 durations=durations.get(fresh.steam_appid),
                                 changed=changed, emulator_locks=emulator_locks)
                progress.done += 1

            unknown_emulators = emulators.keys() - emu_verdicts(conn, emulators).keys()
            for game in games:
                context = src.hardware_context(game) if src.hardware and src.hardware_context else None
                needs_hw = src.hardware is not None and (
                    game.platform in unknown_emulators
                    or (game.platform == "PC" and game.steam_appid is not None
                        and game.hw_override is None and (
                            (context is not None and (game.hw_verdict is None or game.hw_context != context))
                            or (src.hardware_context is None and game.hw_verdict is None)
                        ))
                )
                needs_requirements = game.platform == "PC" and game.steam_appid is not None and game.requirements_checked_at is None
                if (game.auto_status or game.hours is None or game.score is None or not game.cover_url or needs_requirements
                        or game.title == str(game.steam_appid) or needs_hw):
                    tasks.create_task(one(game))
                else:
                    progress.done += 1
    finally:
        _sync_db.reset(db_token)
        _report.reset(token)
        progress.elapsed = time.monotonic() - started
        log.info("Sync ready=%.3fs elapsed=%.3fs sources=%s", progress.ready, progress.elapsed, progress.metrics)
        progress.running, progress.current, progress.stage = False, "", ""


async def relabel(conn: sqlite3.Connection, src: Sources) -> dict[str, int] | None:
    """Guess the status of every Steam library game again, dropping the user's choices. None: Steam is unavailable."""
    games = [g for g in db.all_games(conn, "backlog") if g.steam_appid is not None]
    meta = await safe(src.meta, [g.steam_appid for g in games])
    if not meta:
        return None
    for g in games:
        g.status = _automatic_status(g, meta.get(g.steam_appid)) or ("done" if g.looks_finished else "backlog")
        g.auto_status = g.hours is None and g.status == "backlog"  # the next sync may find the length
        db.update_fields(conn, g, ["status", "auto_status"])
    return dict(Counter(g.status for g in games))


async def link(conn: sqlite3.Connection, game_id: int, url: str, src: Sources) -> str | None:
    """Take hours or score from the page the user pasted and remember it. Returns an error for the user."""
    g = db.get(conn, game_id)
    assert g is not None
    if page := hltb.page_url(url):
        if not (m := await safe(src.hltb_page, page)):
            return NO_DATA
        g.hltb_url, g.hltb_name, g.hours_auto, g.hours_override = page, m.name, m.value, None
        g.hours_source = "hltb"
        db.update_fields(conn, g, ["hltb_url", "hltb_name", "hours_source", "hours_auto", "hours_override"])
    elif page := metacritic.page_url(url):
        if not (m := await safe(src.metacritic_page, page)):
            return NO_DATA
        g.score_url, g.score_name, g.score_source = page, m.name, "metacritic"
        g.score_auto, g.score_override = int(m.value), None
        if not (g.cover_url or "").startswith(steam.ASSETS):
            g.cover_url = await safe(src.fallback_cover, g.title, page)
        db.update_fields(conn, g, ["score_url", "score_name", "score_source", "score_auto", "score_override", "cover_url"])
    else:
        return BAD_LINK
    return None


async def refresh(conn: sqlite3.Connection, game_id: int, src: Sources, emulators: Emulators) -> Game:
    g = db.get(conn, game_id)
    assert g is not None
    if src.hardware is not None:
        g.hw_verdict = g.hw_reason = g.hw_context = None
        g = db.update_fields(conn, g, ["hw_verdict", "hw_reason", "hw_context"])
    if g.cover_url == "":
        g.cover_url = None
        g = db.update_fields(conn, g, ["cover_url"])
    await _update_meta(conn, [g], src)
    if g.platform in emulators and src.hardware is not None:
        db.set_setting(conn, f"emu:{g.platform}", None)
    g = (db.get(conn, game_id) or g)
    return await enrich(conn, g, src, await safe(src.gfn), emulators, force=True)
