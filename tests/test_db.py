import multiprocessing
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import fields

import pytest

from backlog import db
from backlog.models import Game



@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "t.db")


def test_save_roundtrip(conn):
    g = db.save(conn, Game("Hades", steam_appid=1145360, started_override=True, hours_auto=23.5))
    assert g.id is not None
    assert db.get(conn, g.id) == g
    assert db.by_appid(conn, 1145360) == g


def test_save_updates_existing(conn):
    g = db.save(conn, Game("Hades"))
    g.hype = "High"
    db.save(conn, g)
    assert [x.hype for x in db.all_games(conn)] == ["High"]


def test_delete(conn):
    g = db.save(conn, Game("Hades"))
    db.delete(conn, g.id)
    assert db.all_games(conn) == []


def test_settings_roundtrip(conn):
    assert db.get_setting(conn, "w", {"x": 0}) == {"x": 0}
    db.set_setting(conn, "w", {"a": 1})
    assert db.get_setting(conn, "w", None) == {"a": 1}



def test_connect_adds_missing_columns(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    new = ("id", "description", "cover_url", "hltb_url", "score_url")
    old.execute(f"CREATE TABLE games (id INTEGER PRIMARY KEY, {', '.join(f.name for f in fields(Game) if f.name not in new)})")
    old.execute("INSERT INTO games (title, list, status, platform) VALUES ('Hades', 'backlog', 'done', 'PC')")
    old.commit()
    g = db.all_games(db.connect(path))[0]
    assert (g.title, g.status, g.description) == ("Hades", "done", None)
    g.description, g.hltb_url = "text", "url"
    db.save(db.connect(path), g)
    assert db.all_games(db.connect(path)) == [g]


def _render_during_enrichment():
    # FastAPI renders the table in a worker while the event loop publishes sync results.
    conn = db.connect(":memory:", "friend")
    for i in range(100):
        db.save(conn, Game(str(i), steam_appid=i))
    start = threading.Barrier(2)

    def render():
        start.wait()
        for _ in range(60):
            assert len(db.all_games(conn)) == 100

    with ThreadPoolExecutor(max_workers=1) as pool:
        rendering = pool.submit(render)
        start.wait()
        for i in range(500):
            game = db.by_appid(conn, i % 100)
            game.description = str(i)
            db.update_many(conn, [(game, ["description"])])
        rendering.result()
    assert db.by_appid(conn, 99).description == "499"
    conn.close()


def test_table_reads_and_enrichment_finish_on_shared_connection():
    # A deadlock can hold the GIL, so enforce the timeout from a separate process.
    worker = multiprocessing.get_context("spawn").Process(target=_render_during_enrichment)
    worker.start()
    worker.join(8)
    if worker.is_alive():
        worker.kill()
        worker.join()
        pytest.fail("Table rendering and enrichment deadlocked")
    assert worker.exitcode == 0
