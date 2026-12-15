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

