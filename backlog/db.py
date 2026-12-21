import json
import sqlite3
import time
from collections import Counter
from collections.abc import Iterable
from contextlib import closing
from dataclasses import fields
from pathlib import Path
from typing import Any

from backlog.models import Game, ListName, STEAM_DATASET_SOURCE, dataset_title_key

_COLS = [f.name for f in fields(Game) if f.name != "id"]
_BOOLS = {"started_override", "released", "gfn", "auto_status"}
_REQUIREMENTS = ("requirements_min", "requirements_recommended", "requirements_checked_at")
_SHARED = ("steam_appid", "title", "hours_auto", "hltb_name", "hours_source", "score_auto", "score_source",
           "score_name", "released", "gfn", "description", "cover_url", "store_kind", *_REQUIREMENTS)
# Results from a page chosen by a person belong only to that library.
_LINKS = {**dict.fromkeys(("hours_auto", "hltb_name", "hours_source"), "hltb_url"),
          **dict.fromkeys(("score_auto", "score_source", "score_name", "cover_url"), "score_url")}
_PERSONAL = [c for c in _COLS if c not in _SHARED or c in _LINKS]


def _column(name: str) -> str:
    if name in _LINKS:
        return f"CASE WHEN u.{_LINKS[name]} IS NULL THEN g.{name} ELSE u.{name} END AS {name}"
    return f"g.{name}" if name in _SHARED else f"u.{name}"


def _schema(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, profile TEXT UNIQUE NOT NULL)")
    conn.execute(f"""CREATE TABLE games (
        id INTEGER PRIMARY KEY, {', '.join(_SHARED)}, UNIQUE(steam_appid))""")
    conn.execute(f"""CREATE TABLE user_games (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
        game_id INTEGER NOT NULL REFERENCES games,
        {', '.join(_PERSONAL)}, UNIQUE(user_id, game_id))""")
    conn.execute("CREATE INDEX libraries_by_game ON user_games(game_id)")
    conn.execute("""CREATE TABLE user_settings (
        user_id INTEGER NOT NULL REFERENCES users ON DELETE CASCADE,
        key TEXT, value TEXT, PRIMARY KEY(user_id, key))""")
    conn.execute("""CREATE TABLE source_attempts (
        game_id INTEGER REFERENCES user_games ON DELETE CASCADE,
        source TEXT, query TEXT NOT NULL, outcome TEXT NOT NULL,
        checked_at REAL NOT NULL, retry_at REAL NOT NULL, PRIMARY KEY (game_id, source))""")


def _user(conn: sqlite3.Connection, profile: str) -> int:
    row = conn.execute("SELECT id FROM users WHERE profile=?", (profile,)).fetchone()
    if row:
        return row[0]
    uid = conn.execute("INSERT INTO users(profile) VALUES (?)", (profile,)).lastrowid
    assert uid is not None
    return uid


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _import(conn: sqlite3.Connection, old: sqlite3.Connection, profile: str) -> None:
    uid = _user(conn, profile)
    prefix = "legacy_" if conn is old else ""
    tables = _tables(old)
    if prefix + "settings" in tables:
        for row in old.execute(f"SELECT key,value FROM {prefix}settings"):
            conn.execute("INSERT INTO user_settings VALUES (?,?,?)", (uid, *row))
    for row in old.execute(f"SELECT * FROM {prefix}games ORDER BY id"):
        game = Game(**{k: row[k] for k in _COLS if k in row.keys()})
        _insert(conn, uid, game, row["id"] if conn is old else None)
        if prefix + "source_attempts" in tables:
            for attempt in old.execute(
                f"SELECT source,query,outcome,checked_at,retry_at FROM {prefix}source_attempts WHERE game_id=?",
                (row["id"],),
            ):
                conn.execute("INSERT INTO source_attempts VALUES (?,?,?,?,?,?)", (game.id, *attempt))


