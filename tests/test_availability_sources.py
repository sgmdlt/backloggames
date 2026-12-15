import json
from pathlib import Path

from backlog.models import Game
from backlog.sources import gfn, hardware

FX = Path(__file__).parent / "fixtures"


def page():
    return json.loads((FX / "gfn_page.json").read_text())


def test_gfn_page_parses_items_and_cursor():
    items, cursor = gfn.parse_page(page())
    assert len(items) == 5
    assert cursor == page()["data"]["apps"]["pageInfo"]["endCursor"]
    assert gfn.parse_page({"data": {"apps": {"items": [], "pageInfo": {"hasNextPage": False}}}}) == ([], None)


def test_gfn_has_by_steam_appid_or_title():
    idx = gfn.index(gfn.parse_page(page())[0])
    assert idx.has(Game("Chants of Sennaar", steam_appid=1931770))
    assert not idx.has(Game("Hades", steam_appid=1145360))
    assert idx.has(Game("Absolute Drift: Zen Edition™"))
    assert not idx.has(Game("Unknown"))


def test_hardware_prompt_mentions_inputs_and_threshold():
    p = hardware.build_prompt("Memory: 4 GB RAM", "GTX 1660")
    assert "4 GB RAM" in p and "GTX 1660" in p and "minimum" in p
