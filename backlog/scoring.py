import math
from dataclasses import dataclass

from backlog.models import Game

Weights = dict[str, float]
DEFAULT_WEIGHTS: Weights = {"length": 1.0, "score": 1.0, "started": 1.0, "hype": 1.0}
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
        f["started"] = _started(g)
    if g.status == "online":  # session-based games have no length to finish
        del f["length"]
    return f


def _started(g: Game) -> float:
    if not g.started:
        return 0.0
    progress = 0.0
    if g.playtime_min and g.hours:
        progress = min(1.0, g.playtime_min / 60 / g.hours)
    return 0.5 + 0.5 * progress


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


def rank(games: list[Game], weights: Weights, emu: dict[str, str]) -> list[Ranked]:
    out = []
    for g in games:
        av = availability(g, emu)
        group = "impossible" if av == "impossible" else "ranked" if g.released else "unreleased"
        out.append(Ranked(g, total(g, weights) if group == "ranked" else None, group, av))
    order = {"ranked": 0, "unreleased": 1, "impossible": 2}
    return sorted(out, key=lambda r: (order[r.group], -(r.total or 0)))


def missing(r: Ranked) -> list[str]:
    """Data the game still lacks; shown as a red row in the UI so it can be filled by hand."""
    g = r.game
    gaps = [("часы", g.hours is None and g.status != "online"), ("оценка", g.score is None), ("доступность", r.availability == "unknown")]
    return [name for name, absent in gaps if absent]
