"""Invite-only server. One worker owns the per-account sync jobs."""
from hashlib import sha256
import re
import sqlite3
import secrets
import time
from contextlib import AsyncExitStack, asynccontextmanager, closing
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.types import Receive, Scope, Send

from backlog import db
from backlog.config import Config, load_config, read_env
from backlog.web import steam_login
from backlog.web.app import ME, TEMPLATES, create_app

SESSION_SECONDS = 7 * 86400
LOGIN_SECONDS = 600


def create_server(path: Path, cfg: Config, origin: str, allowed: set[str], country: str) -> FastAPI:
    origin = origin.rstrip("/")
    url = urlsplit(origin)
    secure = url.scheme == "https"
    if (not url.hostname or url.username is not None or url.path or url.query or url.fragment
            or not (secure or (url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1"}))):
        raise ValueError("BACKLOG_URL должен быть HTTPS-адресом сайта без пути")
    if not allowed or not all(re.fullmatch("[0-9]{17}", sid) for sid in allowed):
        raise ValueError("Укажите разрешённые Steam ID через запятую в BACKLOG_STEAM_IDS")
    if not country.strip():
        raise ValueError("Укажите страну хранения данных в BACKLOG_DATA_COUNTRY")
    with closing(db.connect(path)) as owner:
        saved = db.get_setting(owner, "keys", {})
    owner_id = saved.get("steam_id") or cfg.steam_id
    key = cfg.steam_api_key or saved.get("steam_api_key")
    if not key:
        raise ValueError("Для загрузки игр нужен STEAM_API_KEY")

    # The browser receives opaque tokens only. Each signed return_to is single use.
    prefix = "__Host-" if secure else ""
    cookie, challenge = prefix + "backlog", prefix + "backlog-login"
    pending: dict[str, tuple[str, float]] = {}
    sessions: sqlite3.Connection
    libraries: dict[str, FastAPI] = {}
    stack = AsyncExitStack()

    @asynccontextmanager
    async def lifespan(_app):
        nonlocal sessions
        with closing(sqlite3.connect(path)) as connection:
            sessions = connection
            with sessions:
                sessions.execute("""CREATE TABLE IF NOT EXISTS hosted_sessions (
                    token_hash TEXT PRIMARY KEY, steam_id TEXT NOT NULL, expires_at REAL NOT NULL
                )""")
            try:
                async with stack:
                    yield
            finally:
                libraries.clear()
                pending.clear()

    def session_hash(request: Request) -> str:
        return sha256(request.cookies.get(cookie, "").encode()).hexdigest()

    def revoke(request: Request) -> None:
        if cookie in request.cookies:
            sessions.execute("DELETE FROM hosted_sessions WHERE token_hash=?", (session_hash(request),))

    app = FastAPI(lifespan=lifespan, openapi_url=None)
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

    @app.middleware("http")
    async def protect(request: Request, call_next):
        # Railway probes use a separate Host header. Never serve account data here.
        if request.method == "GET" and request.url.path == "/healthz":
            return Response("ok", media_type="text/plain")
        if request.headers.get("host") != url.netloc:
            return Response(status_code=400)
        if request.method not in {"GET", "HEAD"} and request.headers.get("origin") != origin:
            return Response(status_code=403)
        response = await call_next(request)
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        if not request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "private, no-store"
        return response

    def login_page(request: Request, error: str = "", status: int = 200):
        return TEMPLATES.TemplateResponse(request, "login.html", {"country": country, "error": error},
                                          status_code=status)

    @app.get("/login")
    async def login(request: Request):
        return login_page(request)

    @app.post("/login/steam")
    async def start(request: Request):
        now = time.monotonic()
        for token, (_, until) in list(pending.items()):
            if until <= now:
                del pending[token]
        pending.pop(request.cookies.get(challenge, ""), None)
        if len(pending) >= 1024:
            return login_page(request, "Слишком много попыток входа. Повторите позже.", 429)
        token = secrets.token_urlsafe(32)
        callback = origin + "/login/callback?state=" + secrets.token_urlsafe(32)
        pending[token] = (callback, now + LOGIN_SECONDS)
        response = RedirectResponse(steam_login.login_url(origin, callback), 303)
        response.set_cookie(challenge, token, max_age=LOGIN_SECONDS, secure=secure, httponly=True, samesite="lax")
        return response

    @app.get("/login/callback")
    async def callback(request: Request):
        query = request.query_params
        expected, until = pending.pop(request.cookies.get(challenge, ""), ("", 0))
        if (until <= time.monotonic() or len(query.multi_items()) != len(query)
                or expected != origin + "/login/callback?state=" + query.get("state", "")):
            return login_page(request, "Запрос входа истёк. Войдите заново.", 400)
        try:
            sid = await steam_login.verify(dict(query), expected)
        except Exception:
            return login_page(request, "Steam не ответил. Попробуйте ещё раз.", 502)
        if not sid:
            return login_page(request, "Steam не подтвердил вход.", 401)
        if sid not in allowed:
            return login_page(request, "Этот аккаунт отсутствует в списке приглашённых.", 403)
        token = secrets.token_urlsafe(32)
        now = time.time()
        with sessions:
            revoke(request)
            sessions.execute("DELETE FROM hosted_sessions WHERE expires_at<=?", (now,))
            sessions.execute("INSERT INTO hosted_sessions VALUES (?,?,?)",
                             (sha256(token.encode()).hexdigest(), sid, now + SESSION_SECONDS))
        response = RedirectResponse("/", 303)
        response.delete_cookie(challenge, secure=secure)
        response.set_cookie(cookie, token, max_age=SESSION_SECONDS, secure=secure, httponly=True, samesite="lax")
        return response

    @app.post("/logout")
    async def logout(request: Request):
        with sessions:
            revoke(request)
        response = RedirectResponse("/login", 303)
        response.delete_cookie(cookie, secure=secure)
        return response

    async def dispatch(scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await send({"type": "websocket.close"})
        request = Request(scope)
        row = None
        if cookie in request.cookies:
            row = sessions.execute("SELECT steam_id FROM hosted_sessions WHERE token_hash=? AND expires_at>?",
                                   (session_hash(request), time.time())).fetchone()
        if not row or row[0] not in allowed:
            if request.headers.get("hx-request"):
                response = Response(status_code=401, headers={"HX-Redirect": "/login"})
            else:
                response = RedirectResponse("/login", 303)
            return await response(scope, receive, send)
        sid = row[0]
        if sid not in libraries:
            # Never inherit a local user's saved service keys or selected friend.
            config = replace(cfg, steam_id=sid, steam_api_key=key)
            library = create_app(path, config, account=ME if sid == owner_id else sid)
            await stack.enter_async_context(library.router.lifespan_context(library))
            libraries[sid] = library
        await libraries[sid](scope, receive, send)

    app.mount("/", dispatch)
    return app


def run() -> None:
    env = read_env()
    allowed = {sid.strip() for sid in env.get("BACKLOG_STEAM_IDS", "").split(",") if sid.strip()}
    directory = Path(env.get("BACKLOG_DATA_DIR") or ".")
    directory.mkdir(parents=True, exist_ok=True)
    cfg = load_config()
    if env.get("BACKLOG_SHARE_PAID_KEYS") != "1":
        cfg = replace(cfg, gemini_api_key=None, anthropic_api_key=None, opencritic_api_key=None)
    app = create_server(directory / "backlog.db", cfg, env.get("BACKLOG_URL", ""),
                        allowed, env.get("BACKLOG_DATA_COUNTRY", ""))
    uvicorn.run(app, host=env.get("BACKLOG_HOST") or "127.0.0.1", port=int(env.get("PORT") or 8000),
                access_log=False)
