import re
from dataclasses import dataclass
from urllib.parse import urlparse


@dataclass
class Match:
    """A value found by searching an external site, with the title it matched."""
    name: str | None
    value: float


def page_path(url: str, host: str) -> str | None:
    """Path of a pasted link if it points to `host`, else None."""
    try:
        u = urlparse(url.strip())
        return u.path if (u.hostname or "").removeprefix("www.") == host else None
    except ValueError:
        return None


def similar_title(a: str, b: str) -> bool:
    x, y = (re.sub(r"\W", "", t).casefold() for t in (a, b))
    return bool(x and y) and (x in y or y in x)


def error_text(e: Exception) -> str:
    """wreq errors quote the whole URL, and its query may hold a key."""
    return re.sub(r"\?[^\s,]*", "?…", str(e))
