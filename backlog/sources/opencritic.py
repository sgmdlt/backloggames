"""OpenCritic via RapidAPI (needs OPENCRITIC_API_KEY)."""
from urllib.parse import quote

import wreq

from backlog.sources import Match

HOST = "opencritic-api.p.rapidapi.com"


def parse_game(data: dict) -> Match | None:
    score = data.get("topCriticScore")
    if score is None or score < 0:
        return None
    return Match(data.get("name"), round(score))


async def search(title: str, api_key: str) -> Match | None:
    headers = {"X-RapidAPI-Key": api_key, "X-RapidAPI-Host": HOST}
    resp = await wreq.get(f"https://{HOST}/game/search?criteria={quote(title)}", headers=headers)
    hits = await resp.json() if resp.status.is_success() else []
    if not hits:
        return None
    resp = await wreq.get(f"https://{HOST}/game/{hits[0]['id']}", headers=headers)
    return parse_game(await resp.json()) if resp.status.is_success() else None
