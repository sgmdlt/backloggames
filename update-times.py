import asyncio
import csv
import io
import re
import time
from pathlib import Path

import wreq

CSV_PATH = Path(__file__).parent / "games backlog.csv"
BASE_URL = "https://howlongtobeat.com/"
DELAY_S = 1.5


def _random_ua() -> str:
    # Rotate through a handful of realistic Chrome UAs to avoid fingerprinting
    import random
    uas = [
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    ]
    return random.choice(uas)


async def _discover_search_url(ua: str) -> str | None:
    """Scrape HLTB homepage JS chunks to find the current POST search endpoint.

    Discriminator: the chunk that contains 'x-auth-token' is the search chunk.
    The fetch call in that chunk gives us the current endpoint name.
    """
    resp = await wreq.get(BASE_URL, headers={"User-Agent": ua, "Referer": BASE_URL})
    if not resp.status.is_success():
        return None
    html = await resp.text()

    chunks = re.findall(r'src=["\'](/\_next/static/chunks/[^"\']+\.js)', html)

    # Match fetch("/api/<name>", ...) — endpoint name is the capture group
    fetch_pattern = re.compile(r'fetch\s*\(\s*["\`\']/api/([a-zA-Z0-9_/-]+)["\`\']', re.IGNORECASE)

    for src in chunks:
        script_resp = await wreq.get("https://howlongtobeat.com" + src, headers={"User-Agent": ua, "Referer": BASE_URL})
        if not script_resp.status.is_success():
            continue
        js = await script_resp.text()
        if "x-auth-token" not in js:
            continue
        match = fetch_pattern.search(js)
        if match:
            path = match.group(1).split("/")[0]
            return f"api/{path}"

    return None


async def get_auth(ua: str, search_url: str | None) -> dict | None:
    """Hit the /init endpoint to get the auth token, key, and value."""
    base = search_url or "api/s"
    url = f"{BASE_URL}{base}/init?t={int(time.time() * 1000)}"
    resp = await wreq.get(url, headers={"User-Agent": ua, "Referer": BASE_URL})
    if not resp.status.is_success():
        return None
    data = await resp.json()
    auth = {"token": data.get("token")}
    for k, v in data.items():
        kl = k.lower()
        if "key" in kl:
            auth["hpKey"] = v
        elif "val" in kl:
            auth["hpVal"] = v
    return auth


async def bootstrap(ua: str) -> tuple[str, dict | None]:
    """Return (search_url, auth). Falls back to api/s if discovery fails."""
    search_url = await _discover_search_url(ua)
    auth = await get_auth(ua, search_url)
    return (search_url or "api/s"), auth


def _extract_year(name: str) -> tuple[str, str]:
    """Strip a trailing 4-digit year from a title. Returns (clean_name, year_str)."""
    m = re.search(r'\s+((?:19|20)\d{2})$', name.strip())
    if m:
        return name[:m.start()].strip(), m.group(1)
    return name, ""


async def search_game(name: str, search_url: str, auth: dict | None, ua: str) -> dict:
    clean_name, year = _extract_year(name)
    payload: dict = {
        "searchType": "games",
        "searchTerms": clean_name.strip().split(),
        "searchPage": 1,
        "size": 5,
        "searchOptions": {
            "games": {
                "userId": 0,
                "platform": "",
                "sortCategory": "popular",
                "rangeCategory": "main",
                "rangeTime": {"min": 0, "max": 0},
                "gameplay": {"perspective": "", "flow": "", "genre": "", "difficulty": ""},
                "rangeYear": {"min": year, "max": year},
                "modifier": "",
            },
            "users": {"sortCategory": "postcount"},
            "lists": {"sortCategory": "follows"},
            "filter": "",
            "sort": 0,
            "randomizer": 0,
        },
        "useCache": True,
    }
    headers = {
        "User-Agent": ua,
        "Referer": BASE_URL,
        "Origin": BASE_URL,
        "Content-Type": "application/json",
    }
    if auth:
        payload[auth["hpKey"]] = auth["hpVal"]
        headers["x-auth-token"] = str(auth["token"])
        headers["x-hp-key"] = str(auth["hpKey"])
        headers["x-hp-val"] = str(auth["hpVal"])

    resp = await wreq.post(f"{BASE_URL}{search_url}", json=payload, headers=headers)
    if not resp.status.is_success():
        raise RuntimeError(f"Search failed: {resp.status.as_int()}")
    return await resp.json()


def format_time(seconds: int | None) -> str:
    if not seconds or seconds <= 0:
        return ""
    result = round((seconds / 3600) * 2) / 2
    return str(int(result) if result == int(result) else result)


async def main() -> None:
    text = CSV_PATH.read_text(encoding="utf-8")
    reader = csv.DictReader(io.StringIO(text))
    rows = list(reader)
    fieldnames = reader.fieldnames

    to_update = [r for r in rows if not r.get("Time to complete", "").strip()]
    print(f"Found {len(rows)} games, {len(to_update)} need time data.\n")
    if not to_update:
        print("All games already have completion times!")
        return

    ua = _random_ua()
    print("Discovering current API endpoint...")
    search_url, auth = await bootstrap(ua)
    print(f"Using endpoint: {search_url}, auth: {'yes' if auth else 'none'}\n")

    refresh_count = 0
    i = 0
    while i < len(to_update):
        row = to_update[i]
        title = row["Title"].replace("™", "").replace("®", "").replace("©", "").strip()
        print(f"[{i + 1}/{len(to_update)}] \"{row['Title']}\" ... ", end="", flush=True)

        try:
            result = await search_game(title, search_url, auth, ua)

            if result.get("error") or (not result.get("data") and refresh_count < 3):
                ua = _random_ua()
                search_url, auth = await bootstrap(ua)
                refresh_count += 1
                result = await search_game(title, search_url, auth, ua)

            data = result.get("data") or []
            if data:
                game = data[0]
                formatted = format_time(game.get("comp_main"))
                row["Time to complete"] = formatted
                year = game.get("release_world")
                alias = (game.get("game_alias") or "").strip()
                name = f"{game['game_name']} ({year})" if year else game["game_name"]
                suffix = f" [{alias}]" if alias else ""
                print(f"{name}{suffix} -> {formatted or 'no data'} (main story)")
            else:
                print("not found")

        except Exception as err:
            if "403" in str(err) or "client_error" in str(err):
                ua = _random_ua()
                search_url, auth = await bootstrap(ua)
                refresh_count += 1
                print("token expired, re-bootstrapping...")
                continue
            else:
                print(f"error: {err}")

        i += 1
        if i < len(to_update):
            await asyncio.sleep(DELAY_S)

    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(rows)
    CSV_PATH.write_text(out.getvalue(), encoding="utf-8")
    print("\nDone! Updated CSV saved.")


asyncio.run(main())
