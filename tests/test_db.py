from pathlib import Path

import pytest

from backlog import db
from backlog.import_csv import import_csv
from backlog.models import Game

CSV = Path(__file__).parent.parent / "games backlog.csv"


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


def test_import_csv(conn):
    assert import_csv(conn, CSV) == 46
    games = {g.title: g for g in db.all_games(conn, "backlog")}
    assert games["Example C"].started_override is True
    assert games["Example C"].hours_override == 8.5
    assert games["Example D"].hype is None
    assert games["Sally Face"].score_override is None


def test_import_matches_steam_title(conn):
    db.save(conn, Game("NieR:Automata", steam_appid=524220))
    import_csv(conn, CSV)
    nier = db.by_appid(conn, 524220)
    assert nier.hype == "High"
    assert len([g for g in db.all_games(conn) if "NieR" in g.title]) == 1


def test_reimport_keeps_ui_edits(conn):
    import_csv(conn, CSV)
    g = next(g for g in db.all_games(conn) if g.title == "Transistor")
    g.hours_override, g.started_override = 4, False
    db.save(conn, g)
    import_csv(conn, CSV)
    g = db.get(conn, g.id)
    assert (g.hours_override, g.started_override) == (4, False)
    assert len(db.all_games(conn)) == 46


def test_import_matches_wishlist_entry(conn):
    db.save(conn, Game("Transistor", list="wishlist"))
    import_csv(conn, CSV)
    assert len([g for g in db.all_games(conn) if g.title == "Transistor"]) == 1
