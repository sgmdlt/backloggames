import csv
import sqlite3
from pathlib import Path

from backlog import db
from backlog.models import Game, clean_title


def _key(title: str) -> str:
    return clean_title(title).casefold()


def import_csv(conn: sqlite3.Connection, csv_path: Path) -> int:
    existing = {_key(g.title): g for g in db.all_games(conn, "backlog")}
    rows = list(csv.DictReader(csv_path.open(encoding="utf-8")))
    for r in rows:
        g = existing.get(_key(r["Title"])) or Game(clean_title(r["Title"]))
        g.hype = r["Hype"] or None
        g.hours_override = float(r["Time to complete"]) if r["Time to complete"] else None
        g.score_override = int(r["Metascore"]) if r["Metascore"] else None
        g.started_override = True if r["Already started?"] == "Yes" else None
        db.save(conn, g)
    return len(rows)
