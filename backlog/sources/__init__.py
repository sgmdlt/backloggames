import re
import time
from contextvars import ContextVar
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse


@dataclass(frozen=True)
class Candidate:
    """A catalogue match the user can pick when adding a game."""
    title: str
    year: int | None
    platform: str
    steam_appid: int | None
    cover_url: str | None
    thumb_url: str | None
    hltb_url: str | None = None


@dataclass
class SourceStats:
    requests: int = 0
    calls: int = 0
    errors: int = 0
    cached: int = 0
    seconds: float = 0
    waiting: float = 0


active_source: ContextVar[SourceStats | None] = ContextVar("source_stats", default=None)


def record_request() -> None:
    if stats := active_source.get():
        stats.requests += 1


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


class SourceHTTPError(RuntimeError):
    def __init__(self, status: int, retry_after: str | None = None):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.retry_after = retry_after

    def retry_delay(self, default: float = 900) -> float:
        value = self.retry_after or ""
        if value.isdecimal():
            return max(1, int(value))
        try:
            return max(1, parsedate_to_datetime(value).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError):
            return default


def require_success(response) -> None:
    if response.status.is_success():
        return
    retry = response.headers.get("retry-after")
    if isinstance(retry, bytes):
        retry = retry.decode("ascii", errors="ignore")
    raise SourceHTTPError(response.status.as_int(), retry)
