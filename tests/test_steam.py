import json
from pathlib import Path

from backlog.config import load_config
from backlog.sources import steam

FX = Path(__file__).parent / "fixtures"


def fx(name):
    return json.loads((FX / name).read_text())


def test_parse_owned():
    games = steam.parse_owned(fx("steam_owned.json"))
    assert games[0] == steam.OwnedGame(1145360, "Hades", 1410)
    assert len(games) == 2


def test_parse_wishlist():
    assert steam.parse_wishlist(fx("steam_wishlist.json")) == [1145350, 367520]
    assert steam.parse_wishlist({"response": {}}) == []


def test_parse_appdetails():
    info = steam.parse_appdetails(fx("steam_appdetails_1145360.json"), 1145360)
    assert info.name == "Hades"
    assert info.metacritic == 93
    assert info.released is True
    assert info.price == "$24.99"
    assert "4 GB RAM" in info.requirements_min
    assert "<" not in info.requirements_min


def test_parse_appdetails_coming_soon():
    info = steam.parse_appdetails(fx("steam_appdetails_coming_soon.json"), 1145360)
    assert info.released is False
    assert info.metacritic is None


def test_parse_reviews():
    assert steam.parse_reviews(fx("steam_storeitems.json")) == 97
    assert steam.parse_reviews({"response": {"store_items": [{"id": 1}]}}) is None


def test_load_config(tmp_path):
    (tmp_path / ".env").write_text("STEAM_API_KEY=k\nSTEAM_ID=123\nGEMINI_API_KEY=g\n")
    (tmp_path / "config.toml").write_text(
        'hardware = "hw"\n[emulators.Switch]\nname = "Ryujinx"\nrequirements = "8 GB RAM"\n'
    )
    cfg = load_config(tmp_path)
    assert cfg.steam_api_key == "k" and cfg.steam_id == "123"
    assert cfg.anthropic_api_key is None
    assert cfg.gemini_api_key == "g"
    assert cfg.emulators["Switch"]["name"] == "Ryujinx"


def test_parse_prices_batch():
    prices = steam.parse_prices(fx("steam_storeitems_prices.json"))
    assert prices[304240] == steam.PriceInfo("$4.99", 75, True)
    assert prices[1380980] == steam.PriceInfo(None, None, False)
    assert prices[1145360] == steam.PriceInfo("$24.99", None, True)
    assert prices[2694490].price == "Free"


def test_parse_wishlist_categories():
    data = {"response": {"categories": [{"categoryid": "2070934", "name": "top-10", "item_count": 3},
                                        {"categoryid": "55", "name": "coop"}]}}
    assert steam.parse_categories(data) == {"top-10": "2070934", "coop": "55"}
    assert steam.parse_categories({"response": {}}) == {}


def test_plan_category_replaces_members():
    remove, add = steam.plan_category(current=[1, 2, 3], top=[3, 4, 5])
    assert (sorted(remove), add) == ([1, 2], [4, 5])
    assert steam.plan_category(current=[], top=[7]) == ([], [7])


def test_token_from_cookie_or_raw():
    assert steam.access_token("76561198000000000%7C%7CeyJhbGciOi.x.y") == "eyJhbGciOi.x.y"
    assert steam.access_token("76561198000000000||eyJhbGciOi.x.y") == "eyJhbGciOi.x.y"
    assert steam.access_token("  eyJhbGciOi.x.y \n") == "eyJhbGciOi.x.y"


def test_parse_meta():
    meta = steam.parse_meta(fx("steam_storeitems_meta.json"))
    assert meta[683320].description.startswith("Грис")
    url = meta[3373660].cover_url
    assert url.startswith("https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/3373660/7af754cc405af7db9396a0c1bedff8e7fd213198/header.jpg")
    assert meta[1] == steam.StoreMeta("", None, name="Bare")


def test_parse_meta_tells_online_games_and_software_apart():
    meta = steam.parse_meta(fx("steam_storeitems_kinds.json"))
    assert {appid: m.kind for appid, m in meta.items()} == {
        570: "online",  # Dota 2
        2001120: "game",  # Split Fiction: no single-player, but a story for two
        753640: "game",  # Outer Wilds
        431960: "software",  # Wallpaper Engine
        553850: "game",  # HELLDIVERS 2: known miss, looks like a co-op story
    }
