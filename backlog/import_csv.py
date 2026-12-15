import csv
import sqlite3
from pathlib import Path

from backlog import db
from backlog.models import Game, clean_title


def _key(title: str) -> str:
    return clean_title(title).casefold()


def import_csv(conn: sqlite3.Connection, csv_path: Path) -> int:
    """One-time import. Only fills fields that are still empty, so re-importing never undoes UI edits."""
    existing = {_key(g.title): g for g in db.all_games(conn)}
    rows = list(csv.DictReader(csv_path.open(encoding="utf-8")))
    for r in rows:
        g = existing.get(_key(r["Title"])) or Game(clean_title(r["Title"]))
        if g.hype is None:
            g.hype = r["Hype"] or None
        if g.hours_override is None and r["Time to complete"]:
            g.hours_override = float(r["Time to complete"])
        if g.score_override is None and r["Metascore"]:
            g.score_override = int(r["Metascore"])
        if g.started_override is None and r["Already started?"] == "Yes":
            g.started_override = True
        db.save(conn, g)
    return len(rows)
