import asyncio
import re
from pathlib import Path
import time
from io import BytesIO

import pytest
from httpx import ASGITransport, AsyncClient
from fastapi.testclient import TestClient
from PIL import Image

from backlog import db
from backlog.config import Config
from backlog.models import Game
from backlog.sources import Match
from backlog.sources.steam import OwnedGame
from backlog.web.app import create_app
from tests.test_sync import Stub
from backlog.sources.steam import StoreMeta

CFG = Config(None, None, None, None, {"Switch": {"name": "Ryujinx", "requirements": "8 GB"}})


@pytest.fixture
def setup(tmp_path):
    path = tmp_path / "t.db"
    conn = db.connect(path)
    stub = Stub(owned=[OwnedGame(9, "Synced Game", 0)])
    with TestClient(create_app(path, CFG, stub.sources())) as client:
        yield client, conn


def order(html: str, *titles: str) -> list[int]:
    return [html.index(t) for t in titles]


def test_marking_batch_applies_only_changes_and_rejects_conflicts_atomically(setup):
    client, conn = setup
    first = db.save(conn, Game("First", hours_auto=12, auto_status=True))
    second = db.save(conn, Game("Second", score_override=90))
    headers = {"X-Profile": "me"}
    card = client.get(f"/games/{first.id}/marking", headers=headers)
    assert card.json()["automatic"]["hours_override"] == 12
    assert card.json()["values"]["hours_override"] is None

    edits = [
        {"id": first.id, "before": {"hype": None, "status": "backlog"},
         "after": {"hype": "High", "status": "online"}},
        {"id": second.id, "before": {"score_override": 80}, "after": {"score_override": 94}},
    ]
    assert client.post("/games/marking", json=edits, headers=headers).status_code == 409
    assert db.get(conn, first.id).hype is None
    assert db.get(conn, second.id).score_override == 90

    edits[1]["before"]["score_override"] = 90
    response = client.post("/games/marking", json=edits, headers=headers)
    assert response.status_code == 200
    updated = db.get(conn, first.id)
    assert (updated.hype, updated.status, updated.auto_status, updated.hours) == ("High", "online", False, 12)
    assert db.get(conn, second.id).score_override == 94
    assert client.post("/games/marking", json=edits, headers=headers).status_code == 200


def test_marking_rejects_invalid_values_and_other_libraries(setup, tmp_path):
    client, conn = setup
    game = db.save(conn, Game("First"))
    with db.connect(tmp_path / "t.db", "123456") as other:
        foreign = db.save(other, Game("Foreign", score_override=50))
    headers = {"X-Profile": "me"}
    invalid = {"id": game.id, "before": {"score_override": None}, "after": {"score_override": 101}}
    assert client.post("/games/marking", json=[invalid], headers=headers).status_code == 422
    assert client.get(f"/games/{foreign.id}/marking", headers=headers).status_code == 404
    update = {"id": foreign.id, "before": {"score_override": 50}, "after": {"score_override": 80}}
    assert client.post("/games/marking", json=[update], headers=headers).status_code == 409
    assert client.post("/games/marking", json=[update], headers={"X-Profile": "123456"}).status_code == 409
    assert db.get(conn, game.id).score_override is None


def test_root_redirects_to_backlog(setup):
    client, conn = setup
    db.set_setting(conn, "keys", {"steam_id": "1"})
    db.set_setting(conn, "machine", {"cpu": "c", "gpu": "g", "ram_gb": 8, "os": "o"})
    assert client.get("/", follow_redirects=False).headers["location"] == "/backlog"


def test_backlog_sorted_by_score(setup):
    client, conn = setup
    db.save(conn, Game("Longgame", hours_auto=80))
    db.save(conn, Game("Shortgame", hours_auto=2))
    html = client.get("/backlog").text
    a, b = order(html, "Shortgame", "Longgame")
    assert a < b


def test_patch_hype_reorders(setup):
    client, conn = setup
    long = db.save(conn, Game("Longgame", hours_auto=12))
    db.save(conn, Game("Shortgame", hours_auto=10))
    resp = client.patch(f"/games/{long.id}", data={"hype": "High", "f_list": "backlog", "f_status": "backlog"})
    assert resp.status_code == 204 and resp.text == ""  # saved without re-sorting the page
    assert db.get(conn, long.id).hype == "High"
    a, b = order(client.get("/backlog/table").text, "Longgame", "Shortgame")
    assert a < b


