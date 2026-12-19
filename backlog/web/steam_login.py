"""Steam OpenID 2.0 with a fixed provider and direct assertion verification."""
import asyncio
import re
from datetime import UTC, datetime
from urllib.parse import urlencode

import wreq

from backlog.sources import require_success

ENDPOINT = "https://steamcommunity.com/openid/login"
NS = "http://specs.openid.net/auth/2.0"
SELECT = NS + "/identifier_select"
SIGNED = {"op_endpoint", "claimed_id", "identity", "return_to", "response_nonce", "assoc_handle"}


def login_url(origin: str, callback: str) -> str:
    return ENDPOINT + "?" + urlencode({
        "openid.ns": NS, "openid.mode": "checkid_setup", "openid.realm": origin + "/",
        "openid.return_to": callback, "openid.identity": SELECT, "openid.claimed_id": SELECT,
    })


async def check_authentication(fields: dict[str, str]) -> bool:
    async with asyncio.timeout(10):
        response = await wreq.post(ENDPOINT, form=fields | {"openid.mode": "check_authentication"},
                                   redirect=wreq.redirect.Policy.none())
        require_success(response)
        return "is_valid:true" in (await response.text()).splitlines()


async def verify(params: dict[str, str], callback: str) -> str | None:
    fields = {key: value for key, value in params.items() if key.startswith("openid.")}
    identity = fields.get("openid.claimed_id", "")
    match = re.fullmatch(r"https://steamcommunity\.com/openid/id/([0-9]{17})", identity)
    if not match or fields.get("openid.identity") != identity:
        return None
    if (fields.get("openid.ns") != NS or fields.get("openid.mode") != "id_res"
            or fields.get("openid.op_endpoint") != ENDPOINT or fields.get("openid.return_to") != callback
            or not fields.get("openid.sig") or not fields.get("openid.assoc_handle")
            or not SIGNED.issubset(fields.get("openid.signed", "").split(","))):
        return None
    nonce = fields.get("openid.response_nonce", "")
    try:
        sent = datetime.strptime(nonce[:20], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None
    if abs((datetime.now(UTC) - sent).total_seconds()) > 300:
        return None
    return match[1] if await check_authentication(fields) else None
