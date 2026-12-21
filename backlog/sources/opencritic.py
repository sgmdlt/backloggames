"""OpenCritic via RapidAPI (needs OPENCRITIC_API_KEY)."""
from urllib.parse import quote

import wreq

from backlog.sources import record_request, require_success, Match, similar_title

HOST = "opencritic-api.p.rapidapi.com"
IMAGES = "https://img.opencritic.com"


def parse_game(data: dict) -> Match | None:
    score = data.get("topCriticScore")
    if score is None or score < 0:
        return None
    return Match(data.get("name"), round(score))


def parse_cover(data: dict) -> str | None:
    images = data.get("images") or {}
    path = (images.get("banner") or {}).get("og") or (images.get("box") or {}).get("og")
    return f"{IMAGES}/{path}" if path else None


async def _find(title: str, api_key: str) -> dict:
    headers = {"X-RapidAPI-Key": api_key, "X-RapidAPI-Host": HOST}
    record_request()
    resp = await wreq.get(f"https://{HOST}/game/search?criteria={quote(title)}", headers=headers)
    require_success(resp)
    hits = await resp.json()
    if not hits:
        return {}
    record_request()
    resp = await wreq.get(f"https://{HOST}/game/{hits[0]['id']}", headers=headers)
    if resp.status.as_int() == 404:
        return {}
    require_success(resp)
    return await resp.json()


async def search(title: str, api_key: str) -> Match | None:
    return parse_game(await _find(title, api_key))


async def find_cover(title: str, api_key: str) -> str | None:
    data = await _find(title, api_key)
    return parse_cover(data) if similar_title(data.get("name") or "", title) else None