def test_patch_overrides(setup):
    client, conn = setup
    g = db.save(conn, Game("X", hours_auto=10))
    client.patch(f"/games/{g.id}", data={"hours_override": "3,5", "started_override": "yes", "hw_override": ""})
    g = db.get(conn, g.id)
    assert (g.hours_override, g.started_override, g.hw_override) == (3.5, True, None)


def weight(client, url: str, name: str = "length") -> str:
    """What the weights menu shows, e.g. "Важно [1.0]"."""
    return re.search(rf'<output data-for="{name}">(.*?)</output>', client.get(url).text)[1]


def test_each_tab_has_its_own_weights(setup):
    client, _ = setup
    client.post("/weights/backlog", data={"length": "2.0", "score": "1", "started": "1", "hype": "0", "f_status": "done"})
    assert weight(client, "/backlog?status=done") == "Очень важно [2.0]"
    assert weight(client, "/backlog?status=done", "hype") == "Не важно [0.0]"
    for other in ("/backlog", "/backlog?status=dropped", "/wishlist"):
        assert weight(client, other) == "Важно [1.0]"


def test_length_is_off_by_default_only_in_online(setup):
    client, _ = setup
    assert weight(client, "/backlog?status=online") == "Не важно [0.0]"
    assert 'name="length" value="0.0"' in client.get("/backlog?status=online").text


def test_weights_saved_before_tabs_and_levels_still_apply(setup):
    client, conn = setup
    db.set_setting(conn, "weights:backlog", {"length": 2.5, "score": 1.0, "started": 0.5, "hype": 1.0})
    assert weight(client, "/backlog?status=done") == "Очень важно [2.0]"
    assert weight(client, "/backlog?status=done", "started") == "Немного [0.5]"
    assert weight(client, "/backlog?status=online") == "Не важно [0.0]"


def test_impossible_group(setup):
    client, conn = setup
    db.save(conn, Game("Nope", hw_verdict="no", gfn=False))
    html = client.get("/backlog").text
    assert html.index("Невозможно") < html.index("Nope")


def test_status_and_nohype_filters(setup):
    client, conn = setup
    db.save(conn, Game("Finished", status="done"))
    db.save(conn, Game("Tagged", hype="Low"))
    db.save(conn, Game("Untagged"))
    assert "Finished" not in client.get("/backlog").text
    assert "Finished" in client.get("/backlog?status=done").text
    html = client.get("/backlog?nohype=1").text
    assert "Untagged" in html and "Tagged<" not in html


def test_manual_add_and_move_to_backlog(setup):
    client, conn = setup
    client.post("/games", data={"title": "Zelda", "f_list": "wishlist", "platform": "Switch"})
    assert "Zelda" in client.get("/wishlist").text
    g = db.all_games(conn, "wishlist")[0]
    client.post(f"/games/{g.id}/to-backlog")
    assert db.get(conn, g.id).list == "backlog"


def test_delete(setup):
    client, conn = setup
    g = db.save(conn, Game("Gone"))
    client.delete(f"/games/{g.id}")
    assert db.all_games(conn) == []


def test_sync_runs_in_background(setup):
    client, conn = setup
    client.post("/sync")
    for _ in range(50):
        if "Синхронизация" not in client.get("/sync/status").text:
            break
        time.sleep(0.05)
    assert "Synced Game" in client.get("/backlog").text


def test_status_change_not_overridden_by_view_filter(setup):
    client, conn = setup
    g = db.save(conn, Game("Beaten"))
    # htmx sends the select's value and the #filters form fields in one request
    client.patch(f"/games/{g.id}", data={"status": "done", "f_list": "backlog", "f_status": "backlog"})
    assert db.get(conn, g.id).status == "done"
    assert "Beaten" not in client.get("/backlog/table").text
    assert "Beaten" in client.get("/backlog/table?status=done").text


