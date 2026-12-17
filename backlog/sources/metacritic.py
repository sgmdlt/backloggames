"""Metacritic search page scrape (fragile: depends on Metacritic HTML)."""
import re
from html import unescape
from urllib.parse import quote

import wreq

from backlog.sources import Match

BASE = "https://www.metacritic.com"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
_SCORE = re.compile(r"Metascore (\d+) out")
_NAME = re.compile(r'<p class="truncate[^"]*">([^<]+)</p>')


_FIRST_LINK = re.compile(r'data-testid="search-item"><a href="(/game/[^"]+)"')
_COVER = re.compile(r'<meta property="og:image" content="([^"]+)"')


def parse_first_link(html: str) -> str | None:
    m = _FIRST_LINK.search(html)
    return BASE + m[1] if m else None


def parse_cover(html: str) -> str | None:
    m = _COVER.search(html)
    return unescape(m[1]) if m else None


def parse_search(html: str) -> Match | None:
    m = _SCORE.search(html)
    if not m or m.group(1) == "0":
        return None
    names = _NAME.findall(html[: m.start()])
    return Match(unescape(names[-1]) if names else None, int(m.group(1)))


async def _get(url: str) -> str:
    resp = await wreq.get(url, headers={"User-Agent": UA, "Referer": f"{BASE}/"})
    return await resp.text() if resp.status.is_success() else ""


async def _search_html(title: str) -> str:
    query = re.sub(r"\s+", " ", re.sub(r"[:]", "", title)).strip()
    return await _get(f"{BASE}/search/{quote(query, safe='')}/?page=1&category=13")


async def search(title: str) -> Match | None:
    return parse_search(await _search_html(title))


async def find_page(title: str) -> str | None:
    return parse_first_link(await _search_html(title))


async def fetch_cover(page_url: str) -> str | None:
    return parse_cover(await _get(page_url))
