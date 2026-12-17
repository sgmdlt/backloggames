import sqlite3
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
