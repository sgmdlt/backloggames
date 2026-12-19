"""Browser coverage of offline assets and incremental Sync."""
import asyncio
from pathlib import Path
import shutil
import socket
import threading
import time

from playwright.sync_api import expect, sync_playwright
import pytest
import uvicorn

from backlog import db
from backlog.config import Config
from backlog.models import Game
from backlog.sources import Match
from backlog.sources.steam import OwnedGame, StoreMeta
from backlog.web.app import create_app
from tests.test_sync import Stub


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        executable = playwright.chromium.executable_path
        chrome = executable if Path(executable).is_file() else shutil.which("google-chrome")
        if not chrome:
            pytest.skip("Install Chromium with playwright install chromium")
        with playwright.chromium.launch(executable_path=chrome) as browser:
            yield browser


def test_offline_ui_preserves_view_during_sync(tmp_path, browser):
    path = tmp_path / "test.db"
    with db.connect(path) as conn:
        db.save(conn, Game("Existing game", hours_auto=8, score_auto=80))
        for i in range(40):
            db.save(conn, Game(f"Other {i}", hours_auto=8, score_auto=80))
    stub = Stub(owned=[OwnedGame(123, "New game", 0)],
                meta_items={123: StoreMeta("Imported game", None)}, meta=Match("New game", 80))
    sources = stub.sources()
    sources.hardware = None
    release = threading.Event()

    async def hltb(title, appid):
        while not release.is_set():
            await asyncio.sleep(.02)
        return Match(title, 4)

    sources.hltb = hltb
    app = create_app(path, Config(None, None, None, None, {}), sources)
    with db.connect(tmp_path / "profiles" / "123456.db") as friend:
        db.set_setting(friend, "name", "Friend")
        db.save(friend, Game("Friend's game"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        context = browser.new_context()
        external = []
        try:
            for _ in range(500):
                if server.started:
                    break
                time.sleep(.01)
            assert server.started

            def local_only(route):
                if route.request.url.startswith(origin + "/"):
                    route.continue_()
                else:
                    external.append(route.request.url)
                    route.abort()

            context.route("**/*", local_only)
            page = context.new_page()
            page.goto(f"{origin}/settings")
            expect(page.locator("body")).to_be_visible()
            page.goto(f"{origin}/backlog")
            expect(page.locator("body")).to_have_css("display", "flex")
            expect(page.locator("#filter")).to_be_hidden()
            page.get_by_role("button", name="Фильтр").click()
            expect(page.locator("#filter")).to_be_visible()
            page.get_by_role("button", name="Фильтр").click()

            page.locator("#g1 th").click()
            expect(page.locator("#panel [data-game]")).to_be_visible()
            search = page.get_by_role("textbox", name="Найти игру")
            search.fill("existing")
            page.get_by_role("button", name="Sync", exact=True).click()
            expect(page.get_by_text("Синхронизация…", exact=False)).to_be_visible()
            new = page.locator('tr[data-title="new game"]')
            expect(new).to_have_count(1, timeout=10000)
            expect(new).to_be_hidden()
            expect(page.locator("#g1")).to_have_attribute("data-current", "1")
            with page.expect_response(lambda r: r.url.endswith("/games/1") and r.request.method == "PATCH"):
                page.locator("#g1 select[name=hype]").select_option("High")
            page.evaluate("""() => {
                window.filterCount = 0;
                const original = applyFilters;
                applyFilters = () => { window.filterCount++; original(); };
            }""")
            with page.expect_response(lambda r: "/sync/status" in r.url):
                pass
            assert page.evaluate("window.filterCount") == 0
            release.set()
            expect(page.get_by_role("button", name="Sync", exact=True)).to_be_visible()
            expect(search).to_have_value("existing")
            search.fill("")
            expect(new).to_be_visible()
            expect(page.locator("#g1 select[name=hype]")).to_have_value("High")
            expect(page.locator("#panel [data-game]")).to_be_visible()

            page.evaluate("""() => {
                const table = document.getElementById('table');
                table.scrollTop = 120;
                window.tableSwapped = false;
                table.addEventListener('htmx:afterSwap', () => { window.tableSwapped = true; }, {once: true});
            }""")
            page.get_by_role("button", name="Пересчитать").click()
            page.wait_for_function("window.tableSwapped")
            assert page.locator("#table").evaluate("table => table.scrollTop") == 120

            switcher = context.new_page()
            switcher.goto(f"{origin}/backlog")
            with db.connect(path) as conn:
                db.save(conn, Game("Still syncing"))
            release.clear()
            page.get_by_role("button", name="Sync", exact=True).click()
            expect(page.get_by_text("Синхронизация…", exact=False)).to_be_visible()
            switcher.get_by_role("combobox", name="Чья библиотека").select_option("123456")
            expect(switcher.locator("tr[data-title=\"friend's game\"]")).to_be_visible()
            expect(page.locator("tr[data-title=\"friend's game\"]")).to_be_visible(timeout=10000)
            expect(page.get_by_text("Still syncing", exact=True)).to_have_count(0)
            assert external == []
        finally:
            release.set()
            context.close()
            server.should_exit = True
            thread.join(10)
