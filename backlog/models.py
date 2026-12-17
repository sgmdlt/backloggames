import re
from dataclasses import dataclass
from typing import Literal

ListName = Literal["backlog", "wishlist"]
STARTED_MIN = 30


def clean_title(t: str) -> str:
    return re.sub(r"[™®©]", "", t).strip()


@dataclass
class Game:
    title: str
    list: ListName = "backlog"
    id: int | None = None
    steam_appid: int | None = None
    platform: str = "PC"
    status: str = "backlog"
    hype: str | None = None
    playtime_min: int | None = None
    hours_auto: float | None = None
    hours_override: float | None = None
    hltb_name: str | None = None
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
