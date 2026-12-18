"""Thin FastAPI + HTMX shell over db, scoring and sync."""
import asyncio
import hashlib
from collections import Counter
import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict, replace
from pathlib import Path
from typing import Annotated

import uvicorn
from fastapi import FastAPI, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from backlog import db, sync
from backlog.config import Config, load_config, with_saved
from backlog.models import Game, ListName
from backlog.sources import error_text, machine, steam
from backlog.scoring import DEFAULT_WEIGHTS, TAB_DEFAULTS, WEIGHT_LEVELS, missing, sort_by_priority

log = logging.getLogger(__name__)
TEMPLATES = Jinja2Templates(directory=Path(__file__).parent / "templates")
STATUSES = ["backlog", "online", "done", "dropped", "ignored"]
GROUP_TITLES = {"unreleased": "Не вышло", "impossible": "Невозможно"}
AVAIL = {"native": "ПК", "gfn": "GFN", "emulation": "Эмулятор", "impossible": "Не пойдёт", "unknown": "?"}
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


def cover_key(url: str) -> str:
    """Names the cached file; also busts the browser cache when the cover changes."""
    return hashlib.sha1(url.encode()).hexdigest()[:16]


KEYS = ["steam_api_key", "gemini_api_key", "anthropic_api_key", "opencritic_api_key"]
PushCategory = Callable[[str, str, str, list[int]], Awaitable[None]]
FindFriend = Callable[[str, str | None], Awaitable[steam.Profile | str]]
ME = "me"


