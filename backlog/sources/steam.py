import json
import re
from dataclasses import dataclass
from typing import Literal
from html import unescape
from urllib.parse import unquote

import wreq

from backlog.sources import record_request, require_success, page_path

API = "https://api.steampowered.com"
COMMUNITY = "https://steamcommunity.com"
STORE = "https://store.steampowered.com"
ASSETS = "https://shared.akamai.steamstatic.com/store_item_assets"


@dataclass
class OwnedGame:
    appid: int
    name: str
    playtime_min: int


@dataclass
class StoreInfo:
    name: str
    metacritic: int | None
    price: str | None
    discount_pct: int | None
    released: bool
    requirements_min: str | None
    requirements_recommended: str | None = None
    requirements_complete: bool = True


@dataclass
class PriceInfo:
    price: str | None
    discount_pct: int | None
    released: bool


@dataclass
class StoreMeta:
    description: str
    cover_url: str | None
    kind: Literal["game", "online", "software"] = "game"
    name: str = ""


SOFTWARE = 6  # item type
SINGLE, MULTI, CO_OP, PVP = 2, 1, 9, {36, 49}  # player categories
MULTIPLAYER_TAG = 3859
ONLINE_TAGS = {  # store tags of competitive and endless games
    1718: "MOBA", 1775: "PvP", 3878: "Competitive", 5055: "eSports", 176981: "Battle Royale",
    128: "Massively Multiplayer", 1754: "MMORPG", 1743: "Fighting", 4736: "2D Fighter", 6506: "3D Fighter",
    1100689: "Open World Survival Craft", 1770: "Board Game", 1670: "4X",
}


def _is_online(players: set[int], tags: list[int]) -> bool:
    # Co-op without single-player is usually a story for two, e.g. Split Fiction.
    only_online = bool(players) and SINGLE not in players and (bool(PVP & players) or CO_OP not in players)
    return only_online or (MULTI in players and (not ONLINE_TAGS.keys().isdisjoint(tags) or tags[:1] == [MULTIPLAYER_TAG]))


def parse_meta(data: dict) -> dict[int, StoreMeta]:
    out = {}
    for it in data["response"].get("store_items", []):
        assets = it.get("assets") or {}
        # Newer games keep images under a hashed path, so the URL cannot be guessed from the appid.
        header, fmt = assets.get("header"), assets.get("asset_url_format")
        cover = f"{ASSETS}/{fmt.replace('${FILENAME}', header)}" if header and fmt else None
        players = set((it.get("categories") or {}).get("supported_player_categoryids", []))
        online = _is_online(players, [t["tagid"] for t in it.get("tags", [])])
        out[it["appid"]] = StoreMeta((it.get("basic_info") or {}).get("short_description") or "", cover,
                                     "software" if it.get("type") == SOFTWARE else "online" if online else "game", it.get("name", ""))
    return out


def parse_prices(data: dict) -> dict[int, PriceInfo]:
    out = {}
    for it in data["response"].get("store_items", []):
        best = it.get("best_purchase_option") or {}
        price = best.get("formatted_final_price") or ("Free" if it.get("is_free") else None)
        released = not (it.get("release") or {}).get("is_coming_soon", False)
        out[it["appid"]] = PriceInfo(price, best.get("discount_pct"), released)
    return out


def parse_owned(data: dict) -> list[OwnedGame]:
    return [OwnedGame(g["appid"], g["name"], g.get("playtime_forever", 0))
            for g in data["response"].get("games", [])]


def parse_wishlist(data: dict) -> list[int]:
    return [i["appid"] for i in data["response"].get("items", [])]


def _strip_html(html: str) -> str:
    text = re.sub(r"<br\s*/?>|</?(?:li|p|div)\b[^>]*>", "\n", html, flags=re.IGNORECASE)
    text = unescape(re.sub(r"<[^>]+>", "", text))
    return "\n".join(line.strip() for line in text.splitlines() if line.strip())


def parse_appdetails(data: dict, appid: int) -> StoreInfo | None:
    entry = data.get(str(appid)) or {}
    if not entry.get("success"):
        return None
    d = entry["data"]
    price = d.get("price_overview") or {}
    req = d.get("pc_requirements")
    def requirements(level: str) -> str | None:
        text = req.get(level) if isinstance(req, dict) else None
        return (_strip_html(text) or None) if isinstance(text, str) else None

    return StoreInfo(
        name=d["name"],
        metacritic=(d.get("metacritic") or {}).get("score"),
        price=price.get("final_formatted") or ("Free" if d.get("is_free") else None),
        discount_pct=price.get("discount_percent"),
        released=not d.get("release_date", {}).get("coming_soon", False),
        requirements_min=requirements("minimum"),
        requirements_recommended=requirements("recommended"),
        requirements_complete=(isinstance(req, dict) and all(
            req.get(level) is None or isinstance(req[level], str) for level in ("minimum", "recommended")
        )) or req == [],
    )


