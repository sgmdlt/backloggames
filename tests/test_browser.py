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
    with db.connect(path, "123456") as friend:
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
            card = page.locator("#panel [data-game]")
            expect(card).to_be_visible()
            card.get_by_role("heading", name="Existing game").click()
            expect(card).to_be_visible()
            page.locator("#g1 th").click()
            expect(card).to_have_count(0)
            page.locator("#g1 th").click()
            expect(card).to_have_attribute("data-game", "1")
            page.locator("#g2 th").click()
            expect(card).to_have_count(0)
            page.locator("#g2 th").click()
            expect(card).to_have_attribute("data-game", "2")
            search = page.get_by_role("textbox", name="Найти игру")
            search.click()
            expect(card).to_have_count(0)
            expect(page.locator("#table tr[data-current]")).to_have_count(0)
            search.fill("existing")
            page.get_by_role("button", name="Sync", exact=True).click()
            expect(page.get_by_text("Синхронизация…", exact=False)).to_be_visible()
            new = page.locator('tr[data-title="new game"]')
            expect(new).to_have_count(1, timeout=10000)
            expect(new).to_be_hidden()
            page.locator("#g1 th").click()
            expect(card).to_have_attribute("data-game", "1")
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
            expect(card).to_be_visible()
            search.click()
            expect(card).to_have_count(0)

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


def test_marking_respects_filters_and_applies_confirmed_drafts(tmp_path, browser):
    path = tmp_path / "marking.db"
    with db.connect(path) as conn:
        first = db.save(conn, Game("Queue A", hours_auto=12, score_auto=90))
        second = db.save(conn, Game("Queue B", hours_auto=12, score_auto=80))
        excluded = db.save(conn, Game("Outside filter"))
    app = create_app(path, Config(None, None, None, None, {}), Stub().sources())
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        page = browser.new_page()
        try:
            for _ in range(500):
                if server.started:
                    break
                time.sleep(.01)
            assert server.started
            page.goto(f"{origin}/backlog")
            search = page.get_by_role("textbox", name="Найти игру")
            search.fill("queue")
            page.get_by_role("button", name="Начать разметку").click()
            dialog = page.get_by_role("dialog", name="Режим разметки")
            expect(dialog.get_by_text("Игра 1 из 2")).to_be_visible()
            expect(dialog.get_by_role("heading", name="Queue A")).to_be_visible()
            dialog.get_by_text("Высокий", exact=True).click()
            dialog.get_by_role("spinbutton", name="Оценка").fill("97")
            dialog.get_by_role("button", name="Следующая").focus()
            page.keyboard.press("ArrowRight")
            expect(dialog.get_by_role("heading", name="Queue B")).to_be_visible()
            dialog.get_by_label("Статус").select_option("done")
            dialog.get_by_role("button", name="Назад").click()
            expect(dialog.get_by_role("spinbutton", name="Оценка")).to_have_value("97")
            with db.connect(path) as conn:
                assert db.get(conn, first.id).score == 90
                assert db.get(conn, second.id).status == "backlog"

            dialog.get_by_role("button", name="Следующая").click()
            dialog.get_by_role("button", name="Проверить").click()
            expect(dialog.get_by_role("heading", name="Проверьте изменения")).to_be_visible()
            expect(dialog.get_by_text("Авто · 90 → 97", exact=False)).to_be_visible()
            dialog.get_by_role("button", name="Queue B", exact=False).click()
            expect(dialog.get_by_label("Статус")).to_have_value("done")
            dialog.get_by_role("button", name="Проверить").click()
            dialog.get_by_role("button", name="Подтвердить").click()
            expect(dialog).to_be_hidden()
            expect(page.locator(f"#g{second.id}")).to_have_count(0)
            expect(page.locator(f"#g{first.id} select[name=hype]")).to_have_value("High")
            expect(search).to_have_value("queue")
            with db.connect(path) as conn:
                assert db.get(conn, first.id).score == 97
                assert db.get(conn, second.id).status == "done"
                assert db.get(conn, excluded.id).hype is None

            page.get_by_role("button", name="Начать разметку").click()
            expect(dialog.get_by_role("spinbutton", name="Оценка")).to_have_value("97")
            dialog.get_by_role("spinbutton", name="Оценка").fill("20")
            page.once("dialog", lambda confirm: confirm.accept())
            page.keyboard.press("Escape")
            expect(dialog).to_be_hidden()
            with db.connect(path) as conn:
                assert db.get(conn, first.id).score == 97

            search.fill("")
            page.get_by_role("button", name="Начать разметку").click()
            expect(dialog.get_by_text("Игра 1 из 2")).to_be_visible()
            expect(dialog.get_by_role("heading", name="Queue A")).to_be_visible()
            dialog.get_by_role("spinbutton", name="Оценка").fill("93")
            dialog.get_by_role("button", name="Закончить разметку").click()
            expect(dialog.get_by_role("heading", name="Проверьте изменения")).to_be_visible()
            expect(dialog.get_by_text("Изменено 1 из 2")).to_be_visible()
            expect(dialog.get_by_text("97 → 93", exact=False)).to_be_visible()
            with db.connect(path) as conn:
                assert db.get(conn, first.id).score == 97
            dialog.get_by_role("button", name="Назад").click()
            expect(dialog.get_by_role("heading", name="Queue A")).to_be_visible()
            expect(dialog.get_by_role("spinbutton", name="Оценка")).to_have_value("93")
            dialog.get_by_role("button", name="Закончить разметку").click()
            dialog.get_by_role("button", name="Подтвердить").click()
            expect(dialog).to_be_hidden()
            with db.connect(path) as conn:
                assert db.get(conn, first.id).score == 93
                assert db.get(conn, excluded.id) == excluded

            search.fill("none found")
            page.get_by_role("button", name="Начать разметку").click()
            expect(dialog.get_by_text("В текущем списке нет игр", exact=False)).to_be_visible()
            dialog.get_by_role("button", name="Закрыть", exact=True).click()
            expect(dialog).to_be_hidden()
        finally:
            page.close()
            server.should_exit = True
            thread.join(10)


