import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

ListName = Literal["backlog", "wishlist"]
STARTED_MIN = 30
STEAM_DATASET_SOURCE = "steam_dataset"
DONE_SHARE = 0.8  # of the HLTB length: people finish faster than average


def clean_title(t: str) -> str:
    return re.sub(r"[™®©]", "", t).strip()


def dataset_title_key(title: str) -> str:
    """Normalize store typography while keeping edition names and punctuation."""
    return " ".join(unicodedata.normalize("NFKC", clean_title(title)).casefold().split())


@dataclass
class Game:
    title: str
    list: ListName = "backlog"
    id: int | None = None  # user_games.id, scoped to the library
    steam_appid: int | None = None
    platform: str = "PC"
    status: str = "backlog"
    hype: str | None = None
    playtime_min: int | None = None
    hours_auto: float | None = None
    hours_override: float | None = None
    hltb_name: str | None = None
    hours_source: str | None = None
    score_auto: int | None = None
    score_override: int | None = None
    score_source: str | None = None
    score_name: str | None = None
    started_override: bool | None = None
    released: bool = True
    price: str | None = None
    discount_pct: int | None = None
    gfn: bool | None = None
    hw_verdict: str | None = None
    hw_reason: str | None = None
    hw_override: str | None = None
    description: str | None = None  # None: not fetched yet, "": the store has none
    cover_url: str | None = None  # None: not looked up yet, "": nothing found
    hltb_url: str | None = None  # page the user linked by hand
    score_url: str | None = None
    auto_status: bool | None = None  # True: just imported, the status is still to be guessed
    store_kind: str | None = None
    requirements_min: str | None = None
    requirements_recommended: str | None = None
    requirements_checked_at: str | None = None
    hw_context: str | None = None

    @property
    def hours(self) -> float | None:
        return self.hours_override if self.hours_override is not None else self.hours_auto

    @property
    def score(self) -> int | None:
        return self.score_override if self.score_override is not None else self.score_auto

    @property
    def started(self) -> bool:
        if self.started_override is not None:
            return self.started_override
        return (self.playtime_min or 0) >= STARTED_MIN

    @property
    def looks_finished(self) -> bool:
        return bool(self.hours) and (self.playtime_min or 0) / 60 >= DONE_SHARE * (self.hours or 0)
