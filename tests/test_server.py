from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from fastapi.testclient import TestClient

from backlog import db, sync
from backlog.models import Game
from backlog.web import steam_login
from backlog.web.server import create_server
from tests.test_settings import CFG, MACHINE
from tests.test_sync import Stub

SITE = "https://backlog.test"
OWNER, FRIEND = "76561198000000001", "76561198000000002"
ORIGIN = {"Origin": SITE}


@pytest.fixture
def client(tmp_path, monkeypatch):
    async def verified(fields):
        return fields["openid.sig"] == "valid"

    monkeypatch.setattr(steam_login, "check_authentication", verified)
    path = tmp_path / "test.db"
    with closing(db.connect(path)) as conn:
        db.set_setting(conn, "keys", {"steam_id": OWNER, "steam_api_key": "private-key"})
        db.set_setting(conn, "profile", FRIEND)
        db.save(conn, Game("Owners game"))
    with closing(db.connect(path, FRIEND)) as conn:
        db.save(conn, Game("Friends game"))
    cfg = replace(CFG, gemini_api_key="private-gemini", anthropic_api_key="private-claude",
                  opencritic_api_key="private-opencritic")
    app = create_server(path, cfg, SITE, "Казахстан")
    with TestClient(app, base_url=SITE, follow_redirects=False) as client:
        yield client


def assertion(client, sid=OWNER, **changes):
    start = client.post("/login/steam", headers=ORIGIN)
    dest = urlsplit(start.headers["location"])
    assert dest.netloc == "steamcommunity.com"
    callback = parse_qs(dest.query)["openid.return_to"][0]
    identity = f"https://steamcommunity.com/openid/id/{sid}"
    fields = dict(ns=steam_login.NS, mode="id_res", op_endpoint=steam_login.ENDPOINT, claimed_id=identity,
                  identity=identity, return_to=callback, assoc_handle="test", sig="valid",
                  signed="signed,op_endpoint,claimed_id,identity,return_to,response_nonce,assoc_handle",
                  response_nonce=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZabc"))
    return callback + "&" + urlencode({"openid." + k: v for k, v in (fields | changes).items()})


def test_login_required_and_logout_invalidates_cookie(client):
    assert client.get("/backlog").headers["location"] == "/login"
    assert "Войти через Steam" in client.get("/login").text
    assert client.get("/sync/status", headers={"HX-Request": "true"}).headers["hx-redirect"] == "/login"
    assert client.post("/login/steam", headers={"Origin": "https://other.test"}).status_code == 403
    url = assertion(client)
    result = client.get(url)
    assert result.status_code == 303
    token = client.cookies["__Host-backlog"]
    assert client.get(url).status_code == 400
    assert client.post("/logout", headers=ORIGIN).status_code == 303
    assert client.get("/backlog", headers={"Cookie": "__Host-backlog=" + token}).status_code == 303


@pytest.mark.parametrize("changes", [
    {"sig": "invalid"}, {"signed": "identity"}, {"identity": "https://other.test"},
    {"op_endpoint": "https://other.test"}, {"return_to": SITE}, {"response_nonce": "2000-01-01T00:00:00Zold"},
])
def test_invalid_openid_response(client, changes):
    assert client.get(assertion(client, **changes)).status_code == 401
    assert client.get("/settings").status_code == 303


def test_first_login_creates_an_empty_private_library(client):
    newcomer = "76561198000000003"
    assert client.get(assertion(client, newcomer)).status_code == 303
    assert client.get("/").headers["location"] == "/settings"
    page = client.get("/backlog")
    assert page.status_code == 200
    assert "Owners game" not in page.text and "Friends game" not in page.text
    assert client.get("/games/1/panel").status_code == 404


def test_two_sessions_are_independent(client, monkeypatch):
    configs = []

    def sources(config, machine):
        configs.append(config)
        return Stub().sources()

    monkeypatch.setattr(sync, "real_sources", sources)
    assert client.get(assertion(client)).status_code == 303
    owner_token = client.cookies["__Host-backlog"]
    client.cookies.clear()
    assert client.get(assertion(client, FRIEND)).status_code == 303
    assert client.get("/").headers["location"] == "/settings"
    page = client.get("/settings").text
    assert FRIEND in page and "private-key" not in page and "steam_api_key" not in page
    assert "Определить" not in page and "/friends" not in page
    assert "steamLoginSecure" not in client.get("/wishlist").text
    assert client.get("/settings/detect").status_code == 404
    for route in ("/profile", "/friends", "/friends/" + OWNER + "/delete", "/wishlist/steam-top"):
        assert client.post(route, headers=ORIGIN).status_code in (404, 405)
    assert client.get("/games/1/panel").status_code == 404
    assert client.patch("/games/1", data={"status": "done"}, headers=ORIGIN).status_code == 404
    assert client.post("/sync").status_code == 403
    data = MACHINE | {"steam_id": OWNER, "steam_api_key": "replacement"}
    assert client.post("/settings", data=data, headers=ORIGIN).status_code == 303
    assert [(c.steam_id, c.steam_api_key) for c in configs] == [(FRIEND, "private-key")]
    assert all(getattr(configs[0], name) is None
               for name in ("gemini_api_key", "anthropic_api_key", "opencritic_api_key"))
    friend = client.get("/backlog").text
    assert "Friends game" in friend and "Owners game" not in friend
    owner = client.get("/backlog", headers={"Cookie": "__Host-backlog=" + owner_token}).text
    assert "Owners game" in owner and "Friends game" not in owner


def test_server_requires_secure_origin(tmp_path):
    cfg = replace(CFG, steam_api_key="key")
    with pytest.raises(ValueError, match="BACKLOG_URL"):
        create_server(tmp_path / "test.db", cfg, "http://external.test", "Казахстан")


def test_import_without_machine_uses_server_key(client, monkeypatch):
    calls = []

    def sources(config, machine):
        calls.append((config.steam_api_key, config.steam_id, machine))
        return Stub().sources()

    monkeypatch.setattr(sync, "real_sources", sources)
    client.get(assertion(client, FRIEND))
    assert 'action="/import"' in client.get("/settings").text
    assert client.post("/import", headers=ORIGIN).status_code == 303
    assert calls == [("private-key", FRIEND, None)]
    assert client.get("/").headers["location"] == "/backlog"


def test_login_and_logout_survive_restart(tmp_path, monkeypatch):
    async def verified(fields):
        return fields["openid.sig"] == "valid"

    monkeypatch.setattr(steam_login, "check_authentication", verified)
    path = tmp_path / "restart.db"
    cfg = replace(CFG, steam_api_key="test-key")
    with closing(db.connect(path)) as conn:
        db.save(conn, Game("My saved game"))
    cfg = replace(cfg, steam_id=OWNER)
    with TestClient(create_server(path, cfg, SITE, "Казахстан"),
                    base_url=SITE, follow_redirects=False) as first:
        assert first.get(assertion(first)).status_code == 303
        cookie = {"Cookie": "__Host-backlog=" + first.cookies["__Host-backlog"]}
        assert first.get("/backlog").status_code == 200

    with TestClient(create_server(path, cfg, SITE, "Казахстан"),
                    base_url=SITE, follow_redirects=False) as restarted:
        assert "My saved game" in restarted.get("/backlog", headers=cookie).text
        assert restarted.post("/logout", headers=cookie | ORIGIN).status_code == 303

    with TestClient(create_server(path, cfg, SITE, "Казахстан"),
                    base_url=SITE, follow_redirects=False) as restarted:
        assert restarted.get("/backlog", headers=cookie).headers["location"] == "/login"