def test_add_dialog_picks_match_and_refreshes(tmp_path, browser):
    from backlog.sources.igdb import Candidate
    path = tmp_path / "test.db"
    db.connect(path).close()
    stub = Stub(hltb=Match("Batman: Arkham City", 12.5))
    sources = stub.sources()
    sources.hardware = None

    async def candidates(q):
        return [Candidate("Batman: Arkham City", 2011, "PC", 57400, None, None),
                Candidate("Batman: Arkham City", 2011, "PS3", None, None, None)]

    sources.hltb_candidates = candidates
    app = create_app(path, Config(None, None, None, None, {"PS3": {"name": "RPCS3", "requirements": "8 GB"}}), sources)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        context = browser.new_context()
        try:
            for _ in range(500):
                if server.started:
                    break
                time.sleep(.01)
            page = context.new_page()
            page.goto(f"{origin}/backlog")
            page.get_by_role("button", name="+ Добавить игру").click()
            dialog = page.locator("#add-game")
            expect(dialog).to_be_visible()
            page.get_by_placeholder("Название игры").fill("batman")
            page.locator(".add-row", has_text="PS3").click()
            expect(dialog.get_by_text("Batman: Arkham City · 2011 · PS3")).to_be_visible()
            dialog.get_by_role("button", name="Это моя игра").click()
            expect(dialog).not_to_be_visible()
            expect(page.locator("#panel [data-game]")).to_contain_text("Batman: Arkham City")
            expect(page.locator("#table")).to_contain_text("Batman: Arkham City")
            expect(page.locator("#panel")).to_contain_text("12.5", timeout=10000)
            with db.connect(path) as conn:
                assert [(g.title, g.platform) for g in db.all_games(conn)] == [("Batman: Arkham City", "PS3")]

            page.get_by_role("button", name="+ Добавить игру").click()
            page.get_by_placeholder("Название игры").fill("batman")
            expect(page.locator(".add-row", has_text="PS3")).to_be_disabled()
            page.keyboard.press("Escape")
            expect(dialog).not_to_be_visible()
        finally:
            context.close()
            server.should_exit = True
            thread.join(10)


def test_late_refresh_does_not_replace_another_games_panel(tmp_path, browser):
    from backlog.sources.igdb import Candidate
    path = tmp_path / "test.db"
    with db.connect(path) as conn:
        db.save(conn, Game("Other game", hours_auto=8, score_auto=80))
    release = threading.Event()
    stub = Stub()
    sources = stub.sources()
    sources.hardware = None

    async def hltb(title, appid):
        while not release.is_set():
            await asyncio.sleep(.02)
        return Match(title, 4)

    async def candidates(q):
        return [Candidate("Slow game", 2020, "PS3", None, None, None)]

    sources.hltb, sources.hltb_candidates = hltb, candidates
    app = create_app(path, Config(None, None, None, None, {"PS3": {"name": "RPCS3", "requirements": "8 GB"}}), sources)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        context = browser.new_context()
        try:
            for _ in range(500):
                if server.started:
                    break
                time.sleep(.01)
            page = context.new_page()
            page.goto(f"{origin}/backlog")
            page.get_by_role("button", name="+ Добавить игру").click()
            page.get_by_placeholder("Название игры").fill("slow")
            page.locator(".add-row").first.dblclick()
            card = page.locator("#panel [data-game]")
            expect(card).to_contain_text("Slow game")
            page.locator("#g1 th").click()          # closes the card
            page.locator("#g1 th").click()          # opens the other game
            expect(card).to_have_attribute("data-game", "1")
            release.set()
            page.wait_for_timeout(1500)
            expect(card).to_have_attribute("data-game", "1")
        finally:
            release.set()
            context.close()
            server.should_exit = True
            thread.join(10)
