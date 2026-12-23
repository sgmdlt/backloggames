from backlog import db, sync
from backlog.models import Game
from backlog.sources import Match
from tests.test_sync import Stub


async def test_sync_only_sends_missing_steam_ids(tmp_path):
    conn = db.connect(tmp_path / "db")
    for appid, fields in enumerate([{}, {}, {"hours_auto": 9}, {"hours_override": 4},
                                    {"hltb_url": "https://howlongtobeat.com/game/7"}], 1):
        db.save(conn, Game(f"Game {appid}", steam_appid=appid, **fields))
    pages = []

    async def lookup(ids):
        pages.append(sorted(ids))
        return {1: 12.5}

    stub = Stub(hltb=Match("Other", 3), hltb_page=Match("Linked", 7))
    sources = stub.sources()
    sources.igdb = lookup
    for _ in range(2):
        await sync.sync_all(conn, sources, {}, sync.Progress())
    assert pages == [[1, 2]]
    assert stub.calls["hltb"] == stub.calls["hltb_page"] == 1
    assert [db.by_appid(conn, i).hours for i in range(1, 6)] == [12.5, 3, 9, 4, 7]
    assert db.by_appid(conn, 1).hours_source == "igdb"


def test_settings_and_panel(tmp_path):
    from fastapi.testclient import TestClient
    from backlog.web.app import create_app
    from tests.test_web import CFG

    path = tmp_path / "db"
    conn = db.connect(path)
    game = db.save(conn, Game("Title", steam_appid=1, hours_auto=9, hours_source="igdb"))
    with TestClient(create_app(path, CFG, Stub(hltb_page=Match("Other", 2)).sources())) as client:
        assert "twitch_client_id" in client.get("/settings").text
        assert "Twitch" in client.post("/settings/igdb").text
        client.post("/settings", data={"twitch_client_id": "id", "twitch_client_secret": "hidden-secret", "sync": "0"})
        assert "hidden-secret" not in client.get("/settings").text
        url = f"/games/{game.id}"
        assert "IGDB" in client.get(url + "/panel").text
        client.patch(url, data={"hours_override": "3"})
        assert "Вручную" in client.get(url + "/panel").text
        client.post(url + "/link", data={"kind": "hltb", "url": "https://howlongtobeat.com/game/123"})
        assert "IGDB" not in client.get(url + "/panel").text
        assert db.by_appid(conn, 1).hours == 2
        other = db.connect(path, "other")
        assert db.save(other, Game("Title", steam_appid=1)).hours == 9