def parse_reviews(data: dict) -> int | None:
    items = data["response"].get("store_items", [])
    summary = (items[0].get("reviews") or {}).get("summary_filtered") if items else None
    if not summary or not summary.get("review_count"):
        return None
    return summary["percent_positive"]


async def _get_json(url: str, params: dict[str, str]) -> dict:
    record_request()
    resp = await wreq.get(url, query=params)
    require_success(resp)
    return await resp.json()


async def fetch_owned(key: str, steam_id: str) -> list[OwnedGame]:
    data = await _get_json(f"{API}/IPlayerService/GetOwnedGames/v1/",
                           {"key": key, "steamid": steam_id, "include_appinfo": "1"})
    return parse_owned(data)


@dataclass
class Profile:
    steam_id: str
    name: str


def profile_url(text: str) -> str | None:
    """Public data of a profile given by Steam ID, custom name or link."""
    text = text.strip()
    if re.fullmatch(r"[\w-]+", text):
        path = f"/profiles/{text}" if re.fullmatch(r"\d{17}", text) else f"/id/{text}"
    else:
        path = page_path(text if "://" in text else f"https://{text}", "steamcommunity.com") or ""
    m = re.match(r"/(profiles/\d{17}|id/[\w-]+)", path)
    return f"{COMMUNITY}/{m[1]}/?xml=1" if m else None


def parse_profile(xml: str) -> Profile | None:
    steam_id = re.search(r"<steamID64>(\d{17})</steamID64>", xml)
    name = re.search(r"<steamID><!\[CDATA\[(.*?)\]\]></steamID>", xml)
    return Profile(steam_id[1], name[1] if name else steam_id[1]) if steam_id else None


async def find_friend(text: str, key: str | None) -> Profile | str:
    """The profile if its library can be read, else an explanation for the user."""
    if not key:
        return "Сначала сохраните свой ключ Steam: без него чужую библиотеку не загрузить"
    url = profile_url(text)
    if not url:
        return "Нужен Steam ID из 17 цифр или ссылка вида steamcommunity.com/id/…"
    record_request()
    resp = await wreq.get(url, redirect=wreq.redirect.Policy.limited(3))
    profile = parse_profile(await resp.text()) if resp.status.is_success() else None
    if not profile:
        return "Профиль не найден"
    if not await fetch_owned(key, profile.steam_id):
        return (f"Игры {profile.name} скрыты. Друг может открыть их в Steam: "
                "Редактировать профиль → Приватность → Доступ к игровой информации → Открытый")
    return profile


async def fetch_wishlist(steam_id: str) -> list[int]:
    return parse_wishlist(await _get_json(f"{API}/IWishlistService/GetWishlist/v1/", {"steamid": steam_id}))


async def fetch_appdetails(appid: int) -> StoreInfo | None:
    return parse_appdetails(await _get_json(f"{STORE}/api/appdetails", {"appids": str(appid), "cc": "us"}), appid)


async def fetch_review_pct(appid: int) -> int | None:
    req = {"ids": [{"appid": appid}], "context": {"language": "english", "country_code": "US"},
           "data_request": {"include_reviews": True}}
    data = await _get_json(f"{API}/IStoreBrowseService/GetItems/v1/", {"input_json": json.dumps(req)})
    return parse_reviews(data)


BATCH = 100


async def _get_items(appids: list[int], language: str, data_request: dict) -> list[dict]:
    """One GetItems response per BATCH apps."""
    pages = []
    for i in range(0, len(appids), BATCH):
        req = {"ids": [{"appid": a} for a in appids[i:i + BATCH]],
               "context": {"language": language, "country_code": "US"}, "data_request": data_request}
        pages.append(await _get_json(f"{API}/IStoreBrowseService/GetItems/v1/", {"input_json": json.dumps(req)}))
    return pages


async def fetch_cover(url: str) -> bytes | None:
    record_request()
    resp = await wreq.get(url, emulation=wreq.Emulation.Chrome147)  # HLTB images need a browser TLS handshake
    if resp.status.as_int() == 404:
        return None
    require_success(resp)
    return bytes(await resp.bytes())


async def fetch_prices(appids: list[int]) -> dict[int, PriceInfo]:
    """Price, discount and release state for many apps."""
    out: dict[int, PriceInfo] = {}
    for data in await _get_items(appids, "english", {"include_release": True}):
        out |= parse_prices(data)
    return out


