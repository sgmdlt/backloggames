"""HowLongToBeat undocumented search API (ported from update-times.py)."""
import random
import re
import time

import wreq

from backlog.sources import Match

BASE_URL = "https://howlongtobeat.com/"
_UAS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
]


def parse_search(data: dict) -> Match | None:
    hits = data.get("data") or []
    if not hits or not hits[0].get("comp_main"):
        return None
    hours = round(hits[0]["comp_main"] / 3600 * 2) / 2
    return Match(hits[0]["game_name"], hours) if hours > 0 else None


async def _discover_search_url(ua: str) -> str | None:
    resp = await wreq.get(BASE_URL, headers={"User-Agent": ua, "Referer": BASE_URL})
    if not resp.status.is_success():
        return None
    html = await resp.text()
    fetch_pattern = re.compile(r'fetch\s*\(\s*["\`\']/api/([a-zA-Z0-9_/-]+)["\`\']', re.IGNORECASE)
    for src in re.findall(r'src=["\'](/\_next/static/chunks/[^"\']+\.js)', html):
        script = await wreq.get("https://howlongtobeat.com" + src, headers={"User-Agent": ua, "Referer": BASE_URL})
        if not script.status.is_success():
            continue
        js = await script.text()
        if "x-auth-token" not in js:
            continue
        match = fetch_pattern.search(js)
        if match:
            return f"api/{match.group(1).split('/')[0]}"
    return None


async def _get_auth(ua: str, search_url: str) -> dict | None:
    resp = await wreq.get(f"{BASE_URL}{search_url}/init?t={int(time.time() * 1000)}",
                          headers={"User-Agent": ua, "Referer": BASE_URL})
    if not resp.status.is_success():
        return None
    data = await resp.json()
    auth = {"token": data.get("token")}
    for k, v in data.items():
        if "key" in k.lower():
            auth["hpKey"] = v
        elif "val" in k.lower():
            auth["hpVal"] = v
    return auth


def _split_year(title: str) -> tuple[str, str]:
    m = re.search(r"\s+((?:19|20)\d{2})$", title.strip())
    return (title[: m.start()].strip(), m.group(1)) if m else (title, "")


def _payload(title: str) -> dict:
    name, year = _split_year(title)
    return {
        "searchType": "games",
        "searchTerms": name.split(),
        "searchPage": 1,
        "size": 5,
        "searchOptions": {
            "games": {"userId": 0, "platform": "", "sortCategory": "popular", "rangeCategory": "main",
                      "rangeTime": {"min": 0, "max": 0},
                      "gameplay": {"perspective": "", "flow": "", "genre": "", "difficulty": ""},
                      "rangeYear": {"min": year, "max": year}, "modifier": ""},
            "users": {"sortCategory": "postcount"},
            "lists": {"sortCategory": "follows"},
            "filter": "", "sort": 0, "randomizer": 0,
        },
        "useCache": True,
    }


class HltbClient:
    def __init__(self) -> None:
        self._ua = random.choice(_UAS)
        self._url: str | None = None
        self._auth: dict | None = None

    async def _bootstrap(self) -> None:
        self._ua = random.choice(_UAS)
        self._url = await _discover_search_url(self._ua) or "api/s"
        self._auth = await _get_auth(self._ua, self._url)

    async def _post(self, title: str) -> wreq.Response:
        payload = _payload(title)
        headers = {"User-Agent": self._ua, "Referer": BASE_URL, "Origin": BASE_URL,
                   "Content-Type": "application/json"}
        if self._auth and "hpKey" in self._auth and "hpVal" in self._auth:
            payload[self._auth["hpKey"]] = self._auth["hpVal"]
            headers |= {"x-auth-token": str(self._auth["token"]),
                        "x-hp-key": str(self._auth["hpKey"]), "x-hp-val": str(self._auth["hpVal"])}
        return await wreq.post(f"{BASE_URL}{self._url}", json=payload, headers=headers)

    async def _try(self, title: str) -> dict | None:
        resp = await self._post(title)
        if not resp.status.is_success():
            return None
        data = await resp.json()
        return None if data.get("error") or "data" not in data else data

    async def search(self, title: str) -> Match | None:
        if self._url is None:
            await self._bootstrap()
        data = await self._try(title)
        if data is None:  # stale token: HLTB answers non-2xx or 200 with an error body
            await self._bootstrap()
            data = await self._try(title)
            if data is None:
                raise RuntimeError("HLTB search failed after re-bootstrap")
        return parse_search(data)
