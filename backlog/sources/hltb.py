"""HowLongToBeat site search (undocumented). Needs Chrome TLS emulation: plain clients get 403 from their firewall."""
import json
import re
import time

import wreq

from backlog.sources import Candidate, record_request, require_success, Match, page_path

BASE = "https://howlongtobeat.com"
EMULATION = wreq.Emulation.Chrome147
HEADERS = {"Referer": f"{BASE}/", "Origin": BASE}
VERIFY_HITS = 3  # search hits checked against the Steam appid on their game pages
CANDIDATES = 10  # search hits offered when adding a game
_STEAM_ID = re.compile(r'"profile_steam":(\d+)')


_PAGE_NAME = re.compile(r'"game_name":("(?:[^"\\]|\\.)*")')
_PAGE_MAIN = re.compile(r'"comp_main":(\d+)')


def page_url(url: str) -> str | None:
    m = re.match(r"/game/(\d+)", page_path(url, "howlongtobeat.com") or "")
    return f"{BASE}/game/{m[1]}" if m else None


def parse_game_page(html: str) -> Match | None:
    name, main = _PAGE_NAME.search(html), _PAGE_MAIN.search(html)
    return _to_match({"game_name": json.loads(name[1]), "comp_main": int(main[1])}) if name and main else None


_PLATFORMS = {"PlayStation 3": "PS3", "PlayStation 2": "PS2", "PlayStation 4": "PS4", "PlayStation 5": "PS5",
              "PlayStation": "PS1", "Nintendo Switch": "Switch", "Nintendo 3DS": "3DS", "Nintendo DS": "NDS",
              "Super Nintendo": "SNES", "Xbox 360": "X360", "Xbox One": "XONE", "Mac": "PC", "Linux": "PC"}


def parse_candidates(data: dict) -> list[Candidate]:
    """One candidate per game and platform; DLC and fan hacks are left out."""
    out = []
    for hit in data.get("data") or []:
        if hit.get("game_type") != "game":
            continue
        image = hit.get("game_image")
        cover = f"{BASE}/games/{image}" if image else None
        platforms = [p.strip() for p in (hit.get("profile_platform") or "").split(",")]
        for platform in dict.fromkeys(_PLATFORMS.get(p, p) for p in platforms if p):
            out.append(Candidate(hit["game_name"], hit.get("release_world") or None, platform, None,
                                 cover, cover, f"{BASE}/game/{hit['game_id']}"))
    return out


def _to_match(hit: dict) -> Match | None:
    hours = round((hit.get("comp_main") or 0) / 3600 * 2) / 2
    return Match(hit["game_name"], hours) if hours > 0 else None


def _by_year(hits: list[dict], year: str) -> list[dict]:
    """The site ignores rangeYear, so filter here; fall back to all hits if none match."""
    return [h for h in hits if str(h.get("release_world")) == year] or hits if year else hits


def parse_search(data: dict, year: str = "") -> Match | None:
    hits = _by_year(data.get("data") or [], year)
    return _to_match(hits[0]) if hits else None


def parse_steam_appid(game_page_html: str) -> int | None:
    m = _STEAM_ID.search(game_page_html)
    return int(m.group(1)) if m and m.group(1) != "0" else None


def _split_year(title: str) -> tuple[str, str]:
    m = re.search(r"\s+((?:19|20)\d{2})$", title.strip())
    return (title[: m.start()].strip(), m.group(1)) if m else (title, "")


_EDITION = re.compile(r"(?:\s+[-–—]\s+|:\s+|\s*\()[^-–—:(]*\b(?:edition|goty|cut)\b[^-–—:(]*$", re.I)


def base_title(title: str) -> str:
    """'Batman: Arkham City - Game of the Year Edition' -> 'Batman: Arkham City' (HLTB needs every word to match)."""
    return _EDITION.sub("", title)


def _payload(title: str, size: int = 5) -> dict:
    name, year = _split_year(title)
    return {
        "searchType": "games",
        "searchTerms": name.split(),
        "searchPage": 1,
        "size": size,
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


async def fetch_steam_appid(url: str) -> int | None:
    record_request()
    resp = await wreq.get(url, emulation=EMULATION)
    if resp.status.as_int() == 404:
        return None
    require_success(resp)
    return parse_steam_appid(await resp.text())


async def fetch_page(url: str) -> Match | None:
    record_request()
    resp = await wreq.get(url, emulation=EMULATION)
    if resp.status.as_int() == 404:
        return None
    require_success(resp)
    return parse_game_page(await resp.text())


class HltbClient:
    def __init__(self) -> None:
        self._token: str | None = None

    async def _init_token(self) -> None:
        record_request()
        resp = await wreq.get(f"{BASE}/api/search/site/init?t={int(time.time() * 1000)}",
                              headers=HEADERS, emulation=EMULATION)
        require_success(resp)
        self._token = str((await resp.json())["token"])

    async def _search(self, title: str, size: int = 5) -> dict | None:
        record_request()
        resp = await wreq.post(f"{BASE}/api/search/site", json=_payload(title, size),
                               headers={**HEADERS, "x-auth-token": self._token or ""}, emulation=EMULATION)
        if resp.status.as_int() == 403:
            return None
        require_success(resp)
        return await resp.json()

    async def _steam_appid(self, game_id: int) -> int | None:
        return await fetch_steam_appid(f"{BASE}/game/{game_id}")

    async def search(self, title: str, steam_appid: int | None = None) -> Match | None:
        hits = await self._hits_or_base(title)
        if steam_appid is not None:
            for hit in hits[:VERIFY_HITS]:
                if await self._steam_appid(hit["game_id"]) == steam_appid:
                    return _to_match(hit)
        return _to_match(hits[0]) if hits else None

    async def candidates(self, title: str) -> list[Candidate]:
        return parse_candidates({"data": await self._hits_or_base(title, CANDIDATES)})

    async def _hits_or_base(self, title: str, size: int = 5) -> list[dict]:
        hits = await self._hits(title, size)
        if not hits and (base := base_title(title)) != title:
            hits = await self._hits(base, size)
        return hits

    async def _hits(self, title: str, size: int = 5) -> list[dict]:
        if self._token is None:
            await self._init_token()
        data = await self._search(title, size)
        if data is None:  # token expired -> 403
            await self._init_token()
            data = await self._search(title, size)
            if data is None:
                raise RuntimeError("HLTB search failed after token refresh")
        return _by_year(data.get("data") or [], _split_year(title)[1])