def create_app(db_path: Path, cfg: Config, sources: sync.Sources | None = None,
               push_category: PushCategory = steam.push_category,
               detect: Callable[[], machine.Machine | None] = machine.detect,
               find_friend: FindFriend = steam.find_friend) -> FastAPI:
    app = FastAPI()
    mine = db.connect(db_path)  # also holds the keys and the choice of profile
    friends = db_path.parent / "profiles"  # one database per friend, named by Steam ID
    friends.mkdir(exist_ok=True)
    profile: str = db.get_setting(mine, "profile", ME)
    conn = mine if profile == ME else db.connect(friends / f"{profile}.db")
    progress = sync.Progress()
    covers = db_path.parent / "covers"
    covers.mkdir(exist_ok=True)
    tasks: set[asyncio.Task] = set()

    shared: list[sync.Sources] = [sources] if sources else []

    def conf() -> Config:
        own = with_saved(cfg, db.get_setting(mine, "keys", {}))
        return own if profile == ME else replace(own, steam_id=profile)

    def people() -> dict[str, str]:
        """Profile -> name, for the switch."""
        return {ME: "Моя библиотека"} | {f.stem: friend_name(f) for f in sorted(friends.glob("*.db"))}

    def friend_name(path: Path) -> str:
        c = db.connect(path)
        try:
            return db.get_setting(c, "name", path.stem)
        finally:
            c.close()

    async def stop_sync() -> None:
        running = list(tasks)
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        progress.running = False

    def forget_sources() -> None:
        if sources is None:
            shared.clear()

    async def switch(to: str) -> None:
        nonlocal conn, profile
        await stop_sync()
        if conn is not mine:
            conn.close()
        conn, profile = mine if to == ME else db.connect(friends / f"{to}.db"), to
        db.set_setting(mine, "profile", to)
        forget_sources()

    @app.middleware("http")
    async def refuse_stale_tab(request: Request, call_next):
        # Game ids repeat between profiles, so a tab opened before the switch would edit someone else's game.
        if request.headers.get("X-Profile", profile) != profile:
            return Response(status_code=409, headers={"HX-Refresh": "true"})
        return await call_next(request)

    def saved_machine() -> machine.Machine | None:
        m = db.get_setting(conn, "machine", None)
        return machine.Machine(**m) if m else None

    def src() -> sync.Sources:
        # One instance until the settings change: shared throttles and HLTB session.
        if not shared:
            m = saved_machine()
            shared.append(sync.real_sources(conf(), machine.describe(m) if m else None))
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
        games = [g for g in db.all_games(conn, list_name) if g.status == status]  # type: ignore[arg-type]
        if nohype:
            games = [g for g in games if g.hype is None]
        emu = sync.emu_verdicts(conn, cfg.emulators)
        w = weights(list_name, status)
        ranked = sort_by_priority(games, w, emu)
        groups = {k: [r for r in ranked if r.group == k] for k in ("ranked", "unreleased", "impossible")}
        return TEMPLATES.TemplateResponse(request, "_table.html", {
            "list": list_name, "status": status, "nohype": nohype, "groups": groups,
            "group_titles": GROUP_TITLES, "avail": AVAIL, "score_sources": SCORE_SOURCES, "missing": missing, "weights": w,
            "statuses": STATUSES, "cover_key": cover_key,
        })

    def panel(request: Request, g: Game, error: str | None = None, error_kind: str = "", recalc: bool = False) -> HTMLResponse:
        return TEMPLATES.TemplateResponse(request, "_panel.html", {
            "g": g, "score_sources": SCORE_SOURCES, "error": error, "error_kind": error_kind, "cover_key": cover_key, "statuses": STATUSES,
            "platforms": ["PC", *cfg.emulators], "emulators": cfg.emulators, "emu": sync.emu_verdicts(conn, cfg.emulators),
        }, headers={"HX-Trigger": "recalc"} if recalc else None)

    def table_from_form(request: Request, form, fallback_list: str) -> HTMLResponse:
        # View filters are prefixed f_ so they never collide with the game fields being edited.
        return table(request, form.get("f_list") or fallback_list, form.get("f_status") or "backlog",
                     form.get("f_nohype") == "1")

    @app.get("/")
    def root():
        return RedirectResponse("/backlog" if profile != ME or (conf().steam_id and saved_machine()) else "/settings")

    @app.get("/settings", response_class=HTMLResponse)
    def settings(request: Request, friend_error: str = ""):
        c = conf()
        return TEMPLATES.TemplateResponse(request, "settings.html", {
            "machine": saved_machine(), "steam_id": c.steam_id or "",
            "profile": profile, "people": people(), "me": ME, "friend_error": friend_error,
            "saved": [k for k in KEYS if getattr(c, k)],
            "labelled": Counter(g.status for g in db.all_games(conn, "backlog") if g.steam_appid and g.status != "backlog"),
        })

    @app.get("/settings/detect", response_class=HTMLResponse)
    def detect_machine(request: Request):
        m = detect()
        return TEMPLATES.TemplateResponse(request, "_machine.html", {"machine": m, "failed": m is None})

    @app.post("/settings", response_class=HTMLResponse)
    async def save_settings(request: Request, cpu: Annotated[str, Form()], gpu: Annotated[str, Form()],
                            ram_gb: Annotated[int, Form()], os: Annotated[str, Form()]):
        form = await request.form()
        if form.get("profile", profile) != profile:  # the tab was opened before the switch
            return RedirectResponse("/settings", status_code=303)
        await stop_sync()  # it uses the old keys and machine, so start over
        if profile == ME:
            entered = {k: str(form.get(k, "")).strip() for k in ["steam_id", *KEYS]}
            db.set_setting(mine, "keys", db.get_setting(mine, "keys", {}) | {k: v for k, v in entered.items() if v})
        old, new = saved_machine(), machine.Machine(cpu.strip(), gpu.strip(), ram_gb, os.strip())
        db.set_setting(conn, "machine", asdict(new))
        if old and old != new:
            sync.reset_verdicts(conn, cfg.emulators)
        forget_sources()
        run_sync()
        return RedirectResponse("/backlog", status_code=303)

    @app.post("/profile")
    async def choose_profile(chosen: Annotated[str, Form(alias="profile")] = ME):
        if chosen in people():
            await switch(chosen)
        return RedirectResponse("/backlog", status_code=303)

    @app.post("/friends", response_class=HTMLResponse)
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

    @app.post("/friends/{steam_id}/delete")
    async def delete_friend(steam_id: str):
        if steam_id != ME and steam_id in people():
            if steam_id == profile:
                await switch(ME)
            (friends / f"{steam_id}.db").unlink()
        return RedirectResponse("/settings", status_code=303)

    @app.get("/covers/{game_id}")
    async def cover(game_id: int):
        g = db.get(conn, game_id)
        if not g or not g.cover_url:
            return Response(status_code=404)
        path = covers / f"{cover_key(g.cover_url)}.jpg"
        if not path.exists():
            data = await sync.safe(src().cover, g.cover_url)
            if not data:
                return Response(status_code=404)
            path.write_bytes(data)
        return FileResponse(path, headers={"Cache-Control": "public, max-age=604800"})

    @app.get("/{list_name}", response_class=HTMLResponse)
    def page(request: Request, list_name: ListName, status: str = "backlog", nohype: int = 0):
        inner = bytes(table(request, list_name, status, bool(nohype)).body).decode()
        return TEMPLATES.TemplateResponse(request, "page.html", {
            "list": list_name, "status": status, "nohype": nohype, "table": inner,
            "weights": weights(list_name, status), "levels": list(WEIGHT_LEVELS.items()), "statuses": STATUSES, "progress": progress, "avail": AVAIL,
            "profile": profile, "people": people(), "me": ME,
            "platforms": ["PC", *cfg.emulators],
        })

    @app.get("/{list_name}/table", response_class=HTMLResponse)
    def table_fragment(request: Request, list_name: ListName, status: str = "backlog", nohype: int = 0):
        return table(request, list_name, status, bool(nohype))

    @app.get("/games/{game_id}/panel", response_class=HTMLResponse)
    def game_panel(request: Request, game_id: int):
        g = db.get(conn, game_id)
        assert g is not None
        return panel(request, g)

    @app.post("/games/{game_id}/link", response_class=HTMLResponse)
    async def link_game(request: Request, game_id: int, url: Annotated[str, Form()], kind: Annotated[str, Form()] = ""):
        error = await sync.link(conn, game_id, url, src())
        g = db.get(conn, game_id)
        assert g is not None
        return panel(request, g, error, kind if error else "", recalc=not error)

    @app.patch("/games/{game_id}")
    async def patch_game(request: Request, game_id: int):
        """Save silently: re-sorting on every edit moves the row away while you fill it in."""
        form = await request.form()
        g = db.get(conn, game_id)
        assert g is not None
        for field, parse in PATCHABLE.items():
            if field in form:
                setattr(g, field, parse(str(form[field])))
        if "status" in form:
            g.auto_status = False
        db.save(conn, g)
        return Response(status_code=204)

    @app.delete("/games/{game_id}", response_class=HTMLResponse)
    async def delete_game(request: Request, game_id: int):
        g = db.get(conn, game_id)
        db.delete(conn, game_id)
        return table_from_form(request, request.query_params, g.list if g else "backlog")

    @app.post("/games", response_class=HTMLResponse)
    async def add_game(request: Request, title: Annotated[str, Form()], f_list: Annotated[str, Form()],
                       platform: Annotated[str, Form()] = "PC"):
        db.save(conn, Game(title.strip(), list=f_list, platform=platform))  # type: ignore[arg-type]
        return table_from_form(request, await request.form(), f_list)

    @app.post("/games/{game_id}/to-backlog", response_class=HTMLResponse)
    async def to_backlog(request: Request, game_id: int):
        g = db.get(conn, game_id)
        assert g is not None
        g.list = "backlog"
        db.save(conn, g)
        return table_from_form(request, await request.form(), "wishlist")

    @app.post("/games/{game_id}/refresh", response_class=HTMLResponse)
    async def refresh(request: Request, game_id: int):
        g = await sync.refresh(conn, game_id, src(), cfg.emulators)
        return panel(request, g, recalc=True)

    @app.post("/weights/{list_name}", response_class=HTMLResponse)
    async def set_weights(request: Request, list_name: str):
        form = await request.form()
        status = form.get("f_status") or "backlog"
        db.set_setting(conn, f"weights:{list_name}:{status}", {k: float(str(form[k])) for k in DEFAULT_WEIGHTS if k in form})
        return table_from_form(request, form, list_name)

    @app.post("/wishlist/steam-top", response_class=HTMLResponse)
    async def push_top(token: Annotated[str, Form()]):
        games = [g for g in db.all_games(conn, "wishlist") if g.status == "backlog"]
        ranked = sort_by_priority(games, weights("wishlist"), sync.emu_verdicts(conn, cfg.emulators))
        top = [r.game.steam_appid for r in ranked if r.group == "ranked" and r.game.steam_appid][:TOP_N]
        try:
            await push_category(token.strip(), conf().steam_id or "", TOP_CATEGORY, top)  # type: ignore[arg-type]
        except Exception as e:
            return HTMLResponse(f'<span class="muted">Ошибка: {error_text(e)}</span>')
        return HTMLResponse(f'<span class="muted">В категории «{TOP_CATEGORY}» теперь {len(top)} игр</span>')

    def status_fragment(request: Request, poll: bool) -> HTMLResponse:
        resp = TEMPLATES.TemplateResponse(request, "_sync.html", {"progress": progress})
        if poll and not progress.running:
            resp.headers["HX-Refresh"] = "true"
        return resp

    @app.post("/relabel", response_class=HTMLResponse)
    async def relabel():
        counts = await sync.relabel(conn, src())
        if counts is None:
            return HTMLResponse("Steam не ответил, статусы не изменились. Попробуйте позже.")
        return HTMLResponse("Готово. " + ", ".join(f"{s}: {counts[s]}" for s in STATUSES if s in counts))

    def run_sync() -> None:
        if not progress.running:
            progress.running = True
            task = asyncio.create_task(sync.sync_all(conn, src(), cfg.emulators, progress))
            tasks.add(task)
            task.add_done_callback(on_done)

    @app.post("/sync", response_class=HTMLResponse)
    async def start_sync(request: Request):
        run_sync()
        return status_fragment(request, poll=False)

    @app.get("/sync/status", response_class=HTMLResponse)
    def sync_status(request: Request, poll: int = 0):
        return status_fragment(request, bool(poll))

    return app


def run() -> None:
    uvicorn.run(create_app(Path("backlog.db"), load_config()), host="127.0.0.1", port=8000)