def test_incomplete_rows_highlighted(setup):
    client, conn = setup
    db.save(conn, Game("Empty"))
    db.save(conn, Game("Full", hours_auto=5, score_auto=80, hw_verdict="runs"))
    html = client.get("/backlog").text
    assert html.count("нет: ") == 1
    assert "нет: часы, оценка, доступность" in html


def test_hardware_and_gfn_columns(setup):
    client, conn = setup
    db.save(conn, Game("Heavy", hw_verdict="no", hw_reason="GPU below GTX 1060", gfn=True))
    db.save(conn, Game("Switchy", platform="Switch", gfn=False))
    db.set_setting(conn, "emu:Switch", "runs")
    html = client.get("/backlog/table").text
    heavy, switchy = html.split("<tr id=")[1:]
    assert 'data-av="gfn"' in heavy and ">GFN<" in heavy
    assert 'data-av="emulation"' in switchy and ">Эмулятор<" in switchy


def test_table_shows_cached_cover(setup):
    client, conn = setup
    g = db.save(conn, Game("GRIS", cover_url="https://steam/header.jpg"))
    db.save(conn, Game("Bare", cover_url=""))
    html = client.get("/backlog/table").text
    assert f'src="/covers/{g.id}/thumb-v1/' in html and "https://steam" not in html
    assert html.count("<img") == 1


def test_row_opens_panel_and_table_can_recalculate(setup):
    client, conn = setup
    g = db.save(conn, Game("GRIS"))
    html = client.get("/backlog?status=backlog&nohype=1").text
    assert f'hx-get="/games/{g.id}/panel"' in html
    assert 'hx-get="/backlog/table?status=backlog&amp;nohype=1" hx-trigger="recalc from:body"' in html


def test_online_status_tab(setup):
    client, conn = setup
    g = db.save(conn, Game("Guilty Gear Strive"))
    client.patch(f"/games/{g.id}", data={"status": "online"})
    assert "Guilty Gear Strive" not in client.get("/backlog").text
    html = client.get("/backlog?status=online").text
    assert "Guilty Gear Strive" in html and 'href="/backlog?status=online"' in html


def test_push_wishlist_top_to_steam_category(tmp_path):
    path = tmp_path / "t.db"
    conn = db.connect(path)
    for i in range(22):
        db.save(conn, Game(f"W{i}", list="wishlist", steam_appid=100 + i, hours_auto=1 + i))
    db.save(conn, Game("Manual", list="wishlist", hours_auto=0.5))  # no appid: cannot go to Steam
    db.save(conn, Game("Nope", list="wishlist", steam_appid=999, hw_override="no", gfn=False))
    pushed = {}

    async def push(token, steam_id, name, appids):
        pushed.update(token=token, name=name, appids=appids)
    with TestClient(create_app(path, CFG, Stub().sources(), push_category=push)) as client:
        html = client.post("/wishlist/steam-top", data={"token": "tok"}).text
    assert pushed == {"token": "tok", "name": "top-20", "appids": [100 + i for i in range(20)]}
    assert "20" in html


@pytest.mark.parametrize("cover, status, calls", [(b"jpg", 200, 1), (None, 404, 2)])
def test_cover_downloaded_once_and_failures_not_cached(tmp_path, cover, status, calls):
    path = tmp_path / "t.db"
    g = db.save(db.connect(path), Game("GRIS", cover_url="https://x/header.jpg"))
    stub = Stub(cover=cover)
    with TestClient(create_app(path, CFG, stub.sources())) as client:
        responses = [client.get(f"/covers/{g.id}") for _ in range(2)]
    assert [r.status_code for r in responses] == [status] * 2
    assert cover is None or {r.content for r in responses} == {cover}
    assert stub.calls["cover"] == calls
    assert len(list((tmp_path / "covers").glob("*"))) == (1 if cover else 0)


