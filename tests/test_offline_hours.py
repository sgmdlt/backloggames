from backlog import db, sync
from backlog.models import Game
from backlog.seed import main
from backlog.sources import Match
from backlog.sources.steam import OwnedGame, StoreMeta
from tests.test_sync import Stub


async def test_import_csv_and_sync(tmp_path, capsys):
    source, snapshot, path = (tmp_path / name for name in ("data.csv", "seed.jsonl", "db"))
    source.write_text("id,name,to_beat_main\n"
                      "1,Matched™,4.5\n2,Base Game,9\n3,Duplicate,5\n3,Duplicate,8\n"
                      "4,Bad,nan\nnot-id,Invalid,7\n5,Personal,7\n6,Existing,6\n"
                      "7,Wishlist Game,11\n8,Wrong Wishlist,12\n")
    main(["convert-steam-hours", str(source), str(snapshot)])
    report = capsys.readouterr().out
    for key in ("conflicting_appids", "invalid_hours", "invalid_appid"):
        assert key in report

    conn = db.connect(path)
    personal = db.save(conn, Game("Personal", steam_appid=5, hours_override=2,
                                 hltb_url="https://howlongtobeat.com/game/1", hours_auto=3))
    db.save(conn, Game("Existing", steam_appid=6, hours_auto=10))
    for _ in range(2):
        main(["import", str(path), str(snapshot)])
    assert len(db.all_games(conn)) == 2
    stub = Stub(owned=[OwnedGame(i, name, 0) for i, name in enumerate(
        ("Matched", "Base Game Remastered", "Duplicate", "Bad", "Personal", "Existing"), 1)],
        wishlist=[7, 8], meta_items={7: StoreMeta("", None, name="Wishlist Game"),
                                     8: StoreMeta("", None, name="Actual Wishlist")},
        hltb=Match("Live", 13))
    await sync.sync_all(conn, stub.sources(), {}, sync.Progress())
    games = {game.steam_appid: game for game in db.all_games(conn)}
    assert games[1].hours_source == "steam_dataset"
    assert [games[i].hours for i in range(1, 9)] == [4.5, 13, 13, 13, 2, 10, 11, 13]
    assert games[5].hltb_url == personal.hltb_url and games[5].hours_auto == 3
    assert stub.calls["hltb"] == 4
