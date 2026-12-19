import pytest
from fastapi.testclient import TestClient

from backlog import db
from backlog.models import Game
from backlog.sources import steam
from backlog.sources.steam import OwnedGame, Profile
from backlog.web.app import create_app
from tests.test_settings import CFG, FORM, save
from tests.test_sync import Stub

FRIEND = "76561198000000002"


@pytest.fixture
def setup(tmp_path):
    path = tmp_path / "t.db"
    conn = db.connect(path)
    db.save(conn, Game("My game"))
    asked = []

    async def find_friend(text, key):
        asked.append((text, key))
        return Profile(FRIEND, "Друг <b>") if "friend" in text else "Профиль не найден"
    sources = Stub(owned=[OwnedGame(7, "Friend game", 0)]).sources()
    with TestClient(create_app(path, CFG, sources, find_friend=find_friend)) as client:
        yield client, conn, tmp_path, asked


def wait_sync(client):
    import time
    while "Синхронизация" in client.get("/sync/status").text:
        time.sleep(0.02)


def test_friend_library_is_kept_apart(setup):
    client, conn, tmp_path, _ = setup
    assert client.post("/friends", data={"friend": "friend"}, follow_redirects=False).headers["location"] == "/backlog"
    wait_sync(client)
    html = client.get("/backlog").text
    assert "Friend game" in html and "My game" not in html and "Друг &lt;b&gt;" in html
    assert [g.title for g in db.all_games(conn)] == ["My game"]
    assert db.friends(conn) == {FRIEND: "Друг <b>"}

    client.post("/profile", data={"profile": ""})
    html = client.get("/backlog").text
    assert "My game" in html and "Friend game" not in html


def test_unknown_friend_shows_error_and_changes_nothing(setup):
    client, conn, _, _ = setup
    assert "Профиль не найден" in client.post("/friends", data={"friend": "nobody"}).text
    assert "My game" in client.get("/backlog").text
    assert not db.friends(conn)


def test_friend_uses_my_keys_but_own_machine(setup):
    client, conn, _, asked = setup
    save(client, steam_api_key="my-key")
    client.post("/friends", data={"friend": "friend"})
    wait_sync(client)
    assert asked == [("friend", "my-key")]
    html = client.get("/settings").text
    assert f'value="{FORM["gpu"]}"' not in html and 'name="steam_api_key"' not in html
    client.post("/settings", data=FORM | {"gpu": "Friend GPU"})
    wait_sync(client)
    assert db.get_setting(conn, "machine", {})["gpu"] == FORM["gpu"]
    assert 'value="Friend GPU"' in client.get("/settings").text
    assert db.get_setting(conn, "keys", {})["steam_id"] == FORM["steam_id"]


def test_stale_tab_cannot_edit_another_profile(setup, tmp_path):
    client, conn, _, _ = setup
    mine = db.all_games(conn)[0].id
    client.post("/friends", data={"friend": "friend"})
    wait_sync(client)
    r = client.patch(f"/games/{mine}", data={"status": "done"}, headers={"X-Profile": "me"})
    assert r.status_code == 409 and r.headers["HX-Refresh"] == "true"
    assert "Friend game" in client.get("/backlog").text
    assert client.patch(f"/games/{mine}", data={"hype": "Low"}, headers={"X-Profile": FRIEND}).status_code == 404
    with db.connect(tmp_path / "t.db", FRIEND) as friend:
        own = db.all_games(friend)[0].id
    assert client.patch(f"/games/{own}", data={"hype": "Low"}, headers={"X-Profile": FRIEND}).status_code == 204


def test_choice_survives_restart_and_friend_can_be_removed(setup, tmp_path):
    client, conn, _, _ = setup
    client.post("/friends", data={"friend": "friend"})
    wait_sync(client)
    with TestClient(create_app(tmp_path / "t.db", CFG, Stub().sources())) as again:
        assert "Friend game" in again.get("/backlog").text
    client.post(f"/friends/{FRIEND}/delete")
    assert "My game" in client.get("/backlog").text
    assert FRIEND not in db.friends(conn)


@pytest.mark.parametrize("text, url", [
    (" 76561197960287930 ", "https://steamcommunity.com/profiles/76561197960287930/?xml=1"),
    ("https://steamcommunity.com/id/gabelogannewell/", "https://steamcommunity.com/id/gabelogannewell/?xml=1"),
    ("steamcommunity.com/profiles/76561197960287930", "https://steamcommunity.com/profiles/76561197960287930/?xml=1"),
    ("gabelogannewell", "https://steamcommunity.com/id/gabelogannewell/?xml=1"),
    ("https://evil.com/id/x", None), ("", None)])
def test_profile_url(text, url):
    assert steam.profile_url(text) == url


def test_parse_profile():
    xml = "<profile><steamID64>76561197960287930</steamID64><steamID><![CDATA[Rabscuttle]]></steamID></profile>"
    assert steam.parse_profile(xml) == Profile("76561197960287930", "Rabscuttle")
    assert steam.parse_profile("<response><error><![CDATA[not found]]></error></response>") is None