async def test_sync_steam_mapping_and_token_renewal(tmp_path, monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace
    import wreq
    from tests.test_web import CFG

    from pathlib import Path
    import json as json_module

    fixture = json_module.loads((Path(__file__).parent / "fixtures/igdb.json").read_text())
    tokens = []
    requests = []

    async def post(url, **kwargs):
        status = 200
        if "oauth2/token" in url:
            tokens.append(kwargs["form"]["client_id"])
            data = {"access_token": str(len(tokens)), "expires_in": 3600}
        else:
            requests.append(kwargs["body"])
            if len(requests) == 1:
                status, data = 401, {}
            else:
                data = fixture[url.rsplit("/", 1)[1]]

        async def json():
            return data
        return SimpleNamespace(status=SimpleNamespace(as_int=lambda: status, is_success=lambda: status == 200), json=json)

    monkeypatch.setattr(wreq, "post", post)
    sources = Stub(hltb=Match("Fallback", 5)).sources()
    cfg = replace(CFG, twitch_client_id="id", twitch_client_secret="secret")
    sources.igdb = sync.real_sources(cfg, None).igdb
    conn = db.connect(tmp_path / "db")
    for i in (1, 2):
        db.save(conn, Game(str(i), steam_appid=i))
    await sync.sync_all(conn, sources, {}, sync.Progress())
    assert tokens == ["id", "id"]
    assert db.by_appid(conn, 1).hours == 12.5
    assert db.by_appid(conn, 2).hours == 5


def test_igdb_snapshot_roundtrip(tmp_path):
    from backlog.seed import main

    initial, snapshot, target = (tmp_path / p for p in ("initial", "file", "target"))
    db.save(db.connect(initial), Game("Game", steam_appid=1, hours_auto=8.5, hours_source="igdb"))
    main(["export", str(initial), str(snapshot)])
    main(["import", str(target), str(snapshot)])
    game = db.save(db.connect(target), Game("Game", steam_appid=1))
    assert (game.hours, game.hours_source) == (8.5, "igdb")


async def test_compare_read_only(tmp_path, capsys):
    from backlog.compare_igdb import main
    import json

    path = tmp_path / "db"
    conn = db.connect(path)
    for i, h in enumerate([10, 4, 8, None], 1):
        db.save(conn, Game("Title", steam_appid=i, hours_auto=h))
    sample = tmp_path / "sample"
    sample.write_text('{"1":10,"2":6,"4":12}')
    await main([str(path), "--replay", str(sample)])
    stats = json.loads(capsys.readouterr().out)
    assert stats["coverage_pct"] == 75
    assert stats["median_error_pct"] == 25
    assert stats["over_20"] == 1
    assert stats["hltb_remaining"] == 1
    assert db.by_appid(conn, 4).hours is None


async def test_800_games_with_and_without_igdb():
    from backlog.sources.steam import OwnedGame, StoreMeta
    from tests.test_sync import store

    async def lookup(ids):
        return {i: 12 for i in ids if i % 20 >= 3}

    ids = range(1, 801)
    for enabled in (False, True):
        conn = db.connect(":memory:")
        stub = Stub(owned=[OwnedGame(i, f"Game {i}", 0) for i in ids],
                    hltb=Match("Game", 12), store=store(80),
                    meta_items={i: StoreMeta("description", "https://fixture.invalid/a") for i in ids})
        sources = stub.sources()
        sources.igdb = lookup if enabled else None
        progress = sync.Progress()
        await sync.sync_all(conn, sources, {}, progress)
        assert progress.done == 800
        assert stub.calls["hltb"] == (120 if enabled else 800)
        if enabled:
            assert progress.metrics["igdb"].calls == 4
        assert all(game.hours == 12 for game in db.all_games(conn))
        conn.close()


async def test_compare_both_search_modes(tmp_path, monkeypatch, capsys):
    import json
    from backlog.compare_igdb import main
    from backlog.sources import hltb, record_request

    async def search(self, title, appid):
        record_request()
        return Match(title, 8)

    monkeypatch.setattr(hltb.HltbClient, "search", search)
    path = tmp_path / "db"
    conn = db.connect(path)
    for i in (1, 2):
        db.save(conn, Game("Game", steam_appid=i))
    sample = tmp_path / "sample"
    sample.write_text('{"1":8}')
    await main([str(path), "--replay", str(sample), "--live-hltb"])
    result = json.loads(capsys.readouterr().out)
    assert result["baseline"]["requests"] == 2
    assert result["fallback"]["requests"] == 1
    assert result["combined_hits"] == 2


import json
from pathlib import Path

from backlog.sources import igdb

FX = Path(__file__).parent / "fixtures"


def test_parse_search_one_row_per_platform():
    rows = json.loads((FX / "igdb_search.json").read_text())
    c = igdb.parse_search(rows, steam_source=1)
    city = [x for x in c if x.title == "Batman: Arkham City"]
    assert [x.platform for x in city] == ["PC", "PS3", "X360"]
    assert city[0].steam_appid == 57400 and city[1].steam_appid is None
    assert city[0].year == 2011
    assert city[0].cover_url == "https://images.igdb.com/igdb/image/upload/t_cover_big/co1abc.jpg"
    assert city[0].thumb_url == "https://images.igdb.com/igdb/image/upload/t_thumb/co1abc.jpg"
    goty = next(x for x in c if x.title.endswith("Game of the Year Edition") and x.platform == "PC")
    assert goty.steam_appid == 200260


def test_parse_search_tolerates_missing_fields():
    assert igdb.parse_search([{"id": 5, "name": "Bare"}], steam_source=1) == []
    c = igdb.parse_search([{"id": 5, "name": "Bare", "platforms": [{"id": 52, "name": "Arcade"}]}], steam_source=1)
    assert c == [igdb.Candidate("Bare", None, "Arcade", None, None, None)]
