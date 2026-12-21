"""Transfer shared Steam metadata between local installations."""
import argparse
from contextlib import closing
from datetime import datetime
import json
import math
import sqlite3
from pathlib import Path

from backlog import db
from backlog.models import Game
from backlog.sources.steam import complete_minimum


def parse(row: dict) -> Game:
    appid = row.get("steam_appid")
    if type(appid) is not int or not 0 < appid < 2**32:
        raise ValueError("Invalid Steam AppID")
    game = Game(str(appid), steam_appid=appid)
    checked = row.get("requirements_checked_at")
    minimum = row.get("requirements_min")
    recommended = row.get("requirements_recommended")
    if checked and minimum:
        if not isinstance(checked, str) or datetime.fromisoformat(checked).tzinfo is None:
            raise ValueError("Invalid requirements timestamp")
        if not isinstance(minimum, str) or not minimum.strip() or (
                recommended is not None and not isinstance(recommended, str)):
            raise ValueError("Invalid requirements")
        if complete_minimum(minimum):
            game.requirements_min = minimum
            game.requirements_recommended = recommended
            game.requirements_checked_at = checked
    hours, name = row.get("hours_auto"), row.get("hltb_name")
    if hours is not None:
        source = row.get("hours_source") or "hltb"
        if (type(hours) not in (int, float) or not math.isfinite(hours) or hours <= 0
                or source not in ("hltb", "igdb")
                or (source == "hltb" and (not isinstance(name, str) or not name.strip()))):
            raise ValueError("Invalid main story duration")
        game.hours_auto, game.hours_source = hours, source
        game.hltb_name = name if source == "hltb" else None
    if (score := row.get("steam_score")) is not None:
        if type(score) is not int or not 1 <= score <= 100:
            raise ValueError("Invalid Steam Metacritic rating")
        game.score_auto, game.score_source = score, "steam"
    return game


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["import", "export"])
    parser.add_argument("database", type=Path)
    parser.add_argument("snapshot", type=Path)
    args = parser.parse_args(argv)
    if args.action == "export":
        uri = args.database.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as source, args.snapshot.open("x", encoding="utf8") as out:
            source.row_factory = sqlite3.Row
            columns = {r["name"] for r in source.execute("PRAGMA table_info(games)")}
            origin = "hours_source" if "hours_source" in columns else "NULL AS hours_source"
            for row in source.execute(f"""
                    SELECT steam_appid, requirements_min, requirements_recommended,
                           requirements_checked_at, hours_auto, hltb_name, {origin},
                           CASE WHEN score_source='steam' THEN score_auto END AS steam_score
                    FROM games
                    WHERE steam_appid IS NOT NULL AND (hours_auto IS NOT NULL OR
                          (requirements_checked_at IS NOT NULL AND requirements_min IS NOT NULL))"""):
                out.write(json.dumps(dict(row), ensure_ascii=False) + "\n")
        return
    with closing(db.connect(args.database)) as conn, args.snapshot.open(encoding="utf8") as rows:
        db.seed_catalog(conn, (parse(json.loads(line)) for line in rows))


if __name__ == "__main__":
    main()
