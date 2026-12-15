"""GeForce Now public supported-games list."""
import re
from dataclasses import dataclass

import wreq

from backlog.models import Game, clean_title

URL = "https://static.nvidiagrid.net/supported-public-game-list/locales/gfnpc-en-US.json"


def _key(title: str) -> str:
    return clean_title(title).casefold()


@dataclass
class GfnIndex:
    appids: set[int]
    titles: set[str]

    def has(self, g: Game) -> bool:
        if g.steam_appid is not None:
            return g.steam_appid in self.appids
        return _key(g.title) in self.titles


def parse_gfn(data: list[dict]) -> GfnIndex:
    available = [x for x in data if x.get("status") == "AVAILABLE"]
    appids = {int(m.group(1)) for x in available if (m := re.search(r"/app/(\d+)", x.get("steamUrl") or ""))}
    return GfnIndex(appids, {_key(x["title"]) for x in available})


async def fetch_gfn() -> GfnIndex:
    resp = await wreq.get(URL)
    if not resp.status.is_success():
        raise RuntimeError(f"GFN list: HTTP {resp.status.as_int()}")
    return parse_gfn(await resp.json())
