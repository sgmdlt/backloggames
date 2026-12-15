"""Metacritic search page scrape (fragile: depends on Metacritic HTML)."""
import re
from html import unescape
from urllib.parse import quote

import wreq

from backlog.sources import Match

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
_SCORE = re.compile(r"Metascore (\d+) out")
_NAME = re.compile(r'<p class="truncate[^"]*">([^<]+)</p>')


def parse_search(html: str) -> Match | None:
    m = _SCORE.search(html)
    if not m or m.group(1) == "0":
        return None
    names = _NAME.findall(html[: m.start()])
    return Match(unescape(names[-1]) if names else None, int(m.group(1)))


async def search(title: str) -> Match | None:
    query = re.sub(r"\s+", " ", re.sub(r"[:]", "", title)).strip()
    resp = await wreq.get(f"https://www.metacritic.com/search/{quote(query, safe='')}/?page=1&category=13",
                          headers={"User-Agent": UA, "Referer": "https://www.metacritic.com/"})
    if not resp.status.is_success():
        return None
    return parse_search(await resp.text())
