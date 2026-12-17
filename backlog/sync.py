"""Imperative shell: pull external data into the store. Never deletes games."""
import asyncio
import logging
import sqlite3
import time
from collections import Counter, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import anthropic
from google import genai
from google.genai import types

from backlog import db
from backlog.config import Config
from backlog.models import Game, clean_title
from backlog.sources import Match, error_text, gfn, hardware, hltb, metacritic, opencritic, steam
from backlog.sources.gfn import GfnIndex
from backlog.sources.hardware import Verdict
from backlog.sources.steam import OwnedGame, PriceInfo, StoreInfo, StoreMeta

log = logging.getLogger(__name__)
DELAY_S = 0.5  # between requests to one site
HLTB_DELAY_S = 1.5  # answers 429 at 0.5: one search makes up to four requests
STORE_LIMIT, STORE_WINDOW_S = 180, 300  # the Steam store refuses more than ~200 requests in 5 minutes
CONCURRENCY = 24  # games enriched at once; requests to one site are still spaced by its gate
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


@dataclass
class Progress:
    done: int = 0
    total: int = 0
    current: str = ""
    running: bool = False


def _gate(delay: float = DELAY_S, limit: int | None = None, window: float = 0) -> Callable[[], Awaitable[None]]:
    """Let callers through one at a time, `delay` apart and at most `limit` per `window` seconds.
    Functions hitting one host share a gate."""
    lock = asyncio.Lock()
    passed: deque[float] = deque([float("-inf")], maxlen=limit or 1)

    async def wait() -> None:
        async with lock:
            ready = passed[-1] + delay
            if len(passed) == limit:
                ready = max(ready, passed[0] + window)
            pause = ready - time.monotonic()
            if pause > 0:
                await asyncio.sleep(pause)
            passed.append(time.monotonic())
    return wait


def _throttled(fn: Callable[..., Awaitable[Any]], delay: float = DELAY_S,
               gate: Callable[[], Awaitable[None]] | None = None) -> Callable[..., Awaitable[Any]]:
    """Space call starts to one host by `delay`, even when many games are enriched concurrently."""
    wait = gate or _gate(delay)

    async def wrapper(*args):
        await wait()
        return await fn(*args)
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

    hltb_gate, mc_gate, oc_gate = _gate(HLTB_DELAY_S), _gate(), _gate()
    mc_find, mc_cover = _throttled(metacritic.find_page, gate=mc_gate), _throttled(metacritic.fetch_cover, gate=mc_gate)

    async def find_oc_cover(title: str):
        return await opencritic.find_cover(title, cfg.opencritic_api_key or "")
    oc_cover = _throttled(find_oc_cover, gate=oc_gate)

    async def fallback_cover(title: str, score_url: str | None) -> str:
        page = score_url or await safe(mc_find, title)
        cover = await safe(mc_cover, page) if page else None
        if not cover and cfg.opencritic_api_key:
            cover = await safe(oc_cover, title)
        return cover or ""

    hw: Callable[[str], Awaitable[Verdict]] | None = None
    if machine and cfg.gemini_api_key:
        gemini = genai.Client(api_key=cfg.gemini_api_key, http_options=types.HttpOptions(api_version="v1beta"))

        async def check(req: str):
            return await hardware.check_gemini(req, machine, gemini)
        hw = _throttled(check, GEMINI_DELAY_S)
    elif machine and cfg.anthropic_api_key:
        claude = anthropic.AsyncAnthropic(api_key=cfg.anthropic_api_key)

        async def check_claude(req: str):
            return await hardware.check_claude(req, machine, claude)
        hw = check_claude

    return Sources(
        owned=owned, wishlist=wishlist,
        appdetails=_throttled(steam.fetch_appdetails, gate=_gate(limit=STORE_LIMIT, window=STORE_WINDOW_S)), review_pct=_throttled(steam.fetch_review_pct),
        hltb=_throttled(hltb_client.search, gate=hltb_gate), metacritic=_throttled(metacritic.search, gate=mc_gate),
        opencritic=_throttled(oc, gate=oc_gate) if cfg.opencritic_api_key else None,
        gfn=gfn.fetch_gfn, hardware=hw, prices=steam.fetch_prices, meta=steam.fetch_meta,
        cover=steam.fetch_cover, fallback_cover=fallback_cover,
        hltb_page=_throttled(hltb.fetch_page, gate=hltb_gate),
        metacritic_page=_throttled(metacritic.fetch_page, gate=mc_gate),
    )


