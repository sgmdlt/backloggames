"""Transfer shared Steam metadata between local installations."""
import argparse
from collections import Counter
import csv
from contextlib import closing
from datetime import datetime
import json
import math
import sqlite3
import sys
from pathlib import Path

from backlog import db
from backlog.models import Game, STEAM_DATASET_SOURCE, dataset_title_key
from backlog.sources.steam import complete_minimum


def valid_appid(value: object) -> bool:
    return type(value) is int and 0 < value < 2**32


def valid_hours(value: object) -> bool:
    if type(value) is int:
        return 0 < value <= sys.float_info.max
    return type(value) is float and math.isfinite(value) and value > 0


def parse(row: dict) -> Game:
    appid = row.get("steam_appid")
    if not valid_appid(appid):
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
        if (not valid_hours(hours)
                or source not in ("hltb", "igdb", STEAM_DATASET_SOURCE)
                or (source != "igdb" and (not isinstance(name, str) or not name.strip()))):
            raise ValueError("Invalid main story duration")
        game.hours_auto, game.hours_source = hours, source
        game.hltb_name = name if source != "igdb" else None
    if (score := row.get("steam_score")) is not None:
        if type(score) is not int or not 1 <= score <= 100:
            raise ValueError("Invalid Steam Metacritic rating")
        game.score_auto, game.score_source = score, "steam"
    return game


def convert_steam_hours(source: Path, snapshot: Path) -> dict[str, int]:
    counts: Counter[str] = Counter(invalid_appid=0, invalid_hours=0, missing_title=0,
                                   conflicting_appids=0, duplicate_rows=0)
    entries: dict[int, tuple[str, float]] = {}
    conflicts: set[int] = set()
    with source.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream)
        if not {"id", "name", "to_beat_main"}.issubset(rows.fieldnames or []):
            raise ValueError("Expected Steam Games Dataset columns: id, name, to_beat_main")
        for row in rows:
            raw_id = (row["id"] or "").strip()
            if not raw_id.isascii() or not raw_id.isdecimal() or len(raw_id) > 10 or not valid_appid(int(raw_id)):
                counts["invalid_appid"] += 1
                continue
            appid = int(raw_id)
            try:
                hours = float(row["to_beat_main"] or "")
            except ValueError:
                hours = 0
            if not valid_hours(hours):
                counts["invalid_hours"] += 1
                continue
            name = (row["name"] or "").strip()
            key = dataset_title_key(name)
            if not key or key == raw_id:
                counts["missing_title"] += 1
                continue
            if appid in entries:
                previous_name, previous_hours = entries[appid]
                if (dataset_title_key(previous_name), previous_hours) != (key, hours):
                    conflicts.add(appid)
                else:
                    counts["duplicate_rows"] += 1
            else:
                entries[appid] = (name, hours)
    with snapshot.open("x", encoding="utf8") as out:
        for appid, (name, hours) in entries.items():
            if appid not in conflicts:
                print(json.dumps(dict(steam_appid=appid, hltb_name=name, hours_auto=hours,
                                      hours_source=STEAM_DATASET_SOURCE), ensure_ascii=False), file=out)
    counts["conflicting_appids"] = len(conflicts)
    counts["accepted"] = len(entries) - len(conflicts)
    return dict(counts)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["import", "export", "convert-steam-hours"])
    parser.add_argument("database", type=Path)
    parser.add_argument("snapshot", type=Path)
    args = parser.parse_args(argv)
    if args.action == "convert-steam-hours":
        print(json.dumps(convert_steam_hours(args.database, args.snapshot), ensure_ascii=False))
        return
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