def _initialize(conn: sqlite3.Connection, directory: Path | None) -> None:
    tables = _tables(conn)
    if "users" in tables:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(games)")}
        for name in (*_REQUIREMENTS, "hours_source"):
            if name not in columns:
                conn.execute(f"ALTER TABLE games ADD COLUMN {name} TEXT")
        library_columns = {row["name"] for row in conn.execute("PRAGMA table_info(user_games)")}
        if "hours_source" not in library_columns:
            conn.execute("ALTER TABLE user_games ADD COLUMN hours_source TEXT")
        if "hw_context" not in library_columns:
            conn.execute("ALTER TABLE user_games ADD COLUMN hw_context TEXT")
        return
    legacy = tables & {"games", "settings", "source_attempts"}
    for name in legacy:
        conn.execute(f"ALTER TABLE {name} RENAME TO legacy_{name}")
    _schema(conn)
    if "games" in legacy:
        _import(conn, conn, "me")
    for name in legacy:
        conn.execute(f"DROP TABLE legacy_{name}")
    if directory:
        for path in sorted(directory.glob("*.db")):
            if path.stem.isdecimal():
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as old:
                    old.row_factory = sqlite3.Row
                    _import(conn, old, path.stem)


def connect(path: str | Path, profile: str = "me") -> sqlite3.Connection:
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            directory = Path(path).resolve().parent / "profiles" if str(path) != ":memory:" else None
            _initialize(conn, directory)
            uid = _user(conn, profile)
        # FastAPI workers and sync share this connection. A Python callback inside
        # SQLite can deadlock on the GIL while another thread waits for SQLite.
        # Keep the profile local to the connection and resolve it entirely in SQL.
        conn.execute(f"CREATE TEMP VIEW current_user AS SELECT {int(uid)} AS id")
        cols = ", ".join(map(_column, _COLS))
        conn.execute(f"""CREATE TEMP VIEW library AS
            SELECT u.id, {cols} FROM user_games u JOIN games g ON g.id=u.game_id
            WHERE u.user_id=(SELECT id FROM current_user)""")
        return conn
    except Exception:
        conn.close()
        raise


