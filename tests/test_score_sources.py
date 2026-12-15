import json
from pathlib import Path

from backlog.sources import hltb, metacritic, opencritic
from backlog.sources.hltb import Match

FX = Path(__file__).parent / "fixtures"


def test_hltb_parse_first_hit_hours():
    data = json.loads((FX / "hltb_search.json").read_text())
    assert hltb.parse_search(data) == Match("Hades", 23.5)


def test_hltb_no_time_is_none():
    assert hltb.parse_search({"data": [{"game_name": "X", "comp_main": 0}]}) is None
    assert hltb.parse_search({"data": []}) is None


def test_metacritic_parse():
    html = (FX / "metacritic_search.html").read_text()
    assert metacritic.parse_search(html) == Match("Hades", 93)


def test_metacritic_no_score():
    assert metacritic.parse_search("<html>nothing</html>") is None
    assert metacritic.parse_search('title="Metascore 0 out of 100"') is None


def test_opencritic_parse_game():
    assert opencritic.parse_game({"name": "Hades", "topCriticScore": 93.4}) == Match("Hades", 93)
    assert opencritic.parse_game({"name": "X", "topCriticScore": -1}) is None


def test_hltb_payload_splits_trailing_year():
    p = hltb._payload("God of War 2005")
    assert p["searchTerms"] == ["God", "of", "War"]
    assert p["searchOptions"]["games"]["rangeYear"] == {"min": "2005", "max": "2005"}


def test_hltb_game_page_steam_appid():
    html = (FX / "hltb_game_page.html").read_text()
    assert hltb.parse_steam_appid(html) == 1145360
    assert hltb.parse_steam_appid('"profile_steam":0') is None


def test_hltb_parse_prefers_hit_from_requested_year():
    data = {"data": [{"game_name": "God of War", "release_world": 2018, "comp_main": 72000},
                     {"game_name": "God of War", "release_world": 2005, "comp_main": 32400}]}
    assert hltb.parse_search(data, "2005") == Match("God of War", 9.0)
    assert hltb.parse_search(data) == Match("God of War", 20.0)
