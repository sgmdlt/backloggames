import json
import sqlite3
from dataclasses import asdict, fields
from pathlib import Path
from typing import Any

from backlog.models import Game, ListName

_COLS = [f.name for f in fields(Game) if f.name != "id"]
_BOOLS = {"started_override", "released", "gfn", "auto_status"}


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    cols = ", ".join(f"{c} UNIQUE" if c == "steam_appid" else c for c in _COLS)
    conn.execute(f"CREATE TABLE IF NOT EXISTS games (id INTEGER PRIMARY KEY, {cols})")
    existing = {r["name"] for r in conn.execute("PRAGMA table_info(games)")}
    for c in _COLS:
        if c not in existing:
            conn.execute(f"ALTER TABLE games ADD COLUMN {c}")
    conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
    return conn


def _row(r: sqlite3.Row) -> Game:
    d = dict(r)
    for k in _BOOLS:
        if d[k] is not None:
            d[k] = bool(d[k])
    return Game(**d)


def save(conn: sqlite3.Connection, g: Game) -> Game:
    values = [asdict(g)[c] for c in _COLS]
    if g.id is None:
        cur = conn.execute(
            f"INSERT INTO games ({', '.join(_COLS)}) VALUES ({', '.join('?' * len(_COLS))})", values
        )
        g.id = cur.lastrowid
    else:
        conn.execute(f"UPDATE games SET {', '.join(f'{c}=?' for c in _COLS)} WHERE id=?", [*values, g.id])
    conn.commit()
    return g


def update_fields(conn: sqlite3.Connection, g: Game, names: list[str]) -> Game:
    """Write only the given columns of g, leaving the rest of the row as stored."""
    d = asdict(g)
    conn.execute(f"UPDATE games SET {', '.join(f'{n}=?' for n in names)} WHERE id=?", [*(d[n] for n in names), g.id])
    conn.commit()
    fresh = get(conn, g.id) if g.id is not None else None
    assert fresh is not None
    return fresh


def get(conn: sqlite3.Connection, game_id: int) -> Game | None:
    r = conn.execute("SELECT * FROM games WHERE id=?", (game_id,)).fetchone()
    return _row(r) if r else None


def by_appid(conn: sqlite3.Connection, appid: int) -> Game | None:
    r = conn.execute("SELECT * FROM games WHERE steam_appid=?", (appid,)).fetchone()
    return _row(r) if r else None


def all_games(conn: sqlite3.Connection, list_name: ListName | None = None) -> list[Game]:
    if list_name is None:
        rows = conn.execute("SELECT * FROM games ORDER BY id").fetchall()
    else:
        rows = conn.execute("SELECT * FROM games WHERE list=? ORDER BY id", (list_name,)).fetchall()
    return [_row(r) for r in rows]


def delete(conn: sqlite3.Connection, game_id: int) -> None:
    conn.execute("DELETE FROM games WHERE id=?", (game_id,))
    conn.commit()


def get_setting(conn: sqlite3.Connection, key: str, default: Any) -> Any:
    r = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(r["value"]) if r else default


def set_setting(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, json.dumps(value)))
    conn.commit()
