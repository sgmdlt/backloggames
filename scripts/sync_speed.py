"""Offline 800-game Sync comparison. Set PYTHONPATH to the revision under test."""
import asyncio
from pathlib import Path
import sys
import tempfile
import time

from backlog import db, sync
from backlog.sources import Match
from backlog.sources.steam import OwnedGame, StoreMeta
from tests.test_sync import Stub, store


async def run(root: Path, coverage: int):
    path = root / "db"
    if coverage:
        from backlog.seed import main
        snapshot = root / "snapshot"
        with snapshot.open("w") as out:
            for i in range(1, coverage + 1):
                print('{"steam_appid":%d,"hours_auto":12,"steam_score":80,"hltb_name":"Game",'
                      '"requirements_min":"Processor: CPU Memory: 4 GB RAM Graphics: GPU",'
                      '"requirements_checked_at":"2026-01-01T00:00:00Z"}' % i, file=out)
        main(["import", str(path), str(snapshot)])
    conn = db.connect(path)
    ids = range(1, 801)
    for phase in ("cold", "repeat"):
        def info():
            value = store(80)
            value.requirements_min = "Processor: CPU Memory: 4 GB RAM Graphics: GPU"
            return value

        stub = Stub(owned=[OwnedGame(i, f"Game {i}", 0) for i in ids],
                    store=info(), hltb=Match("Game", 12), meta=Match("Game", 80),
                    meta_items={i: StoreMeta("description", "https://fixture.invalid/a") for i in ids})
        sources = stub.sources()

        async def batch(page):
            stub.calls["details"] = stub.calls.get("details", 0) + 1
            return {appid: info() for appid in page if appid % 4}

        if hasattr(sources, "details"):
            sources.details = batch
        start = time.monotonic()
        def ready(urls):
            print(phase, "ready", round(time.monotonic() - start, 3), end=" ")
        await sync.sync_all(conn, sources, {}, sync.Progress(), prefetch=ready)
        print("elapsed", round(time.monotonic() - start, 3), stub.calls)
        games = db.all_games(conn)
        assert len(games) == 800 and all(
            (g.hours, g.score, g.requirements_min) == (12, 80, "Processor: CPU Memory: 4 GB RAM Graphics: GPU") for g in games)
    conn.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        asyncio.run(run(Path(directory), int(sys.argv[1])))
