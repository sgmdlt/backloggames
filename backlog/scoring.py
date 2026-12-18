import math
from dataclasses import dataclass

from backlog.models import Game

Weights = dict[str, float]
DEFAULT_WEIGHTS: Weights = {"length": 1.0, "score": 1.0, "started": 1.0, "hype": 1.0}
WEIGHT_LEVELS = {0.0: "Не важно", 0.5: "Немного", 1.0: "Важно", 2.0: "Очень важно"}
TAB_DEFAULTS: dict[str, Weights] = {"online": {"length": 0.0}}  # endless games have no length to finish
CAP_HOURS = 100
NEUTRAL = 0.5
HYPE = {"High": 1.0, "Medium": 0.5, "Low": 0.0}


def features(g: Game) -> dict[str, float | None]:
    f: dict[str, float | None] = {
        "length": None if g.hours is None
        else max(0.0, 1 - math.log(max(g.hours, 1)) / math.log(CAP_HOURS)),
        "score": None if g.score is None else min(1.0, max(0.0, (g.score - 50) / 50)),
        "hype": HYPE[g.hype or "Medium"],
    }
    if g.list == "backlog":
        f["started"] = float(g.started)
    return f


def availability(g: Game, emu: dict[str, str]) -> str:
    verdict = g.hw_override or (g.hw_verdict if g.platform == "PC" else emu.get(g.platform))
    if verdict == "runs":
        return "native" if g.platform == "PC" else "emulation"
    if g.gfn:
        return "gfn"
    if verdict == "no" and g.gfn is False:
        return "impossible"
    return "unknown"


@dataclass
class Ranked:
    game: Game
    total: float | None
    group: str
    availability: str


def total(g: Game, weights: Weights) -> float:
    return sum(weights.get(k, 1.0) * (NEUTRAL if v is None else v) for k, v in features(g).items())


def sort_by_priority(games: list[Game], weights: Weights, emu: dict[str, str]) -> list[Ranked]:
    out = []
    for g in games:
        av = availability(g, emu)
        group = "impossible" if av == "impossible" else "ranked" if g.released else "unreleased"
        out.append(Ranked(g, total(g, weights) if group == "ranked" else None, group, av))
    order = {"ranked": 0, "unreleased": 1, "impossible": 2}
    return sorted(out, key=lambda r: (order[r.group], -(r.total or 0)))


def missing(r: Ranked, weights: Weights) -> list[str]:
    """Data the game still lacks, so it can be filled by hand. What has no weight is not needed."""
    g = r.game
    gaps = [("часы", g.hours is None and weights.get("length", 1.0) > 0),
            ("оценка", g.score is None and weights.get("score", 1.0) > 0),
            ("доступность", r.availability == "unknown")]
    return [name for name, absent in gaps if absent]
