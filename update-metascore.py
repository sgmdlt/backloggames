import asyncio
import csv
import io
import re
from pathlib import Path
from urllib.parse import quote

import wreq

CSV_PATH = Path(__file__).parent / "games backlog.csv"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
DELAY_S = 1.5


def _clean_title(name: str) -> str:
    name = re.sub(r'\s+(?:19|20)\d{2}$', '', name.strip())  # strip trailing year
    return re.sub(r'[™®©:]', '', name).strip()


async def get_metascore(game_name: str) -> str | None:
    query = re.sub(r'\s+', ' ', _clean_title(game_name))
    url = f"https://www.metacritic.com/search/{quote(query)}/?page=1&category=13"
    resp = await wreq.get(url, headers={"User-Agent": UA, "Referer": "https://www.metacritic.com/"})
    if not resp.status.is_success():
        return None
    html = await resp.text()
    match = re.search(r'Metascore (\d+) out', html)
    return match.group(1) if match and match.group(1) != "0" else None


async def main() -> None:
    text = CSV_PATH.read_text(encoding="utf-8")
    reader = csv.DictReader(io.StringIO(text))
    rows = list(reader)
    fieldnames = reader.fieldnames

    for r in rows:
        if r.get("Metascore") == "0":
            r["Metascore"] = ""

    to_update = [r for r in rows if r.get("Title") and not r.get("Metascore", "").strip()]
    print(f"Found {len(rows)} games, {len(to_update)} need Metascore.\n")

    if not to_update:
        print("All games already have Metascores!")
        return

    for i, row in enumerate(to_update):
        print(f"[{i + 1}/{len(to_update)}] \"{row['Title']}\" ... ", end="", flush=True)
        try:
            score = await get_metascore(row["Title"])
            if score:
                row["Metascore"] = score
                print(score)
            else:
                print("not found")
        except Exception as err:
            print(f"error: {err}")

        if i < len(to_update) - 1:
            await asyncio.sleep(DELAY_S)

    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(rows)
    CSV_PATH.write_text(out.getvalue(), encoding="utf-8")
    print("\nDone! Updated CSV with Metascore column.")


asyncio.run(main())
