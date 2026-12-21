"""GeForce Now catalog via the GraphQL endpoint the official games page uses (body is raw GraphQL)."""
from dataclasses import dataclass

import wreq

from backlog.models import Game, clean_title
from backlog.sources import record_request

URL = "https://api-prod.nvidia.com/services/gfngames/v1/gameList"
QUERY = ('{ apps(country:"US" language:"en_US" after:"%s") { numberReturned '
         "pageInfo { endCursor hasNextPage } items { title variants { appStore storeId } } } }")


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


def parse_page(data: dict) -> tuple[list[dict], str | None]:
    """Items of one catalog page and the cursor of the next one (None on the last page)."""
    apps = data["data"]["apps"]
    page = apps["pageInfo"]
    return apps["items"], page["endCursor"] if page["hasNextPage"] else None


def index(items: list[dict]) -> GfnIndex:
    appids = {int(v["storeId"]) for x in items for v in x["variants"]
              if v["appStore"] == "STEAM" and str(v.get("storeId", "")).isdigit()}
    return GfnIndex(appids, {_key(x["title"]) for x in items})


async def fetch_gfn() -> GfnIndex:
    items: list[dict] = []
    cursor: str | None = ""
    while cursor is not None:
        record_request()
        resp = await wreq.post(URL, body=QUERY % cursor, headers={"Content-Type": "application/json"})
        if not resp.status.is_success():
            raise RuntimeError(f"GFN catalog: HTTP {resp.status.as_int()}")
        page, cursor = parse_page(await resp.json())
        items += page
    return index(items)
