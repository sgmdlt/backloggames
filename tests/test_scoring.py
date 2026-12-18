import pytest

from backlog.models import Game, clean_title
from backlog.scoring import DEFAULT_WEIGHTS, availability, features, sort_by_priority


def test_length_log_scale():
    assert features(Game("a", hours_auto=1))["length"] == 1
    assert features(Game("a", hours_auto=100))["length"] == 0
    assert features(Game("a", hours_auto=10))["length"] == pytest.approx(0.5)


def test_score_scale():
    assert features(Game("a", score_auto=75))["score"] == 0.5
    assert features(Game("a", score_auto=40))["score"] == 0


def test_override_wins():
    assert Game("a", hours_auto=10, hours_override=2).hours == 2


def test_started_is_yes_or_no():
    for minutes, hours in ((30, 100), (6000, 10), (300, None)):  # share of the length played does not matter
        assert features(Game("a", playtime_min=minutes, hours_auto=hours))["started"] == 1
    assert features(Game("a", playtime_min=20))["started"] == 0
    assert features(Game("a", playtime_min=600, started_override=False))["started"] == 0


def test_wishlist_has_no_started():
    assert "started" not in features(Game("a", list="wishlist"))


def test_missing_data_ranks_neutral():
    r = sort_by_priority([Game("a")], DEFAULT_WEIGHTS, {})
    assert r[0].group == "ranked"
    assert r[0].total == pytest.approx(0.5 + 0.5 + 0 + 0.5)


def test_availability_rules():
    assert availability(Game("a", hw_verdict="runs"), {}) == "native"
    assert availability(Game("a", hw_verdict="no", gfn=True), {}) == "gfn"
    assert availability(Game("a", hw_verdict="no", gfn=False), {}) == "impossible"
    assert availability(Game("a", platform="Switch"), {"Switch": "runs"}) == "emulation"
    assert availability(Game("a", hw_verdict="runs", hw_override="no", gfn=False), {}) == "impossible"


def test_unchecked_is_unknown_and_ranked():
    r = sort_by_priority([Game("a"), Game("b", hw_verdict="no")], DEFAULT_WEIGHTS, {})
    assert all(x.availability == "unknown" and x.group == "ranked" for x in r)


def test_groups_order():
    games = [
        Game("imp", hw_verdict="no", gfn=False),
        Game("soon", list="wishlist", released=False),
        Game("ok"),
    ]
    assert [r.game.title for r in sort_by_priority(games, DEFAULT_WEIGHTS, {})] == ["ok", "soon", "imp"]


def test_higher_total_first():
    games = [Game("long", hours_auto=60), Game("short", hours_auto=2)]
    assert [r.game.title for r in sort_by_priority(games, DEFAULT_WEIGHTS, {})] == ["short", "long"]


def test_clean_title():
    assert clean_title("NieR:Automata™") == "NieR:Automata"


def test_missing_fields():
    from backlog.scoring import missing
    full = sort_by_priority([Game("a", hours_auto=5, score_auto=80, hw_verdict="runs")], DEFAULT_WEIGHTS, {})[0]
    assert missing(full, DEFAULT_WEIGHTS) == []
    empty = sort_by_priority([Game("b")], DEFAULT_WEIGHTS, {})[0]
    assert missing(empty, DEFAULT_WEIGHTS) == ["часы", "оценка", "доступность"]
    overridden = sort_by_priority([Game("c", hours_override=3, score_override=70, hw_override="no", gfn=True)], DEFAULT_WEIGHTS, {})[0]
    assert missing(overridden, DEFAULT_WEIGHTS) == []


def test_zero_weight_ignores_feature_and_its_gap():
    from backlog.scoring import missing
    no_length = DEFAULT_WEIGHTS | {"length": 0.0}
    short, unknown = (sort_by_priority([Game("a", score_auto=88, hours_auto=h, hw_verdict="runs")], no_length, {})[0] for h in (1, None))
    assert short.total == unknown.total
    assert missing(unknown, no_length) == []
    assert missing(unknown, DEFAULT_WEIGHTS) == ["часы"]
