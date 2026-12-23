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


def test_hltb_base_title_drops_edition_suffix():
    assert hltb.base_title("Batman: Arkham City - Game of the Year Edition") == "Batman: Arkham City"
    assert hltb.base_title("Hades") == "Hades"


def test_hltb_game_page_steam_appid():
    html = (FX / "hltb_game_page.html").read_text()
    assert hltb.parse_steam_appid(html) == 1145360
    assert hltb.parse_steam_appid('"profile_steam":0') is None


def test_hltb_parse_prefers_hit_from_requested_year():
    data = {"data": [{"game_name": "God of War", "release_world": 2018, "comp_main": 72000},
                     {"game_name": "God of War", "release_world": 2005, "comp_main": 32400}]}
    assert hltb.parse_search(data, "2005") == Match("God of War", 9.0)
    assert hltb.parse_search(data) == Match("God of War", 20.0)


def test_metacritic_cover_and_first_link():
    html = (FX / "metacritic_search.html").read_text()
    assert metacritic.parse_first_link(html, "HADES™") == "https://www.metacritic.com/game/hades/"
    assert metacritic.parse_first_link(html, "Zelda") is None
    assert metacritic.parse_first_link("<html></html>", "Hades") is None
    cover = metacritic.parse_cover((FX / "metacritic_game_page.html").read_text())
    assert cover.startswith("https://www.metacritic.com/a/img/resize/") and cover.endswith("height=675&width=1200")


def test_opencritic_cover():
    assert opencritic.parse_cover({"images": {"banner": {"og": "game/1/b.jpg"}, "box": {"og": "game/1/a.jpg"}}}) == "https://img.opencritic.com/game/1/b.jpg"
    assert opencritic.parse_cover({"images": {"box": {"og": "game/1/a.jpg"}}}) == "https://img.opencritic.com/game/1/a.jpg"
    assert opencritic.parse_cover({}) is None


def test_page_urls():
    assert hltb.page_url("https://howlongtobeat.com/game/62941?x=1") == "https://howlongtobeat.com/game/62941"
    assert metacritic.page_url(" https://www.metacritic.com/game/hades/critic-reviews/ ") == "https://www.metacritic.com/game/hades/"
    for bad in ("https://evil.com/howlongtobeat.com/game/1", "https://howlongtobeat.com/user/1", "game", "http://[bad"):
        assert hltb.page_url(bad) is None and metacritic.page_url(bad) is None


def test_game_pages():
    assert hltb.parse_game_page((FX / "hltb_game_page.html").read_text()) == Match("Hades", 23.5)
    assert hltb.parse_game_page('"game_name":"A \\u0026 B","comp_main":3600') == Match("A & B", 1)
    assert hltb.parse_game_page('"game_name":"X","comp_main":0') is None
    assert metacritic.parse_game_page((FX / "metacritic_game_page.html").read_text()) == Match("Hades", 93)
    assert metacritic.parse_game_page("<title>X</title> Metascore 70 out of 100") is None


def test_hltb_candidates_rows_per_platform_games_only():
    c = hltb.parse_candidates(json.loads((FX / "hltb_candidates.json").read_text()))
    assert all("Revenge" not in x.title and "Catwoman" not in x.title for x in c)
    goty = [x for x in c if x.title == "Batman: Arkham City GOTY"]
    assert [x.platform for x in goty] == ["PC", "PS3", "Wii U", "X360"]
    assert goty[0].year == 2012 and goty[0].hltb_url == "https://howlongtobeat.com/game/11963"
    assert goty[0].cover_url == "https://howlongtobeat.com/games/11963_Batman_Arkham_City_GOTY.jpg"
    assert goty[0].steam_appid is None


def test_hltb_candidates_without_platforms():
    assert hltb.parse_candidates({"data": [{"game_id": 1, "game_name": "X", "game_type": "game",
                                            "profile_platform": "", "release_world": 0}]}) == []