def friends(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("""SELECT profile,value FROM users
        LEFT JOIN user_settings ON user_id=users.id AND key='name'
        WHERE profile!='me' ORDER BY profile""")
    return {profile: json.loads(value) if value else profile for profile, value in rows}


def delete_friend(conn: sqlite3.Connection, profile: str) -> None:
    with conn:
        conn.execute("DELETE FROM users WHERE profile=? AND profile!='me'", (profile,))
        _prune_manual(conn)


def _prune_manual(conn: sqlite3.Connection) -> None:
    conn.execute("""DELETE FROM games WHERE steam_appid IS NULL AND NOT EXISTS
                    (SELECT 1 FROM user_games WHERE game_id=games.id)""")


def _dataset_hours_rejection(title: str, appid: int, dataset_title: str | None) -> str | None:
    if title == str(appid):
        return "unknown_title"
    if dataset_title_key(title) != dataset_title_key(dataset_title or ""):
        return "title_mismatch"
    return None


def dataset_hours_rejections(conn: sqlite3.Connection) -> dict[str, int]:
    rejections: Counter[str] = Counter()
    for title, appid, name in conn.execute(
            "SELECT title, steam_appid, hltb_name FROM library WHERE hours_source=?",
            (STEAM_DATASET_SOURCE,)):
        if reason := _dataset_hours_rejection(title, appid, name):
            rejections[reason] += 1
    return dict(rejections)


def _row(r: sqlite3.Row) -> Game:
    d = dict(r)
    for k in _BOOLS:
        if d[k] is not None:
            d[k] = bool(d[k])
    if d["hours_source"] == STEAM_DATASET_SOURCE and _dataset_hours_rejection(
            d["title"], d["steam_appid"], d["hltb_name"]):
        d.update(hours_auto=None, hltb_name=None, hours_source=None)
    return Game(**d)


def _shared(g: Game, name: str) -> bool:
    return name in _SHARED and not (name in _LINKS and getattr(g, _LINKS[name]))


def _catalog(conn: sqlite3.Connection, g: Game) -> int:
    existing = conn.execute("SELECT * FROM games WHERE steam_appid=?", (g.steam_appid,)).fetchone()
    names = [c for c in _SHARED if _shared(g, c)]
    if existing:
        # A second library may fill gaps, never replace a known result with a placeholder.
        missing = [c for c in names if existing[c] is None and getattr(g, c) is not None]
        if existing["hours_auto"] is not None:
            missing = [c for c in missing if c not in ("hours_source", "hltb_name")]
        for c in ("description", "cover_url"):
            if c in names and existing[c] == "" and getattr(g, c):
                missing.append(c)
        if existing["title"] == str(g.steam_appid) and g.title != existing["title"]:
            missing.append("title")
        _update(conn, "games", existing["id"], g, missing)
        return existing["id"]
    cur = conn.execute(f"INSERT INTO games ({','.join(names)}) VALUES ({','.join('?' for _ in names)})",
                       [getattr(g, c) for c in names])
    assert cur.lastrowid is not None
    return cur.lastrowid


def _insert(conn: sqlite3.Connection, uid: int, g: Game, old_id: int | None = None) -> None:
    catalog_id = _catalog(conn, g)
    values = [getattr(g, c) if not _shared(g, c) else None for c in _PERSONAL]
    cur = conn.execute(f"""INSERT INTO user_games (id,user_id,game_id,{','.join(_PERSONAL)})
                           VALUES (?,?,?,{','.join('?' for _ in values)})""",
                       (old_id, uid, catalog_id, *values))
    g.id = cur.lastrowid


def _update(conn: sqlite3.Connection, table: str, row_id: int, g: Game, names: list[str]) -> None:
    if names:
        assignments = ", ".join(f"{c}=?" for c in names)
        conn.execute(f"UPDATE {table} SET {assignments} WHERE id=?", [*(getattr(g, c) for c in names), row_id])


def _write(conn: sqlite3.Connection, g: Game, names: list[str]) -> None:
    assert g.id is not None
    row = conn.execute("SELECT game_id FROM user_games WHERE id=? AND user_id=(SELECT id FROM current_user)",
                       (g.id,)).fetchone()
    if not row:
        return
    shared = [c for c in names if _shared(g, c)]
    local = [c for c in names if c in _PERSONAL and c not in shared]
    if "steam_appid" in shared:
        # Steam recognized a previously manual entry. Keep its personal row and links.
        target = _catalog(conn, g)
        conn.execute("UPDATE user_games SET game_id=? WHERE id=?", (target, g.id))
        _prune_manual(conn)
    else:
        _update(conn, "games", row["game_id"], g, shared)
    _update(conn, "user_games", g.id, g, local)


def save(conn: sqlite3.Connection, g: Game, *, commit: bool = True) -> Game:
    try:
        if g.id is None:
            uid = conn.execute("SELECT id FROM current_user").fetchone()[0]
            _insert(conn, uid, g)
        else:
            current = get(conn, g.id)
            if current is None:
                raise ValueError("Game is not in this library")
            _write(conn, g, [c for c in _COLS if getattr(current, c) != getattr(g, c)])
        if commit:
            conn.commit()
    except Exception:
        if commit:
            conn.rollback()
        raise
    assert g.id is not None
    return get(conn, g.id) or g


def update_fields(conn: sqlite3.Connection, g: Game, names: list[str]) -> Game:
    """Write only the given columns of g, leaving the rest of the row as stored."""
    update_many(conn, [(g, names)])
    fresh = get(conn, g.id) if g.id is not None else None
    assert fresh is not None
    return fresh


def update_many(conn: sqlite3.Connection, updates: Iterable[tuple[Game, list[str]]]) -> None:
    with conn:
        for game, names in updates:
            _write(conn, game, names)


def get(conn: sqlite3.Connection, game_id: int) -> Game | None:
    r = conn.execute("SELECT * FROM library WHERE id=?", (game_id,)).fetchone()
    return _row(r) if r else None


def by_appid(conn: sqlite3.Connection, appid: int) -> Game | None:
    r = conn.execute("SELECT * FROM library WHERE steam_appid=?", (appid,)).fetchone()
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
    return [_row(row) for row in conn.execute(f"SELECT * FROM library{where} ORDER BY id", params)]


def game_identities(conn: sqlite3.Connection) -> dict[int, tuple[int | None, str, str]]:
    return {row["id"]: (row["steam_appid"], row["title"], row["platform"])
            for row in conn.execute("SELECT id, steam_appid, title, platform FROM library")}


def delete(conn: sqlite3.Connection, game_id: int) -> None:
    with conn:
        conn.execute("DELETE FROM user_games WHERE id=? AND user_id=(SELECT id FROM current_user)", (game_id,))
        _prune_manual(conn)


def retry_pending(conn: sqlite3.Connection, game_id: int, source: str, query: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM source_attempts WHERE game_id IN (SELECT id FROM library WHERE id=?) AND source=? AND query=? AND retry_at>?",
        (game_id, source, query, time.time()),
    ).fetchone() is not None


def source_outcome(conn: sqlite3.Connection, game_id: int, source: str) -> str | None:
    attempt = conn.execute(
        "SELECT outcome FROM source_attempts WHERE game_id IN (SELECT id FROM library WHERE id=?) AND source=?",
        (game_id, source),
    ).fetchone()
    return attempt[0] if attempt else None


def record_attempt(conn: sqlite3.Connection, game_id: int, source: str, query: str,
                   outcome: str | None, delay: float = 0) -> None:
    with conn:
        if outcome is None:
            conn.execute("DELETE FROM source_attempts WHERE game_id IN (SELECT id FROM library WHERE id=?) AND source=?", (game_id, source))
        else:
            now = time.time()
            conn.execute(
                """INSERT OR REPLACE INTO source_attempts
                   SELECT id, ?, ?, ?, ?, ? FROM library WHERE id=?""",
                (source, query, outcome, now, now + delay, game_id),
            )


def get_setting(conn: sqlite3.Connection, key: str, default: Any) -> Any:
    r = conn.execute("SELECT value FROM user_settings WHERE user_id=(SELECT id FROM current_user) AND key=?", (key,)).fetchone()
    return json.loads(r["value"]) if r else default


def set_setting(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute("INSERT OR REPLACE INTO user_settings VALUES ((SELECT id FROM current_user), ?, ?)", (key, json.dumps(value)))
    conn.commit()


def reset_verdicts(conn: sqlite3.Connection, platforms: Iterable[str]) -> None:
    with conn:
        conn.execute("UPDATE user_games SET hw_verdict=NULL, hw_reason=NULL, hw_context=NULL WHERE user_id=(SELECT id FROM current_user)")
        conn.executemany("DELETE FROM user_settings WHERE user_id=(SELECT id FROM current_user) AND key=?",
                         [(f"emu:{p}",) for p in platforms])


def seed_catalog(conn: sqlite3.Connection, games: Iterable[Game]) -> None:
    """Merge trusted public metadata without creating library entries."""
    with conn:
        for game in games:
            existing = conn.execute("SELECT * FROM games WHERE steam_appid=?", (game.steam_appid,)).fetchone()
            if existing:
                names = []
                if existing["hours_auto"] is None and game.hours_auto is not None:
                    names.extend(("hours_auto", "hltb_name", "hours_source"))
                if existing["score_auto"] is None and game.score_auto is not None:
                    names.extend(("score_auto", "score_source", "score_name"))
                if existing["requirements_checked_at"] is None and game.requirements_checked_at:
                    names.extend(_REQUIREMENTS)
                _update(conn, "games", existing["id"], game, names)
            elif game.hours_auto or game.requirements_checked_at or game.score_auto:
                _catalog(conn, game)