async def fetch_meta(appids: list[int]) -> dict[int, StoreMeta]:
    """Russian short description (Steam falls back to English) and cover for many apps."""
    out: dict[int, StoreMeta] = {}
    for data in await _get_items(appids, "russian", {
            "include_assets": True, "include_basic_info": True, "include_categories": True, "include_tag_count": 8}):
        out |= parse_meta(data)
    return out


# Wishlist categories. Writing needs the user's session access token, not the Web API key.
# The steamLoginSecure cookie holds it as "<steamid>||<token>" (URL-encoded as %7C%7C).
WISHLIST = f"{API}/IWishlistService"


def access_token(raw: str) -> str:
    """Accept either the bare token or the whole steamLoginSecure cookie value."""
    raw = unquote(raw.strip())
    return raw.split("||", 1)[1] if "||" in raw else raw


def parse_categories(data: dict) -> dict[str, str]:
    return {c["name"]: c["categoryid"] for c in data["response"].get("categories", [])}


def plan_category(current: list[int], top: list[int]) -> tuple[list[int], list[int]]:
    """Members to remove and to add so the category holds exactly `top`."""
    return [a for a in current if a not in top], [a for a in top if a not in current]


async def _wishlist_call(method: str, token: str, req: dict, post: bool = False) -> dict:
    url = f"{WISHLIST}/{method}/v1/"
    params = {"access_token": token, "input_json": json.dumps(req)}
    if post:
        record_request()
        resp = await wreq.post(url, query={"access_token": token}, form={"input_json": params["input_json"]})
    else:
        record_request()
        resp = await wreq.get(url, query=params)
    if not resp.status.is_success():
        raise RuntimeError(f"{method}: HTTP {resp.status.as_int()} (token expired?)")
    return await resp.json()


async def push_category(token: str, steam_id: str, name: str, appids: list[int]) -> None:
    """Make wishlist category `name` contain exactly `appids` (creating it if needed)."""
    token = access_token(token)
    categories = parse_categories(await _wishlist_call("GetWishlistCategories", token, {}))
    categoryid = categories.get(name)
    current: list[int] = []
    if categoryid:
        req = {"steamid": steam_id, "context": {"language": "english", "country_code": "US"},
               "filters": {"category_ids": [categoryid]}, "page_size": 500}
        data = await _wishlist_call("GetWishlistSortedFiltered", token, req)
        current = [it["appid"] for it in data["response"].get("items", [])]
    remove, add = plan_category(current, appids)
    if remove:
        await _wishlist_call("SetWishlistItemCategoryBulk", token,
                             {"appids": remove, "categoryid": categoryid, "remove": True}, post=True)
    if add:
        target = {"categoryid": categoryid} if categoryid else {"category_name": name}
        await _wishlist_call("SetWishlistItemCategoryBulk", token, {"appids": add, **target}, post=True)


def _requirements_text(spec: dict) -> str | None:
    lines = []
    for key, label in (("os_version", "OS"), ("processor", "Processor"), ("memory", "Memory"),
                       ("graphics", "Graphics"), ("directx", "DirectX"), ("storage", "Storage"),
                       ("sound_card", "Sound Card"), ("additional_notes", "Additional Notes")):
        value = spec.get(key)
        if isinstance(value, dict):
            value = f"{value['amount']} {value['units']}" if value.get("amount") and value.get("units") else ""
        if isinstance(value, str) and value.strip():
            lines.append(f"{label}: {value.strip()}")
    return "\n".join(lines) or None


def complete_minimum(text: str | None) -> bool:
    return bool(text and all(label in text for label in ("Processor:", "Memory:", "Graphics:")))


def parse_details(data: dict) -> dict[int, StoreInfo]:
    out = {}
    for item in data["response"].get("store_items", []):
        if not item.get("appid") or not item.get("name"):
            continue
        extra = item.get("extra_details") or {}
        platforms = (extra.get("system_requirements") or {}).get("platforms", [])
        windows = next((p for p in platforms if p.get("platform") == 1), {})
        minimum = _requirements_text(windows.get("minimum") or {})
        recommended = _requirements_text(windows.get("recommended") or {})
        if not complete_minimum(minimum):
            continue
        appid = item["appid"]
        price = parse_prices({"response": {"store_items": [item]}})[appid]
        out[appid] = StoreInfo(item["name"], (extra.get("metacritic") or {}).get("score"),
                               price.price, price.discount_pct, price.released, minimum, recommended)
    return out


async def fetch_details(appids: list[int]) -> dict[int, StoreInfo]:
    pages = await _get_items(appids, "english", {"include_extra_details": True, "include_release": True})
    return {key: value for page in pages for key, value in parse_details(page).items()}
