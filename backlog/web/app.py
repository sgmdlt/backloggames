"""Thin FastAPI + HTMX shell over db, scoring and sync."""
import asyncio
from contextlib import asynccontextmanager
import math
import re
from collections import Counter
import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict, replace
from pathlib import Path
from typing import Annotated

import uvicorn
from fastapi import APIRouter, FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from backlog import db, sync
from backlog.catalog import Catalog, Kind, load_catalog, memory_suffix, name_without_memory
from backlog.compatibility import evaluate
from backlog.config import Config, load_config, with_saved
from backlog.models import Game, ListName, clean_title
from backlog.sources import error_text, hltb, igdb, machine, steam
from backlog.web.covers import THUMBNAIL, CoverCache, cover_key, original_media_type
from backlog.web.marking import MARKING_FIELDS, MarkingEdit, apply_marking
from backlog.scoring import DEFAULT_WEIGHTS, TAB_DEFAULTS, WEIGHT_LEVELS, availability, missing, sort_by_priority

log = logging.getLogger(__name__)
TEMPLATES = Jinja2Templates(directory=Path(__file__).parent / "templates")
STATIC = Path(__file__).parent / "static"


def asset(name: str) -> str:
    """A static file's URL that changes with the file, so browsers never keep an old copy."""
    return f"/static/{name}?v={int((STATIC / name).stat().st_mtime)}"


TEMPLATES.env.globals["asset"] = asset
STATUSES = ["backlog", "online", "done", "dropped", "ignored"]
GROUP_TITLES = {"unreleased": "Не вышло", "impossible": "Невозможно"}
AVAIL = {"native": "ПК", "gfn": "GFN", "emulation": "Эмулятор", "impossible": "Не пойдёт", "unknown": "?"}
COMPATIBILITY_LABELS = {"excellent": "Отлично", "runs": "Пойдёт", "no": "Не пойдёт", "unknown": "Неизвестно"}
# Game.score_source -> short label for the table, full name
SCORE_SOURCES = {"metacritic": ("MC", "Metacritic"), "steam": ("MC", "Metacritic (через Steam)"),
                 "opencritic": ("OC", "OpenCritic"), "steam_reviews": ("ST", "Отзывы Steam")}


def _bool(v: str) -> bool | None:
    return {"yes": True, "no": False}.get(v)


def _num(v: str, cast):
    return cast(v) if v.strip() else None


# Form field -> parser. Empty string clears the override.
PATCHABLE = {
    "hype": lambda v: v or None,
    "status": lambda v: v,
    "platform": lambda v: v,
    "hours_override": lambda v: _num(v.replace(",", "."), float),
    "score_override": lambda v: _num(v, int),
    "started_override": _bool,
    "hw_override": lambda v: v or None,
}


TOP_CATEGORY, TOP_N = "top-20", 20


KEYS = ["steam_api_key", "gemini_api_key", "anthropic_api_key", "opencritic_api_key", "twitch_client_id", "twitch_client_secret"]
PushCategory = Callable[[str, str, str, list[int]], Awaitable[None]]
FindFriend = Callable[[str, str | None], Awaitable[steam.Profile | str]]
ME = "me"


# Covers of search matches: one image file on HLTB or IGDB, nothing else is fetched for a form.
PICKED_COVER = re.compile(r"https://(?:howlongtobeat\.com/games/[\w-][\w.-]*"
                          r"|images\.igdb\.com/igdb/image/upload/t_\w+/\w+\.(?:jpg|png))")


def find_in_library(games: list[Game], title: str, platform: str, steam_appid: int | None,
                    hltb_url: str | None = None) -> Game | None:
    if steam_appid is not None and (same := next((g for g in games if g.steam_appid == steam_appid), None)):
        return same
    key = clean_title(title).casefold()
    return next((g for g in games if g.steam_appid is None and g.platform == platform
                 and (clean_title(g.title).casefold() == key or (hltb_url and g.hltb_url == hltb_url))), None)


