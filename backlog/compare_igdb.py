"""Compare IGDB to cached HLTB values without modifying the shared catalogue."""
import argparse
import asyncio
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import statistics
import time

from backlog.config import read_env
from backlog.sources import igdb


async def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--replay", type=Path, help="Offline JSON object mapping Steam AppID to hours")
    parser.add_argument("--limit", type=int)
    args = parser.parse_args(argv)
    with closing(sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        fields = {row[1] for row in conn.execute("PRAGMA table_info(games)")}
        baseline = "hours_auto" if "hours_source" not in fields else (
            "CASE WHEN coalesce(hours_source,'hltb')='hltb' THEN hours_auto END")
        reference = dict(conn.execute(f"SELECT steam_appid, {baseline} FROM games "
                                      "WHERE steam_appid > 0 ORDER BY steam_appid LIMIT ?",
                                      (args.limit if args.limit is not None else -1,)))
        row = conn.execute("SELECT value FROM user_settings JOIN users ON user_id=users.id "
                           "WHERE profile='me' AND key='keys'").fetchone()
    if not reference:
        parser.error("No Steam games")
    ids = list(reference)
    client = None
    start = time.monotonic()
    if args.replay:
        values = json.loads(args.replay.read_text())
        hits = {i: h for i in ids if type(h := values.get(str(i))) in (float, int) and math.isfinite(h) and h > 0}
    else:
        saved = json.loads(row[0]) if row else {}
        env = read_env()
        key = saved.get("twitch_client_id") or env.get("TWITCH_CLIENT_ID")
        secret = saved.get("twitch_client_secret") or env.get("TWITCH_CLIENT_SECRET")
        if not key or not secret:
            parser.error("Set TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET or supply --replay")
        client = igdb.Client(key, secret)
        hits = {}
        try:
            for offset in range(0, len(ids), igdb.BATCH):
                hits.update(await client.lookup(ids[offset:offset + igdb.BATCH]))
        except RuntimeError:
            parser.error("IGDB lookup failed. No partial comparison reported.")
    elapsed = time.monotonic() - start
    errors = [abs(hits[i] - h) / h * 100 for i, h in reference.items() if h and i in hits]
    large = sum(e > 20 for e in errors)
    print(json.dumps(dict(mode="live" if client else "replay", games=len(ids),
                          hltb_known=sum(bool(h) for h in reference.values()),
                          igdb_hits=len(hits), coverage_pct=round(100 * len(hits) / len(ids), 2),
                          hltb_remaining=len(ids) - len(hits), compared=len(errors),
                          median_error_pct=round(statistics.median(errors), 2) if errors else None,
                          over_20=large, over_20_pct=round(100 * large / len(errors), 2) if errors else None,
                          requests=client.requests if client else 0,
                          seconds=round(elapsed, 3) if client else None), indent=2))


if __name__ == "__main__":
    asyncio.run(main())
