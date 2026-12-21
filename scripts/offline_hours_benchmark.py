"""Compare two cold Sync runs on 800 Steam IDs using saved titles and stub sources."""
import argparse
import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from statistics import median
import tempfile

from backlog import db, sync
from backlog.seed import convert_steam_hours, main as seed
from backlog.sources import Match
from backlog.sources.steam import OwnedGame, StoreMeta
from tests.test_sync import Stub, store


async def benchmark(database: Path, csv: Path) -> dict:
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as original:
        columns = {row[1] for row in original.execute("PRAGMA table_info(games)")}
        hours = ("CASE WHEN coalesce(hours_source, 'hltb') = 'hltb' THEN hours_auto END"
                 if "hours_source" in columns else "hours_auto")
        games = original.execute(f"SELECT steam_appid, title, {hours} FROM games "
                                 "WHERE steam_appid > 0 ORDER BY steam_appid LIMIT 800").fetchall()
    if len(games) != 800:
        raise ValueError("Benchmark requires 800 Steam games")
    expected = {appid: hours for appid, _, hours in games if hours and hours > 0}
    result = {}
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        snapshot = root / "seed.jsonl"
        result["csv"] = convert_steam_hours(csv, snapshot)
        seeded_ids = {json.loads(line)["steam_appid"] for line in snapshot.read_text().splitlines()}
        for label in ("baseline", "seeded"):
            path = root / label
            if label == "seeded":
                seed(["import", str(path), str(snapshot)])
            stub = Stub(owned=[OwnedGame(i, title, 0) for i, title, _ in games], store=store(80),
                        meta_items={i: StoreMeta("Description", None, name=title) for i, title, _ in games})
            sources = stub.sources()
            sources.hardware = None

            async def lookup(title: str, appid: int | None = None) -> Match | None:
                value = expected.get(appid) if appid is not None else None
                return Match(title, value) if value is not None else None

            sources.hltb = lookup
            progress = sync.Progress()
            with closing(db.connect(path)) as conn:
                await sync.sync_all(conn, sources, {}, progress)
                library = db.all_games(conn)
            imported = [g for g in library if g.hours_source == "steam_dataset"]
            calls = progress.metrics["hltb"].calls
            result[label] = dict(ready_seconds=round(progress.ready, 3),
                                 elapsed_seconds=round(progress.elapsed, 3),
                                 hltb_lookups=calls,
                                 gate_model_seconds=max(0, calls - 1) * sync.HLTB_DELAY_S,
                                 dataset_hours=len(imported),
                                 with_hours=sum(g.hours is not None for g in library))
            if label == "seeded":
                comparisons = [(abs(g.hours_auto - expected[g.steam_appid]), expected[g.steam_appid])
                               for g in imported if g.hours_auto is not None and g.steam_appid in expected]
                result["validation"] = dict(
                    dataset_ids_in_sample=sum(i in seeded_ids for i, _, _ in games),
                    rejected_titles=sum(i in seeded_ids for i, _, _ in games) - len(imported),
                    compared=len(comparisons),
                    median_absolute_hours=round(median(diff for diff, _ in comparisons), 3) if comparisons else None,
                    median_relative_pct=round(median(diff / h * 100 for diff, h in comparisons), 2) if comparisons else None,
                    over_20_pct_count=sum(diff / h > .2 for diff, h in comparisons))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("csv", type=Path)
    cli = parser.parse_args()
    print(json.dumps(asyncio.run(benchmark(cli.database, cli.csv)), indent=2))