def create_app(db_path: Path, cfg: Config, sources: sync.Sources | None = None,
               push_category: PushCategory = steam.push_category,
               detect: Callable[[], machine.Machine | None] = machine.detect,
               find_friend: FindFriend = steam.find_friend, *,
               account: str | None = None) -> FastAPI:
    # In server mode the outer Steam session selects a fixed library for this app.
    hosted = account is not None
    @asynccontextmanager
    async def lifespan(_app):
        try:
            resume_sync()
            yield
        finally:
            await stop_sync()
            if conn is not mine:
                conn.close()
            mine.close()

    app = FastAPI(lifespan=lifespan, openapi_url=None if hosted else "/openapi.json")
    local = APIRouter()
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    mine = db.connect(db_path, account or ME)
    profile: str = cfg.steam_id if hosted and cfg.steam_id else db.get_setting(mine, "profile", ME)
    conn = mine if hosted or profile == ME else db.connect(db_path, profile)
    progress = sync.Progress()
    covers = CoverCache(db_path.parent / "covers")
    tasks: set[asyncio.Task] = set()

    shared: list[sync.Sources] = [sources] if sources else []

    def conf() -> Config:
        if hosted:
            return cfg
        own = with_saved(cfg, db.get_setting(mine, "keys", {}))
        return own if profile == ME else replace(own, steam_id=profile)

    def people() -> dict[str, str]:
        """Profile -> name, for the switch."""
        if hosted:
            return {profile: profile}
        return {ME: "Моя библиотека"} | db.friends(mine)

    async def stop_sync() -> None:
        running = list(tasks)
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        await covers.stop()
        progress.running = False

    def forget_sources() -> None:
        if sources is None:
            shared.clear()

    async def switch(to: str) -> None:
        nonlocal conn, profile
        await stop_sync()
        if conn is not mine:
            conn.close()
        conn, profile = mine if to == ME else db.connect(db_path, to), to
        db.set_setting(mine, "profile", to)
        forget_sources()
        resume_sync()

    @app.middleware("http")
    async def refuse_stale_tab(request: Request, call_next):
        # A stale tab must not change the new profile.
        if request.headers.get("X-Profile", profile) != profile:
            return Response(status_code=409, headers={"HX-Refresh": "true"})
        return await call_next(request)

    def saved_machine() -> machine.Machine | None:
        m = db.get_setting(conn, "machine", None)
        return machine.Machine(**m) if m else None

    def fallback_context(g: Game, m: machine.Machine | None, catalog: Catalog) -> str | None:
        if (not m or not m.llm_fallback or g.platform != "PC" or not g.requirements_min
                or evaluate(m, g.requirements_min, g.requirements_recommended, catalog).verdict != "unknown"):
            return None
        return f"{catalog.version}|{catalog.revision}|{m!r}|{g.requirements_min}"

    def hardware_view(g: Game, m: machine.Machine | None, catalog: Catalog):
        if g.platform != "PC" or g.steam_appid is None:
            return g, None
        assessment = evaluate(m, g.requirements_min, g.requirements_recommended, catalog)
        context = fallback_context(g, m, catalog)
        if context is not None and g.hw_context == context:
            return g, assessment
        verdict = {"excellent": "runs", "runs": "runs", "no": "no"}.get(assessment.verdict)
        return replace(g, hw_verdict=verdict, hw_reason=None), assessment

    def src() -> sync.Sources:
        # One instance until settings change, sharing throttles and HLTB sessions.
        if not shared:
            m = saved_machine()
            result = sync.real_sources(conf(), machine.describe(m) if m and m.llm_fallback else None)
            if result.hardware:
                result.hardware_context = lambda g: fallback_context(g, m, load_catalog(cfg.hardware_catalog))
            shared.append(result)
        return shared[0]

    def on_done(task: asyncio.Task) -> None:
        tasks.discard(task)
        if not task.cancelled() and task.exception():
            log.error("sync failed", exc_info=task.exception())

    def weights(list_name: str, status: str = "backlog") -> dict[str, float]:
        # "weights:<list>" was shared by all tabs before each got its own.
        shared = db.get_setting(conn, f"weights:{list_name}", DEFAULT_WEIGHTS)
        saved = db.get_setting(conn, f"weights:{list_name}:{status}", shared | TAB_DEFAULTS.get(status, {}))
        # Any number could be saved before there were levels.
        return {k: min(WEIGHT_LEVELS, key=lambda level: abs(level - v)) for k, v in saved.items()}

    def table(request: Request, list_name: str, status: str = "backlog", nohype: bool = False) -> HTMLResponse:
        games = db.all_games(conn, list_name, status=status, nohype=nohype)  # type: ignore[arg-type]
        emu = sync.emu_verdicts(conn, cfg.emulators)
        w = weights(list_name, status)
        machine_settings, catalog = saved_machine(), load_catalog(cfg.hardware_catalog)
        views = [hardware_view(g, machine_settings, catalog) for g in games]
        hardware_labels = {
            g.id: COMPATIBILITY_LABELS[result.verdict]
            for g, result in views if result and not g.hw_override and not g.hw_reason
        }
        ranked = sort_by_priority([game for game, _ in views], w, emu)
        groups = {k: [r for r in ranked if r.group == k] for k in ("ranked", "unreleased", "impossible")}
        return TEMPLATES.TemplateResponse(request, "_table.html", {
            "list": list_name, "status": status, "nohype": nohype, "groups": groups,
            "group_titles": GROUP_TITLES, "avail": AVAIL, "score_sources": SCORE_SOURCES, "missing": missing, "weights": w,
            "statuses": STATUSES, "cover_key": cover_key, "thumbnail": THUMBNAIL, "hardware_labels": hardware_labels,
        })

    def panel(request: Request, g: Game, error: str | None = None, error_kind: str = "", recalc: bool = False,
              autorefresh: bool = False) -> HTMLResponse:
        g, assessment = hardware_view(g, saved_machine(), load_catalog(cfg.hardware_catalog))
        requirements_error = (g.id is not None and
                              (db.source_outcome(conn, g.id, "requirements") == "error"
                               or db.source_outcome(conn, g.id, "store") in {"missing", "error", "rate-limited"}))
        return TEMPLATES.TemplateResponse(request, "_panel.html", {
            "g": g, "score_sources": SCORE_SOURCES, "error": error, "error_kind": error_kind, "cover_key": cover_key, "thumbnail": THUMBNAIL, "statuses": STATUSES,
            "platforms": list(dict.fromkeys(["PC", *cfg.emulators, g.platform])), "emulators": cfg.emulators,
            "emu": sync.emu_verdicts(conn, cfg.emulators), "autorefresh": autorefresh, "compatibility": assessment, "compatibility_labels": COMPATIBILITY_LABELS, "requirements_error": requirements_error,
        }, headers={"HX-Trigger": "recalc"} if recalc else None)

    def table_from_form(request: Request, form, fallback_list: str) -> HTMLResponse:
        # View filters are prefixed f_ so they never collide with the game fields being edited.
        return table(request, form.get("f_list") or fallback_list, form.get("f_status") or "backlog",
                     form.get("f_nohype") == "1")

    @app.get("/")
    def root():
        if hosted:
            ready = db.get_setting(conn, "import_started", False) or saved_machine()
        else:
            ready = profile != ME or (conf().steam_id and saved_machine())
        return RedirectResponse("/backlog" if ready else "/settings")

    @app.get("/settings", response_class=HTMLResponse)
    def settings(request: Request, friend_error: str = ""):
        c = conf()
        return TEMPLATES.TemplateResponse(request, "settings.html", {
            "machine": saved_machine(), "steam_id": c.steam_id or "", "has_llm_key": bool(c.gemini_api_key or c.anthropic_api_key),
            "profile": profile, "people": people(), "me": ME, "hosted": hosted, "friend_error": friend_error,
            "saved": [k for k in KEYS if getattr(c, k)],
            "labelled": Counter(g.status for g in db.all_games(conn, "backlog") if g.steam_appid and g.status != "backlog"),
        })

    @local.post("/settings/igdb", response_class=HTMLResponse)
    async def check_igdb(request: Request):
        if profile != ME:
            raise HTTPException(403)
        form = await request.form()
        cfg = conf()
        client_id = str(form.get("twitch_client_id", "")).strip() or cfg.twitch_client_id
        secret = str(form.get("twitch_client_secret", "")).strip() or cfg.twitch_client_secret
        if not client_id or not secret:
            return "Укажите Twitch Client ID и Client Secret."
        try:
            await igdb.Client(client_id, secret).check()
        except Exception:
            return "Не удалось подключиться к IGDB. Проверьте ключи и доступность сервиса."
        return "IGDB доступен."

    @local.get("/settings/detect", response_class=HTMLResponse)
    def detect_machine(request: Request):
        m = detect()
        return TEMPLATES.TemplateResponse(request, "_machine.html", {"machine": m, "failed": m is None})

    @app.get("/settings/models/{kind}", response_class=HTMLResponse)
    def hardware_models(request: Request, kind: Kind, cpu: str = "", gpu: str = ""):
        query = cpu if kind == "cpu" else gpu
        models = load_catalog(cfg.hardware_catalog).search(kind, query[:100])
        return TEMPLATES.TemplateResponse(request, "_hardware_options.html", {"models": models, "kind": kind})

    @app.post("/settings", response_class=HTMLResponse)
    async def save_settings(request: Request, cpu: Annotated[str, Form()] = "", gpu: Annotated[str, Form()] = "",
                            ram_gb: Annotated[int | None, Form(ge=1)] = None, os: Annotated[str, Form()] = "",
                            vram_gb: Annotated[float | None, Form(gt=0)] = None,
                            llm_fallback: Annotated[bool, Form()] = False):
        form = await request.form()
        if form.get("profile", profile) != profile:
            return RedirectResponse("/settings", status_code=303)
        if vram_gb is not None and not math.isfinite(vram_gb):
            raise HTTPException(422, "Некорректный объём видеопамяти.")
        await stop_sync()
        db.set_setting(conn, "sync_pending", False)
        if not hosted and profile == ME:
            entered = {k: str(form.get(k, "")).strip() for k in ["steam_id", *KEYS]}
            db.set_setting(mine, "keys", db.get_setting(mine, "keys", {}) | {k: v for k, v in entered.items() if v})
        catalog = load_catalog(cfg.hardware_catalog)
        old = saved_machine()
        cpu, gpu = cpu.strip(), gpu.strip()
        memory = vram_gb or memory_suffix(gpu)
        cpu_model = catalog.get("cpu", cpu, old.cpu_id if old and old.cpu == cpu else None)
        gpu_query = f"{name_without_memory(gpu)} {memory:g} GB" if memory else gpu
        gpu_model = catalog.get("gpu", gpu_query)
        if vram_gb and memory_suffix(gpu) not in {None, vram_gb}:
            gpu = gpu_model.name if gpu_model else name_without_memory(gpu)
        new = machine.Machine(cpu, gpu, ram_gb or 0, os.strip(),
                              cpu_model.id if cpu_model else None, gpu_model.id if gpu_model else None,
                              memory, llm_fallback)
        db.set_setting(conn, "machine", asdict(new))
        if old and replace(old, llm_fallback=False) != replace(new, llm_fallback=False):
            sync.reset_verdicts(conn, cfg.emulators)
        forget_sources()
        if form.get("sync", "1") == "1":
            if hosted:
                db.set_setting(conn, "import_started", True)
            run_sync()
        return RedirectResponse("/backlog", status_code=303)

    if hosted:
        @app.post("/import")
        async def import_library():
            db.set_setting(conn, "import_started", True)
            run_sync()
            return RedirectResponse("/backlog", 303)

    @local.post("/profile")
    async def choose_profile(chosen: Annotated[str, Form(alias="profile")] = ME):
        if chosen in people():
            await switch(chosen)
        return RedirectResponse("/backlog", status_code=303)

    @local.post("/friends", response_class=HTMLResponse)
    async def add_friend(request: Request, friend: Annotated[str, Form()]):
        own = with_saved(cfg, db.get_setting(mine, "keys", {}))
        try:
            found = await find_friend(friend, own.steam_api_key)
        except Exception as e:
            log.warning("friend lookup failed: %s", error_text(e))
            found = "Steam не ответил, попробуйте позже"
        if isinstance(found, steam.Profile) and found.steam_id == own.steam_id:
            found = "Это ваш собственный профиль"
        if isinstance(found, str):
            return settings(request, friend_error=found)
        await switch(found.steam_id)
        db.set_setting(conn, "name", found.name)
        run_sync()
        return RedirectResponse("/backlog", status_code=303)

    @local.post("/friends/{steam_id}/delete")
    async def delete_friend(steam_id: str):
        if steam_id != ME and steam_id in people():
            if steam_id == profile:
                await switch(ME)
            db.delete_friend(mine, steam_id)
        return RedirectResponse("/settings", status_code=303)

    @app.get("/covers/pick")
    async def picked_cover(u: str = ""):
        """Cover of a search match, fetched by the server: HLTB refuses browsers on other sites."""
        downloaded = await covers.get(u, "original", src().cover) if PICKED_COVER.fullmatch(u) else None
        if downloaded is None:
            return Response(status_code=404)
        return FileResponse(downloaded, media_type=await asyncio.to_thread(original_media_type, downloaded),
                            headers={"Cache-Control": "public, max-age=604800"})

    @app.get("/covers/{game_id}")
    async def legacy_cover(game_id: int):
        g = db.get(conn, game_id)
        if not g or not g.cover_url:
            return Response(status_code=404)
        path = covers.path(cover_key(g.cover_url), "original")
        if not path.is_file():
            downloaded = await covers.get(g.cover_url, "original", src().cover)
            if downloaded is None:
                return Response(status_code=404)
            path = downloaded
        return FileResponse(path, media_type=await asyncio.to_thread(original_media_type, path),
                            headers={"Cache-Control": "public, max-age=604800"})

    @app.get("/covers/{game_id}/{variant}/{key}")
    async def cover(game_id: int, variant: str, key: str):
        if variant not in ("original", THUMBNAIL) or not re.fullmatch(r"[a-f0-9]{16}", key):
            return Response(status_code=404)
        if hosted:
            game = library_game(game_id)
            if not game.cover_url or cover_key(game.cover_url) != key:
                raise HTTPException(404)
        path = covers.path(key, variant)
        if not path.is_file():
            g = db.get(conn, game_id)
            if not g or not g.cover_url or cover_key(g.cover_url) != key:
                return Response(status_code=404)
            downloaded = await covers.get(g.cover_url, variant, src().cover)
            if downloaded is None:
                return Response(status_code=404, headers={"Cache-Control": "no-store"})
            path = downloaded
        cache = "public, max-age=31536000, immutable" if path == covers.path(key, variant) else "no-cache"
        media_type = "image/webp" if path.suffix == ".webp" else await asyncio.to_thread(original_media_type, path)
        return FileResponse(path, media_type=media_type, headers={"Cache-Control": cache})

    @app.get("/{list_name}", response_class=HTMLResponse)
    def page(request: Request, list_name: ListName, status: str = "backlog", nohype: int = 0):
        inner = bytes(table(request, list_name, status, bool(nohype)).body).decode()
        return TEMPLATES.TemplateResponse(request, "page.html", {
            "list": list_name, "status": status, "nohype": nohype, "table": inner,
            "weights": weights(list_name, status), "levels": list(WEIGHT_LEVELS.items()), "statuses": STATUSES, "progress": progress, "avail": AVAIL,
            "profile": profile, "people": people(), "me": ME, "hosted": hosted,
            "platforms": ["PC", *cfg.emulators],
        })

    @app.get("/{list_name}/table", response_class=HTMLResponse)
    def table_fragment(request: Request, list_name: ListName, status: str = "backlog", nohype: int = 0):
        return table(request, list_name, status, bool(nohype))

    def library_game(game_id: int) -> Game:
        g = db.get(conn, game_id)
        if g is None:
            raise HTTPException(404)
        return g

    def check_marking_profile(request: Request) -> None:
        if request.headers.get("X-Profile") != profile:
            raise HTTPException(409, "Текущий профиль изменился. Откройте список заново.")

    @app.get("/games/search", response_class=HTMLResponse)
    async def search_games(request: Request, q: str = ""):
        rows, query = [], clean_title(q).strip()
        if len(query) < 2:
            state = "short"
        else:
            found = None
            # HLTB needs no key and links the exact page; IGDB covers for it when keys exist.
            for search in (src().hltb_candidates, src().igdb_search):
                if search is None:
                    continue
                try:
                    found = await search(query)
                    break
                except Exception as e:
                    log.warning("add-game search failed: %s", error_text(e))
            if found is None:
                state = "error"
            else:
                games = db.all_games(conn)
                rows = [(c, find_in_library(games, c.title, c.platform, c.steam_appid, c.hltb_url) is not None)
                        for c in found]
                state = "hits" if rows else "empty"
        return TEMPLATES.TemplateResponse(request, "_add_results.html", {
            "state": state, "q": query, "rows": rows, "known": ["PC", *cfg.emulators]})

    @app.get("/games/{game_id}/marking")
    async def marking_card(request: Request, game_id: int):
        check_marking_profile(request)
        g = library_game(game_id)
        cover = f"/covers/{g.id}/original/{cover_key(g.cover_url)}" if g.cover_url else None
        automatic = replace(g, started_override=None, hw_override=None)
        automatic, _ = hardware_view(automatic, saved_machine(), load_catalog(cfg.hardware_catalog))
        emulators = sync.emu_verdicts(conn, cfg.emulators)
        return {
            "title": g.title, "platform": g.platform, "description": g.description, "cover": cover,
            "values": {name: getattr(g, name) for name in MARKING_FIELDS},
            "automatic": {
                "hours_override": g.hours_auto, "score_override": g.score_auto,
                "started_override": automatic.started,
                "hw_override": AVAIL[availability(automatic, emulators)],
            },
        }

    @app.post("/games/marking")
    async def save_marking(request: Request, edits: list[MarkingEdit]):
        check_marking_profile(request)
        apply_marking(conn, edits)
        return {"saved": len(edits)}

    @app.get("/games/{game_id}/panel", response_class=HTMLResponse)
    def game_panel(request: Request, game_id: int):
        g = library_game(game_id)
        return panel(request, g)

    @app.post("/games/{game_id}/link", response_class=HTMLResponse)
    async def link_game(request: Request, game_id: int, url: Annotated[str, Form()], kind: Annotated[str, Form()] = ""):
        library_game(game_id)
        error = await sync.link(conn, game_id, url, src())
        g = library_game(game_id)
        return panel(request, g, error, kind if error else "", recalc=not error)

    @app.patch("/games/{game_id}")
    async def patch_game(request: Request, game_id: int, show_panel: bool = False):
        """Save silently: re-sorting on every edit moves the row away while you fill it in."""
        form = await request.form()
        g = db.get(conn, game_id)
        if g is None:
            return Response(status_code=404)
        updated = []
        for field, parse in PATCHABLE.items():
            if field in form:
                setattr(g, field, parse(str(form[field])))
                updated.append(field)
        if "status" in form:
            g.auto_status = False
            updated.append("auto_status")
        if updated:
            db.update_many(conn, [(g, updated)])
        if show_panel:
            return panel(request, g, recalc=True)
        return Response(status_code=204)

    @app.delete("/games/{game_id}", response_class=HTMLResponse)
    async def delete_game(request: Request, game_id: int):
        g = db.get(conn, game_id)
        db.delete(conn, game_id)
        return table_from_form(request, request.query_params, g.list if g else "backlog")

    @app.post("/games", response_class=HTMLResponse)
    async def add_game(request: Request, title: Annotated[str, Form()], f_list: Annotated[str, Form()],
                       platform: Annotated[str, Form()] = "PC", steam_appid: Annotated[str, Form()] = "",
                       cover_url: Annotated[str, Form()] = "", hltb_url: Annotated[str, Form()] = ""):
        appid = int(steam_appid) if steam_appid.isdigit() and int(steam_appid) > 0 else None
        link = hltb.page_url(hltb_url) if hltb_url else None
        if appid is None and link and platform == "PC" and (lookup := src().hltb_steam_appid):
            appid = await sync.safe(lookup, link)
        if existing := find_in_library(db.all_games(conn), title, platform, appid, link):
            return panel(request, existing)
        # The shared catalog takes a Steam game's name from Steam, never from a form.
        g = db.save(conn, Game(str(appid) if appid else title.strip(), list=f_list, platform=platform, steam_appid=appid,  # type: ignore[arg-type]
                               hltb_url=link, cover_url=cover_url if PICKED_COVER.fullmatch(cover_url) else None))
        return panel(request, g, recalc=True, autorefresh=True)

    @app.post("/games/{game_id}/to-backlog", response_class=HTMLResponse)
    async def to_backlog(request: Request, game_id: int):
        g = library_game(game_id)
        g.list = "backlog"
        db.save(conn, g)
        return table_from_form(request, await request.form(), "wishlist")

    @app.post("/games/{game_id}/refresh", response_class=HTMLResponse)
    async def refresh(request: Request, game_id: int):
        library_game(game_id)
        g = await sync.refresh(conn, game_id, src(), cfg.emulators)
        return panel(request, g, recalc=True)

    @app.post("/weights/{list_name}", response_class=HTMLResponse)
    async def set_weights(request: Request, list_name: str):
        form = await request.form()
        status = form.get("f_status") or "backlog"
        db.set_setting(conn, f"weights:{list_name}:{status}", {k: float(str(form[k])) for k in DEFAULT_WEIGHTS if k in form})
        return table_from_form(request, form, list_name)

    @local.post("/wishlist/steam-top", response_class=HTMLResponse)
    async def push_top(token: Annotated[str, Form()]):
        games = [g for g in db.all_games(conn, "wishlist") if g.status == "backlog"]
        m, catalog = saved_machine(), load_catalog(cfg.hardware_catalog)
        ranked = sort_by_priority([hardware_view(g, m, catalog)[0] for g in games],
                                  weights("wishlist"), sync.emu_verdicts(conn, cfg.emulators))
        top = [r.game.steam_appid for r in ranked if r.group == "ranked" and r.game.steam_appid][:TOP_N]
        try:
            await push_category(token.strip(), conf().steam_id or "", TOP_CATEGORY, top)  # type: ignore[arg-type]
        except Exception as e:
            return HTMLResponse(f'<span class="muted">Ошибка: {error_text(e)}</span>')
        return HTMLResponse(f'<span class="muted">В категории «{TOP_CATEGORY}» теперь {len(top)} игр</span>')

    def status_fragment(request: Request, seen: int | None = None) -> HTMLResponse:
        snapshot = replace(progress)
        resp = TEMPLATES.TemplateResponse(request, "_sync.html", {"progress": snapshot})
        if seen is not None and seen != snapshot.revision:
            resp.headers["HX-Trigger-After-Swap"] = "recalc"
        return resp

    @app.post("/relabel", response_class=HTMLResponse)
    async def relabel():
        counts = await sync.relabel(conn, src())
        if counts is None:
            return HTMLResponse("Steam не ответил, статусы не изменились. Попробуйте позже.")
        return HTMLResponse("Готово. " + ", ".join(f"{s}: {counts[s]}" for s in STATUSES if s in counts))

    def resume_sync() -> None:
        if db.get_setting(conn, "sync_pending", False):
            run_sync()

    async def synchronize(connection, sources_for_run):
        await sync.sync_all(
            connection, sources_for_run, cfg.emulators, progress,
            prefetch=lambda urls: covers.prefetch(urls, sources_for_run.cover),
        )
        db.set_setting(connection, "sync_pending", False)

    def run_sync() -> None:
        if not progress.running:
            sources_for_run = src()
            db.set_setting(conn, "sync_pending", True)
            progress.running = True
            task = asyncio.create_task(synchronize(conn, sources_for_run))
            tasks.add(task)
            task.add_done_callback(on_done)

    @app.post("/sync", response_class=HTMLResponse)
    async def start_sync(request: Request):
        run_sync()
        return status_fragment(request)

    @app.get("/sync/status", response_class=HTMLResponse)
    def sync_status(request: Request, poll: int = 0, seen: int = -1):
        return status_fragment(request, seen if poll else None)

    if not hosted:
        app.include_router(local)
    return app


def run() -> None:
    uvicorn.run(create_app(Path("backlog.db"), load_config()), host="127.0.0.1", port=8000)
