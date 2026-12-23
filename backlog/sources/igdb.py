"""Resolve Steam AppIDs to IGDB main-story durations."""
import asyncio
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, UTC
import time
from itertools import batched

import wreq

from backlog.sources import active_source, record_request, require_success, SourceHTTPError

BATCH = 200
IMAGES = "https://images.igdb.com/igdb/image/upload"
SEARCH_FIELDS = ("name,first_release_date,cover.image_id,platforms.abbreviation,platforms.name,"
                 "external_games.uid,external_games.external_game_source")
_AS_PC = {"Mac", "Linux"}
TIMEOUT = timedelta(seconds=6)


def batches(ids: list[int]):
    for page in batched(ids, BATCH):
        yield list(page)


def parse_durations(ids: list[int], mappings: list[dict], times: list[dict]) -> dict[int, float]:
    games = defaultdict(set)
    for row in mappings:
        uid, game = row.get("uid"), row.get("game")
        if isinstance(uid, str) and uid.isdecimal() and type(game) is int and game > 0:
            games[int(uid)].add(game)
    hours = {}
    for value in times:
        seconds = value.get("hastily")
        if type(seconds) is int and seconds > 0:
            hours[value.get("game_id")] = round(seconds / 1800) / 2
    return {appid: duration for appid in ids if len(games[appid]) == 1
            and (duration := hours.get(next(iter(games[appid]))))}


@dataclass(frozen=True)
class Candidate:
    title: str
    year: int | None
    platform: str
    steam_appid: int | None
    cover_url: str | None
    thumb_url: str | None


def parse_search(rows: list[dict], steam_source: int) -> list[Candidate]:
    """One candidate per game and platform, in IGDB order."""
    out = []
    for game in rows:
        released = game.get("first_release_date")
        year = datetime.fromtimestamp(released, UTC).year if type(released) is int else None
        image = (game.get("cover") or {}).get("image_id")
        steam = next((int(e["uid"]) for e in game.get("external_games") or []
                      if e.get("external_game_source") == steam_source and str(e.get("uid", "")).isdigit()), None)
        platforms = [p.get("abbreviation") or p.get("name") or "" for p in game.get("platforms") or []]
        for platform in dict.fromkeys("PC" if p in _AS_PC else p for p in platforms if p):
            out.append(Candidate(game["name"], year, platform, steam if platform == "PC" else None,
                                 f"{IMAGES}/t_cover_big/{image}.jpg" if image else None,
                                 f"{IMAGES}/t_thumb/{image}.jpg" if image else None))
    return out


class Client:
    def __init__(self, client_id: str, secret: str):
        self.client_id, self._secret = client_id, secret
        self._token = ""
        self._expires = self._next = self._retry = 0.
        self._steam: int | None = None
        self._lock = asyncio.Lock()
        self.requests = 0

    async def _post(self, url, **kwargs):
        self.requests += 1
        record_request()
        return await wreq.post(url, timeout=TIMEOUT, redirect=wreq.redirect.Policy.none(), **kwargs)

    async def _query(self, endpoint: str, body: str) -> list[dict]:
        for attempt in range(2):
            if time.monotonic() >= self._expires:
                response = await self._post("https://id.twitch.tv/oauth2/token", form={
                    "client_id": self.client_id, "client_secret": self._secret, "grant_type": "client_credentials"})
                require_success(response)
                token = await response.json()
                self._token = token["access_token"]
                self._expires = time.monotonic() + token["expires_in"] - 30
            wait = self._next - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
                if stats := active_source.get():
                    stats.waiting += wait
            self._next = time.monotonic() + .26
            response = await self._post("https://api.igdb.com/v4/" + endpoint, body=body,
                                        headers={"Client-ID": self.client_id, "Authorization": "Bearer " + self._token})
            if response.status.as_int() == 401 and not attempt:
                self._expires = 0
                continue
            require_success(response)
            rows = await response.json()
            if not isinstance(rows, list) or len(rows) >= 500:
                raise ValueError("Incomplete IGDB response")
            return rows
        raise RuntimeError("IGDB authentication failed")

    async def check(self) -> int:
        if self._steam is None:
            rows = await self._query("external_game_sources", 'fields name; where name ~ "Steam"; limit 2;')
            source, = [r["id"] for r in rows if r.get("name", "").casefold() == "steam"]
            self._steam = int(source)
        return self._steam

    async def search(self, title: str) -> list[Candidate]:
        query = title.replace("\\", " ").replace('"', " ")
        async with self._lock:
            steam = await self.check()
            rows = await self._query("games", f'search "{query}"; fields {SEARCH_FIELDS}; limit 10;')
        return parse_search(rows, steam)

    async def lookup(self, ids: list[int]) -> dict[int, float]:
        if not ids:
            return {}
        async with self._lock:
            if self._retry > time.monotonic():
                raise RuntimeError("IGDB temporarily unavailable")
            try:
                steam = await self.check()
                uids = ",".join(f'"{int(i)}"' for i in ids)
                mappings = await self._query("external_games",
                    f"fields uid,game; where external_game_source = {steam} & uid = ({uids}); limit 500;")
                games = sorted({r["game"] for r in mappings if type(r.get("game")) is int and r["game"] > 0})
                if not games:
                    return {}
                times = await self._query("game_time_to_beats",
                    f"fields game_id,hastily; where game_id = ({','.join(map(str, games))}); limit 500;")
                return parse_durations(ids, mappings, times)
            except Exception as exc:
                delay = exc.retry_delay() if isinstance(exc, SourceHTTPError) and exc.status == 429 else 30
                self._retry = time.monotonic() + delay
                raise RuntimeError("IGDB lookup failed") from None
