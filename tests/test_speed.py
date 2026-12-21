from backlog import db, sync
from backlog.sources.steam import OwnedGame
from tests.test_sync import Stub, store


async def test_sync_report(tmp_path):
    conn = db.connect(tmp_path / "db")
    progress = sync.Progress()
    stub = Stub(owned=[OwnedGame(1, "Game", 0)], store=store())
    await sync.sync_all(conn, stub.sources(), {}, progress)
    assert progress.metrics["appdetails"].calls == 1
    assert progress.elapsed >= progress.ready > 0
    await sync.sync_all(conn, stub.sources(), {}, progress)
    assert progress.metrics["appdetails"].cached == 1
    assert progress.metrics["hltb"].cached == 1


async def test_seed_requirements(tmp_path):
    from backlog.seed import main

    path = tmp_path / "db"
    data = tmp_path / "seed"
    data.write_text('{"steam_appid":1,"requirements_min":"4 GB","requirements_recommended":"8 GB","requirements_checked_at":"2026-01-01T00:00:00Z"}\n')
    main(["import", str(path), str(data)])
    conn = db.connect(path)
    assert not db.all_games(conn)
    stub = Stub(owned=[OwnedGame(1, "Game", 0), OwnedGame(2, "Other", 0)], store=store())
    await sync.sync_all(conn, stub.sources(), {}, sync.Progress())
    assert stub.calls["appdetails"] == 1
    assert db.by_appid(conn, 1).requirements_recommended == "8 GB"


async def test_seed_hours(tmp_path):
    from backlog.seed import main

    path = tmp_path / "db"
    data = tmp_path / "seed"
    data.write_text('{"steam_appid":1,"hours_auto":12.5,"hltb_name":"Game"}\n')
    main(["import", str(path), str(data)])
    conn = db.connect(path)
    stub = Stub(owned=[OwnedGame(1, "Game", 0), OwnedGame(2, "Other", 0)])
    await sync.sync_all(conn, stub.sources(), {}, sync.Progress())
    assert stub.calls["hltb"] == 1
    assert db.by_appid(conn, 1).hours == 12.5


def test_transfer(tmp_path):
    from backlog.seed import main
    from backlog.models import Game

    path, data, target = (tmp_path / name for name in ("db", "seed", "new"))
    db.save(db.connect(path), Game("Title", steam_appid=7, hours_auto=5, hltb_name="Title", score_auto=88, score_source="steam", hype="secret"))
    main(["export", str(path), str(data)])
    assert "secret" not in data.read_text()
    for _ in range(2):
        main(["import", str(target), str(data)])
    for profile in ("me", "friend"):
        conn = db.connect(target, profile)
        assert not db.all_games(conn)
        db.save(conn, Game("Title", steam_appid=7, hours_override=8 if profile == "me" else None))
        assert db.by_appid(conn, 7).hours == (8 if profile == "me" else 5)
        assert db.by_appid(conn, 7).score == 88


def test_restart(tmp_path):
    import asyncio
    import threading
    import time
    from fastapi.testclient import TestClient
    from backlog.web.app import create_app
    from tests.test_web import CFG

    path = tmp_path / "db"
    stub = Stub(owned=[OwnedGame(1, "Game", 0)], store=store())
    sources = stub.sources()
    waiting = threading.Event()

    async def slow(*args):
        waiting.set()
        await asyncio.Event().wait()

    sources.hltb = slow
    with TestClient(create_app(path, CFG, sources)) as client:
        client.post("/sync")
        assert waiting.wait(2)
        client.post("/sync")
        assert stub.calls["owned"] == 1
    with TestClient(create_app(path, CFG, stub.sources())) as client:
        for _ in range(100):
            if "Синхронизация" not in client.get("/sync/status").text:
                break
            time.sleep(.01)
        assert stub.calls["owned"] == 2
        assert stub.calls["appdetails"] == 1
    with TestClient(create_app(path, CFG, stub.sources())):
        assert stub.calls["owned"] == 2


async def test_restart_preserves_source_spacing(tmp_path):
    import time

    path = tmp_path / "db"
    starts = []

    async def owned():
        starts.append(time.monotonic())
        return []

    for _ in range(2):
        sources = Stub().sources()
        sources.owned = sync._throttled(owned, gate=sync.RateGate(.15, None, 0, key="owned"))
        await sync.sync_all(db.connect(path), sources, {}, sync.Progress())
    assert starts[1] - starts[0] >= .14


async def test_windows_batches_with_fallback(tmp_path):
    from backlog.sources import steam

    conn = db.connect(tmp_path / "db")
    stub = Stub(owned=[OwnedGame(i, f"Game{i}", 0) for i in (1, 2)], store=store())
    sources = stub.sources()
    batches = []

    async def batch(ids):
        batches.append(ids)
        specs = {"processor": "CPU", "memory": {"amount": "8", "units": "GB"}, "graphics": "GPU"}
        return steam.parse_details({"response": {"store_items": [
            {"appid": i, "name": "Game", "extra_details": {"metacritic": {"score": 93},
             "system_requirements": {"platforms": [{"platform": i, "minimum": specs}]}}}
            for i in ids]}})

    sources.details = batch
    await sync.sync_all(conn, sources, {}, sync.Progress())
    assert len(batches) == 1 and set(batches[0]) == {1, 2}
    assert stub.calls["appdetails"] == 1
    assert db.by_appid(conn, 1).score == 93
    assert "Memory: 8 GB" in db.by_appid(conn, 1).requirements_min
