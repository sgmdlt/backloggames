import json
from pathlib import Path

from backlog.models import Game
from backlog.sources import gfn, hardware

FX = Path(__file__).parent / "fixtures"


def index():
    return gfn.parse_gfn(json.loads((FX / "gfn_sample.json").read_text()))


def test_gfn_only_available_steam_appids():
    assert index().appids == {1358020, 648580}


def test_gfn_has_by_appid_or_title():
    idx = index()
    assert idx.has(Game("41 Hours", steam_appid=1358020))
    assert not idx.has(Game("Argo", steam_appid=530700))
    assert idx.has(Game("Absolute Drift: Zen Edition™"))
    assert not idx.has(Game("Unknown"))


def test_hardware_prompt_mentions_inputs_and_threshold():
    p = hardware.build_prompt("Memory: 4 GB RAM", "GTX 1660")
    assert "4 GB RAM" in p and "GTX 1660" in p and "minimum" in p