async def safe(fn: Callable[..., Awaitable[Any]], *args) -> Any:
    try:
        return await fn(*args)
    except Exception as e:  # one failing site must not abort the whole sync
        log.warning("%s%r failed: %s", getattr(fn, "__name__", fn), args, error_text(e))
        return None


# Columns enrich() owns. Everything else belongs to the user and is never written by enrich,
# so UI edits made while a sync is running survive.
AUTO_FIELDS = ["title", "hours_auto", "hltb_name", "score_auto", "score_source", "score_name",
               "released", "price", "discount_pct", "gfn", "hw_verdict", "hw_reason", "cover_url"]


def _apply_store(g: Game, info: StoreInfo) -> None:
    g.released, g.price, g.discount_pct = info.released, info.price, info.discount_pct
    if g.title == str(g.steam_appid):  # placeholder left by a failed appdetails call
        g.title = info.name
    if g.score_auto is None and info.metacritic and not g.score_url:
        g.score_auto, g.score_source, g.score_name = info.metacritic, "steam", info.name


async def sync_library(conn: sqlite3.Connection, src: Sources) -> None:
    manual = {clean_title(g.title).casefold(): g for g in db.all_games(conn)
              if g.steam_appid is None and g.platform == "PC"}
    for o in await safe(src.owned) or []:
        g = db.by_appid(conn, o.appid) or manual.pop(clean_title(o.name).casefold(), None) or Game(clean_title(o.name), auto_status=True)
        g.steam_appid, g.list, g.playtime_min = o.appid, "backlog", o.playtime_min
        db.save(conn, g)
    for appid in await safe(src.wishlist) or []:
        if db.by_appid(conn, appid):
            continue
        # The name, price and release state come from the batch requests that follow.
        db.save(conn, Game(str(appid), list="wishlist", steam_appid=appid))


def emu_verdicts(conn: sqlite3.Connection, emulators: Emulators) -> dict[str, str]:
    return {p: v for p in emulators if (v := db.get_setting(conn, f"emu:{p}", None))}


async def enrich(conn: sqlite3.Connection, g: Game, src: Sources, gfn_index: GfnIndex,
                 emulators: Emulators) -> Game:
    title = clean_title(g.title)
    needs_store = g.steam_appid is not None and (
        g.score is None or g.title == str(g.steam_appid)
        or (src.hardware is not None and g.platform == "PC" and g.hw_verdict is None and g.hw_override is None))
    info = await safe(src.appdetails, g.steam_appid) if needs_store else None
    if info:
        _apply_store(g, info)

    if g.hours is None:
        m = await (safe(src.hltb_page, g.hltb_url) if g.hltb_url else safe(src.hltb, title, g.steam_appid))
        if m:
            g.hours_auto, g.hltb_name = m.value, m.name

    if g.score is None and g.score_url:  # linked by hand: never guess from another source
        if m := await safe(src.metacritic_page, g.score_url):
            g.score_auto, g.score_source, g.score_name = int(m.value), "metacritic", m.name
    elif g.score is None:
        for name, fn in (("metacritic", src.metacritic), ("opencritic", src.opencritic)):
            if fn and (m := await safe(fn, title)):
                g.score_auto, g.score_source, g.score_name = int(m.value), name, m.name
                break
    if g.score is None and not g.score_url and g.steam_appid and (pct := await safe(src.review_pct, g.steam_appid)):
        g.score_auto, g.score_source = pct, "steam_reviews"

    if g.cover_url is None and (g.steam_appid is None or g.description is not None):
        g.cover_url = await safe(src.fallback_cover, title, g.score_url)

    g.gfn = gfn_index.has(g)

    if src.hardware is None:
        pass
    elif g.platform == "PC":
        if g.hw_verdict is None and info and info.requirements_min:
            if v := await safe(src.hardware, info.requirements_min):
                g.hw_verdict, g.hw_reason = v.verdict, v.reason
    elif g.platform in emulators and db.get_setting(conn, f"emu:{g.platform}", None) is None:
        if v := await safe(src.hardware, emulators[g.platform]["requirements"]):
            db.set_setting(conn, f"emu:{g.platform}", v.verdict)

    # The searches above take a while. Meanwhile the user may have deleted the game or linked the right page.
    now = db.get(conn, g.id) if g.id is not None else None
    if now is None:
        return g
    linked = (["hours_auto", "hltb_name"] if now.hltb_url != g.hltb_url else []) + (
        ["score_auto", "score_source", "score_name", "cover_url"] if now.score_url != g.score_url else [])
    g = db.update_fields(conn, g, [f for f in AUTO_FIELDS if f not in linked])
    if g.hours is not None:
        _guess_status(conn, g.id, "done" if g.looks_finished else "backlog")
    return g