def test_table_gets_small_cover_and_panel_keeps_original(tmp_path):
    data = BytesIO()
    Image.new("RGB", (219, 300), "red").save(data, "JPEG")
    path = tmp_path / "t.db"
    conn = db.connect(path)
    g = db.save(conn, Game("Portrait", cover_url="https://fixture.invalid/portrait.jpg"))
    stub = Stub(cover=data.getvalue())
    with TestClient(create_app(path, CFG, stub.sources())) as client:
        page = client.get("/backlog").text
        panel = client.get(f"/games/{g.id}/panel").text
        thumb_url = re.search(r'src="(/covers/[^"]+/thumb-v1/[^"]+)"', page)[1]
        original_url = re.search(r'src="(/covers/[^"]+/original/[^"]+)"', panel)[1]
        thumbnail = client.get(thumb_url)
        assert thumbnail.headers["content-type"] == "image/webp"
        assert Image.open(BytesIO(thumbnail.content)).size == (160, 75)
        assert client.get(original_url).content == data.getvalue()
        assert stub.calls["cover"] == 1
        db.delete(conn, g.id)
        cached = client.get(thumb_url)
        assert cached.content == thumbnail.content
        assert "immutable" in cached.headers["cache-control"]


async def test_sync_prefetch_shares_download_with_browser_and_retries(tmp_path):
    stream = BytesIO()
    Image.new("RGB", (460, 215), "blue").save(stream, "JPEG")
    data = stream.getvalue()
    started, release = asyncio.Event(), asyncio.Event()
    url = "https://fixture.invalid/cover.jpg"
    stub = Stub(owned=[OwnedGame(1, "New", 0)], meta_items={1: StoreMeta("A game", url)})
    sources = stub.sources()
    attempts = 0

    async def fetch(cover_url):
        nonlocal attempts
        assert cover_url == url
        attempts += 1
        started.set()
        await release.wait()
        if attempts == 1:
            raise TimeoutError("temporary failure")
        return data

    sources.cover = fetch
    app = create_app(tmp_path / "t.db", CFG, sources)
    async with app.router.lifespan_context(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/sync")
        await asyncio.wait_for(started.wait(), 5)
        page = await client.get("/backlog")
        thumb_url = re.search(r'src="(/covers/[^"]+/thumb-v1/[^"]+)"', page.text)[1]
        cached = asyncio.create_task(client.get(thumb_url))
        release.set()
        result = await asyncio.wait_for(cached, 5)
        assert result.headers["content-type"] == "image/webp"
        assert attempts == 2
        assert (await client.get(thumb_url)).content == result.content
        assert attempts == 2


async def test_visible_cover_can_download_while_prefetch_slots_are_full(tmp_path):
    path = tmp_path / "t.db"
    conn = db.connect(path)
    for i in range(8):
        db.save(conn, Game(f"Game {i}", cover_url=f"https://fixture.invalid/{i}.jpg"))
    sources = Stub().sources()
    blocked = asyncio.Event()
    queued = 0
    stream = BytesIO()
    Image.new("RGB", (460, 215)).save(stream, "JPEG")

    async def cover(url):
        nonlocal queued
        if url.endswith("/7.jpg"):
            return stream.getvalue()
        queued += 1
        if queued == 4:
            blocked.set()
        await asyncio.Future()

    sources.cover = cover
    app = create_app(path, CFG, sources)
    async with app.router.lifespan_context(app), AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        await client.post("/sync")
        await asyncio.wait_for(blocked.wait(), 5)
        page = (await client.get("/backlog")).text
        visible_url = re.search(r'src="(/covers/8/thumb-v1/[^"]+)"', page)[1]
        response = await asyncio.wait_for(client.get(visible_url), 5)
        assert response.headers["content-type"] == "image/webp"
        assert queued == 4


@pytest.fixture
def linked(tmp_path):
    path = tmp_path / "t.db"
    conn = db.connect(path)
    g = db.save(conn, Game("GRIS", list="wishlist", hours_auto=99))
    stub = Stub(hltb_page=Match("GRIS", 3.5))
    with TestClient(create_app(path, CFG, stub.sources())) as client:
        yield client, conn, g


def test_panel_shows_description_sources_and_own_link(setup):
    client, conn = setup
    g = db.save(conn, Game("GRIS", description="О девочке", hltb_name="Gris", hltb_url="https://howlongtobeat.com/game/1",
                           hw_reason="GPU is fine", gfn=True, hours_auto=3.5))
    html = client.get(f"/games/{g.id}/panel").text
    for part in ("О девочке", "Gris", "Не та игра?", "GPU is fine", "3.5", 'href="https://howlongtobeat.com/game/1"', f'data-game="{g.id}"'):
        assert part in html
    assert "В бэклог" not in html


def test_link_from_panel_updates_game_and_table(linked):
    client, conn, g = linked
    r = client.post(f"/games/{g.id}/link", data={"url": "https://howlongtobeat.com/game/1", "kind": "hltb"})
    assert r.headers["HX-Trigger"] == "recalc" and "3.5" in r.text
    assert db.get(conn, g.id).hours == 3.5


def test_bad_link_shows_error(linked):
    client, conn, g = linked
    r = client.post(f"/games/{g.id}/link", data={"url": "https://example.com", "kind": "hltb"})
    assert "Нужна ссылка" in r.text and "HX-Trigger" not in r.headers
    assert db.get(conn, g.id).hours == 99


def test_refresh_returns_panel_and_recalculates(linked):
    client, _, g = linked
    r = client.post(f"/games/{g.id}/refresh")
    assert f'data-game="{g.id}"' in r.text and r.headers["HX-Trigger"] == "recalc"
    assert "В бэклог" in r.text


@pytest.mark.parametrize("source, short, full", [
    ("metacritic", "MC", "Metacritic"), ("steam", "MC", "Metacritic (через Steam)"),
    ("opencritic", "OC", "OpenCritic"), ("steam_reviews", "ST", "Отзывы Steam")])
def test_table_shows_score_source(setup, source, short, full):
    client, conn = setup
    db.save(conn, Game("GRIS", score_auto=84, score_source=source))
    assert f'title="{full}">{short}</span>' in client.get("/backlog/table").text


def test_manual_score_has_no_source(setup):
    client, conn = setup
    db.save(conn, Game("GRIS", score_auto=84, score_source="metacritic", score_override=50))
    assert ">MC</span>" not in client.get("/backlog/table").text


def test_table_marks_started_games(setup):
    client, conn = setup
    db.save(conn, Game("Played", playtime_min=60))
    db.save(conn, Game("Untouched"))
    html = client.get("/backlog/table").text
    played, untouched = sorted(html.split("<tr id=")[1:], key=lambda row: "Untouched" in row)
    assert ">начата<" in played and ">начата<" not in untouched
    assert "Прогресс" not in html


def test_toolbar_layout(setup):
    client, _ = setup
    html = client.get("/backlog").text
    positions = order(html, 'id="q"', 'id="filter"', ">Sync<", ">Пересчитать<", "+ Добавить игру")
    assert positions == sorted(positions)
    assert "В Steam" not in html and "В Steam" in client.get("/wishlist").text


def test_status_chosen_by_user_is_never_guessed(setup):
    client, conn = setup
    g = db.save(conn, Game("X", auto_status=True))
    client.patch(f"/games/{g.id}", data={"status": "backlog"})
    assert db.get(conn, g.id).auto_status is False


def test_add_chosen_match_saves_ids_and_opens_refreshing_panel(setup):
    client, conn = setup
    r = client.post("/games", data={"title": "Batman: Arkham City - Game of the Year Edition", "f_list": "backlog",
                                    "platform": "PC", "steam_appid": "200260",
                                    "cover_url": "https://images.igdb.com/igdb/image/upload/t_cover_big/x.jpg"})
    g = db.by_appid(conn, 200260)
    assert g and g.platform == "PC" and g.cover_url.endswith("/x.jpg")
    assert r.headers["HX-Trigger"] == "recalc"
    assert f'hx-post="/games/{g.id}/refresh"' in r.text and 'hx-trigger="click, load"' in r.text


def test_add_drops_untrusted_hidden_fields(setup):
    client, conn = setup
    client.post("/games", data={"title": "X", "f_list": "backlog", "steam_appid": "-3",
                                "cover_url": "http://169.254.169.254/"})
    g = next(g for g in db.all_games(conn) if g.title == "X")
    assert g.steam_appid is None and g.cover_url is None


def test_add_existing_appid_from_other_list_opens_existing(setup):
    client, conn = setup
    old = db.save(conn, Game("Wish", list="wishlist", steam_appid=200260))
    r = client.post("/games", data={"title": "Other", "f_list": "backlog", "steam_appid": "200260"})
    assert r.status_code == 200 and f'data-game="{old.id}"' in r.text and "click, load" not in r.text
    assert [g.list for g in db.all_games(conn) if g.steam_appid == 200260] == ["wishlist"]


def test_add_same_manual_title_and_platform_opens_existing(setup):
    client, conn = setup
    old = db.save(conn, Game("Zelda™", platform="Switch"))
    r = client.post("/games", data={"title": "zelda", "f_list": "backlog", "platform": "Switch"})
    assert f'data-game="{old.id}"' in r.text
    assert len([g for g in db.all_games(conn) if g.platform == "Switch"]) == 1


def test_panel_keeps_unknown_platform(setup):
    client, conn = setup
    g = db.save(conn, Game("Old", platform="X360"))
    html = client.get(f"/games/{g.id}/panel").text
    assert re.search(r"<option[^>]*selected[^>]*>X360</option>", html)


from dataclasses import replace as _replace
from backlog.sources.igdb import Candidate

CITY = [Candidate("Batman: Arkham City", 2011, "PC", 57400, None, None),
        Candidate("Batman: Arkham City", 2011, "PS3", None, None, None)]


def search_app(tmp_path, igdb=None, hltb=None, steam=None):
    tmp_path.mkdir(exist_ok=True)
    path = tmp_path / "s.db"
    conn = db.connect(path)
    sources = _replace(Stub().sources(), igdb_search=igdb, hltb_candidates=hltb, hltb_steam_appid=steam)
    return TestClient(create_app(path, CFG, sources)), conn


def test_search_lists_rows_and_marks_owned(tmp_path):
    async def search(q): return CITY
    client, conn = search_app(tmp_path, hltb=search)
    with client:
        db.save(conn, Game("Batman: Arkham City", platform="PS3"))
        html = client.get("/games/search", params={"q": "batman"}).text
    assert 'data-state="hits"' in html and html.count('class="add-row') == 2
    assert html.count("уже в библиотеке") == 1


def test_search_short_query_does_not_call_search(tmp_path):
    calls = []
    async def search(q): calls.append(q); return CITY
    client, _ = search_app(tmp_path, hltb=search)
    with client:
        html = client.get("/games/search", params={"q": " ™ "}).text
    assert 'data-state="short"' in html and calls == []


def test_search_uses_hltb_and_falls_back_to_igdb(tmp_path):
    async def boom(q): raise RuntimeError("403")
    async def igdb(q): return CITY
    client, _ = search_app(tmp_path / "a", igdb=igdb, hltb=boom)
    with client:
        assert client.get("/games/search", params={"q": "batman"}).text.count('class="add-row') == 2
    client, _ = search_app(tmp_path / "b", hltb=boom)
    with client:
        html = client.get("/games/search", params={"q": "batman"}).text
    assert 'data-state="error"' in html and "Поиск не ответил" in html


def test_search_nothing_found(tmp_path):
    async def search(q): return []
    client, _ = search_app(tmp_path, hltb=search)
    with client:
        html = client.get("/games/search", params={"q": "zzzz"}).text
    assert 'data-state="empty"' in html and "Ничего не нашлось по «zzzz»" in html


GOTY_PAGE = "https://howlongtobeat.com/game/11963"


def test_add_saves_hltb_page_and_pc_steam_appid(tmp_path):
    async def steam(url): return 200260 if url == GOTY_PAGE else None
    client, conn = search_app(tmp_path, steam=steam)
    with client:
        client.post("/games", data={"title": "Batman: Arkham City GOTY", "f_list": "backlog", "platform": "PC",
                                    "hltb_url": GOTY_PAGE,
                                    "cover_url": "https://howlongtobeat.com/games/11963_Batman_Arkham_City_GOTY.jpg"})
    g = db.by_appid(conn, 200260)
    assert g and g.hltb_url == GOTY_PAGE and g.cover_url.endswith("GOTY.jpg")


def test_add_survives_steam_lookup_failure(tmp_path):
    async def steam(url): raise RuntimeError("timeout")
    client, conn = search_app(tmp_path, steam=steam)
    with client:
        r = client.post("/games", data={"title": "Hades", "f_list": "backlog", "platform": "PC", "hltb_url": GOTY_PAGE})
    g, = db.all_games(conn)
    assert r.status_code == 200 and (g.title, g.steam_appid, g.hltb_url) == ("Hades", None, GOTY_PAGE)


def test_add_does_not_look_up_steam_for_console_rows(tmp_path):
    calls = []
    async def steam(url): calls.append(url); return 200260
    client, conn = search_app(tmp_path, steam=steam)
    with client:
        client.post("/games", data={"title": "Batman", "f_list": "backlog", "platform": "PS3", "hltb_url": GOTY_PAGE})
    assert calls == [] and db.all_games(conn)[0].steam_appid is None


def test_add_rejects_foreign_hltb_url(setup):
    client, conn = setup
    client.post("/games", data={"title": "X", "f_list": "backlog", "hltb_url": "https://evil.example/game/1"})
    assert next(g for g in db.all_games(conn) if g.title == "X").hltb_url is None


def test_add_same_hltb_page_and_platform_opens_existing(setup):
    client, conn = setup
    old = db.save(conn, Game("Renamed by hand", platform="PS3", hltb_url=GOTY_PAGE))
    r = client.post("/games", data={"title": "Batman", "f_list": "backlog", "platform": "PS3", "hltb_url": GOTY_PAGE})
    assert f'data-game="{old.id}"' in r.text and len(db.all_games(conn)) == 1


def test_cover_pick_only_known_hosts(setup):
    client, _ = setup
    assert client.get("/covers/pick", params={"u": "http://169.254.169.254/x"}).status_code == 404


def test_add_with_appid_does_not_set_catalog_title(tmp_path):
    async def steam(url): return 200260
    client, conn = search_app(tmp_path, steam=steam)
    with client:
        client.post("/games", data={"title": "Spam", "f_list": "backlog", "platform": "PC", "hltb_url": GOTY_PAGE})
        client.post("/games", data={"title": "Spam", "f_list": "backlog", "steam_appid": "1245620"})
    assert db.by_appid(conn, 200260).title == "200260" and db.by_appid(conn, 1245620).title == "1245620"


def test_add_with_appid_matches_manual_game_by_title(setup):
    client, conn = setup
    old = db.save(conn, Game("Hades"))
    r = client.post("/games", data={"title": "Hades", "f_list": "backlog", "platform": "PC", "steam_appid": "1145360"})
    assert f'data-game="{old.id}"' in r.text and len(db.all_games(conn)) == 1


@pytest.mark.parametrize("url", [
    "https://howlongtobeat.com/games/../api/search/site",
    "https://howlongtobeat.com/games/x.jpg?n=1",
    "https://images.igdb.com/igdb/image/upload/t_thumb/../../x",
])
def test_cover_pick_rejects_odd_paths_on_known_hosts(tmp_path, url):
    fetched = []
    async def cover(u): fetched.append(u); return b"x"
    path = tmp_path / "c.db"
    db.connect(path)
    with TestClient(create_app(path, CFG, _replace(Stub().sources(), cover=cover))) as client:
        assert client.get("/covers/pick", params={"u": url}).status_code == 404
    assert fetched == []


def test_static_links_change_with_their_files(setup):
    client, _ = setup
    static = Path(create_app.__code__.co_filename).parent / "static"
    version = lambda name: int((static / name).stat().st_mtime)
    page, settings = client.get("/backlog").text, client.get("/settings").text
    for name in ("app.css", "htmx.min.js", "flowbite.min.js", "marking.js"):
        assert f'/static/{name}?v={version(name)}"' in page
    assert f'/static/hardware-settings.js?v={version("hardware-settings.js")}"' in settings


def test_search_thumbnails_have_fixed_size(tmp_path):
    async def search(q): return [Candidate("Hades", 2020, "PC", None, "https://howlongtobeat.com/games/h.jpg",
                                           "https://howlongtobeat.com/games/h.jpg")]
    client, _ = search_app(tmp_path, hltb=search)
    with client:
        html = client.get("/games/search", params={"q": "hades"}).text
    assert re.search(r'<img [^>]*width="36" height="48"', html)
