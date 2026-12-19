import json
import time
import sqlite3
from collections.abc import Iterable
from dataclasses import fields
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
    conn.execute("""CREATE TABLE IF NOT EXISTS source_attempts (
        game_id INTEGER, source TEXT, query TEXT NOT NULL, outcome TEXT NOT NULL,
        checked_at REAL NOT NULL, retry_at REAL NOT NULL, PRIMARY KEY (game_id, source)
    )""")
    return conn


def _row(r: sqlite3.Row) -> Game:
    d = dict(r)
    for k in _BOOLS:
        if d[k] is not None:
            d[k] = bool(d[k])
    return Game(**d)


def save(conn: sqlite3.Connection, g: Game, *, commit: bool = True) -> Game:
    values = [getattr(g, c) for c in _COLS]
    if g.id is None:
        cur = conn.execute(
            f"INSERT INTO games ({', '.join(_COLS)}) VALUES ({', '.join('?' * len(_COLS))})", values
        )
        g.id = cur.lastrowid
    else:
        conn.execute(f"UPDATE games SET {', '.join(f'{c}=?' for c in _COLS)} WHERE id=?", [*values, g.id])
    if commit:
        conn.commit()
    return g


def update_fields(conn: sqlite3.Connection, g: Game, names: list[str]) -> Game:
    """Write only the given columns of g, leaving the rest of the row as stored."""
    update_many(conn, [(g, names)])
    fresh = get(conn, g.id) if g.id is not None else None
    assert fresh is not None
    return fresh


def update_many(conn: sqlite3.Connection, updates: Iterable[tuple[Game, list[str]]]) -> None:
    with conn:
        for game, names in updates:
            conn.execute(f"UPDATE games SET {', '.join(f'{n}=?' for n in names)} WHERE id=?",
                         [*(getattr(game, n) for n in names), game.id])


def get(conn: sqlite3.Connection, game_id: int) -> Game | None:
    r = conn.execute("SELECT * FROM games WHERE id=?", (game_id,)).fetchone()
    return _row(r) if r else None


def by_appid(conn: sqlite3.Connection, appid: int) -> Game | None:
    r = conn.execute("SELECT * FROM games WHERE steam_appid=?", (appid,)).fetchone()
    return _row(r) if r else None


def all_games(conn: sqlite3.Connection, list_name: ListName | None = None, *,
              status: str | None = None, nohype: bool = False) -> list[Game]:
    filters, params = [], []
    if list_name is not None:
        filters.append("list=?")
        params.append(list_name)
    if status is not None:
        filters.append("status=?")
        params.append(status)
    if nohype:
        filters.append("hype IS NULL")
    where = " WHERE " + " AND ".join(filters) if filters else ""
    return [_row(row) for row in conn.execute(f"SELECT * FROM games{where} ORDER BY id", params)]


def game_identities(conn: sqlite3.Connection) -> dict[int, tuple[int | None, str, str]]:
    return {row["id"]: (row["steam_appid"], row["title"], row["platform"])
            for row in conn.execute("SELECT id, steam_appid, title, platform FROM games")}


def delete(conn: sqlite3.Connection, game_id: int) -> None:
    with conn:
        conn.execute("DELETE FROM games WHERE id=?", (game_id,))
        conn.execute("DELETE FROM source_attempts WHERE game_id=?", (game_id,))


def retry_pending(conn: sqlite3.Connection, game_id: int, source: str, query: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM source_attempts WHERE game_id=? AND source=? AND query=? AND retry_at>?",
        (game_id, source, query, time.time()),
    ).fetchone() is not None


def record_attempt(conn: sqlite3.Connection, game_id: int, source: str, query: str,
                   outcome: str | None, delay: float = 0) -> None:
    with conn:
        if outcome is None:
            conn.execute("DELETE FROM source_attempts WHERE game_id=? AND source=?", (game_id, source))
        else:
            now = time.time()
            conn.execute(
                """INSERT OR REPLACE INTO source_attempts
                   SELECT id, ?, ?, ?, ?, ? FROM games WHERE id=?""",
                (source, query, outcome, now, now + delay, game_id),
            )


def get_setting(conn: sqlite3.Connection, key: str, default: Any) -> Any:
    r = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(r["value"]) if r else default


def set_setting(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, json.dumps(value)))
    conn.commit()