def reset_verdicts(conn: sqlite3.Connection, emulators: Emulators) -> None:
    """Forget automatic hardware verdicts, e.g. after the machine changed. Manual overrides stay."""
    for g in db.all_games(conn):
        g.hw_verdict = g.hw_reason = None
        db.update_fields(conn, g, ["hw_verdict", "hw_reason"])
    for platform in emulators:
        db.set_setting(conn, f"emu:{platform}", None)


async def _update_wishlist_prices(conn: sqlite3.Connection, src: Sources) -> None:
    wishlist = [g for g in db.all_games(conn, "wishlist") if g.steam_appid is not None]
    prices = await safe(src.prices, [g.steam_appid for g in wishlist]) or {}
    for g in wishlist:
        if p := prices.get(g.steam_appid):  # type: ignore[arg-type]
            g.price, g.discount_pct, g.released = p.price, p.discount_pct, p.released
            db.update_fields(conn, g, ["price", "discount_pct", "released"])


KIND_STATUS = {"online": "online", "software": "ignored"}


def _guess_status(conn: sqlite3.Connection, game_id: int | None, status: str) -> None:
    """Only for a new game the user has not sorted yet, and only once."""
    g = db.get(conn, game_id) if game_id is not None else None
    if g and g.auto_status:
        g.status, g.auto_status = status, False
        db.update_fields(conn, g, ["status", "auto_status"])


async def _update_meta(conn: sqlite3.Connection, games: list[Game], src: Sources) -> None:
    games = [g for g in games if g.steam_appid is not None and g.description is None]
    meta = await safe(src.meta, [g.steam_appid for g in games]) if games else None
    if not meta:  # request failed: try again next time
        return
    for g in games:
        m = meta.get(g.steam_appid) or StoreMeta("", None)  # delisted games are not returned
        g.description, g.cover_url = m.description, m.cover_url
        if g.title == str(g.steam_appid) and m.name:
            g.title = clean_title(m.name)
        db.update_fields(conn, g, ["title", "description", "cover_url"])
        if m.kind != "game":
            _guess_status(conn, g.id, KIND_STATUS[m.kind])


async def sync_all(conn: sqlite3.Connection, src: Sources, emulators: Emulators, progress: Progress) -> None:
    progress.running, progress.done, progress.current = True, 0, "Steam library"
    try:
        await sync_library(conn, src)
        gfn_index = await safe(src.gfn) or GfnIndex(set(), set())
        await _update_wishlist_prices(conn, src)
        await _update_meta(conn, db.all_games(conn), src)
        # Every status, as dropped games are candidates to finish later, but the ones to play come first.
        games = sorted(db.all_games(conn), key=lambda g: g.status != "backlog")
        progress.total = len(games)
        limit = asyncio.Semaphore(CONCURRENCY)

        async def one(g: Game) -> None:
            async with limit:
                progress.current = g.title
                # Re-read: a sync runs for minutes and the user may have edited or deleted the game since.
                if g.id is not None and (fresh := db.get(conn, g.id)):
                    await enrich(conn, fresh, src, gfn_index, emulators)
                progress.done += 1
        await asyncio.gather(*(one(g) for g in games))
    finally:
        progress.running, progress.current = False, ""


async def relabel(conn: sqlite3.Connection, src: Sources) -> dict[str, int] | None:
    """Guess the status of every Steam library game again, dropping the user's choices. None: Steam is unavailable."""
    games = [g for g in db.all_games(conn, "backlog") if g.steam_appid is not None]
    meta = await safe(src.meta, [g.steam_appid for g in games])
    if not meta:
        return None
    for g in games:
        m = meta.get(g.steam_appid)
        g.status = KIND_STATUS.get(m.kind if m else "game") or ("done" if g.looks_finished else "backlog")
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
        db.update_fields(conn, g, ["hltb_url", "hltb_name", "hours_auto", "hours_override"])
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
    g.hours_auto = g.hltb_name = g.score_auto = g.score_source = g.score_name = None
    g.gfn = None
    if src.hardware is not None:
        g.hw_verdict = g.hw_reason = None
    g.cover_url = g.cover_url or None
    g = db.update_fields(conn, g, AUTO_FIELDS)
    await _update_meta(conn, [g], src)
    if g.platform in emulators and src.hardware is not None:
        db.set_setting(conn, f"emu:{g.platform}", None)
    return await enrich(conn, g, src, await safe(src.gfn) or GfnIndex(set(), set()), emulators)
