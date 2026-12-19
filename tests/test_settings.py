import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from backlog import db, sync
from backlog.config import Config, with_saved
from backlog.models import Game
from backlog.sources.machine import Machine
from backlog.web.app import create_app
from tests.test_sync import Stub

CFG = Config(None, None, None, None, {"Switch": {"name": "Ryujinx", "requirements": "8 GB"}})
MACHINE = {"cpu": "Ryzen 5", "gpu": "RTX 3060 12 GB", "ram_gb": "16", "os": "Windows 11"}
FORM = {**MACHINE, "steam_id": "76561198000000000"}


@pytest.fixture
def setup(tmp_path):
    path = tmp_path / "t.db"
    conn = db.connect(path)
    sources = Stub().sources()
    sources.hardware = None  # keep verdicts observable after the automatic sync
    detect = lambda: Machine("Detected CPU", "Detected GPU", 32, "Windows 11")
    with TestClient(create_app(path, CFG, sources, detect=detect)) as client:
        yield client, conn


def save(client, **changes):
    r = client.post("/settings", data=FORM | changes, follow_redirects=False)
    for _ in range(100):
        if "Синхронизация" not in client.get("/sync/status").text:
            return r
        time.sleep(0.02)
    raise AssertionError("sync did not finish")


def test_root_opens_settings_until_configured(setup):
    client, _ = setup
    assert client.get("/", follow_redirects=False).headers["location"] == "/settings"
    assert save(client).headers["location"] == "/backlog"
    assert client.get("/", follow_redirects=False).headers["location"] == "/backlog"


def test_empty_key_field_keeps_saved_key(setup):
    client, conn = setup
    save(client, steam_api_key="secret-key")
    save(client, steam_api_key="")
    assert db.get_setting(conn, "keys", {})["steam_api_key"] == "secret-key"


def test_keys_never_rendered(setup):
    client, _ = setup
    save(client, steam_api_key="secret-key")
    html = client.get("/settings").text
    assert "secret-key" not in html and "задан" in html
    assert "76561198000000000" in html and "RTX 3060 12 GB" in html


def test_detect_fills_form_without_saving(setup):
    client, conn = setup
    html = client.get("/settings/detect").text
    assert 'value="Detected CPU"' in html and 'value="32"' in html
    assert db.get_setting(conn, "machine", None) is None


def test_changed_machine_resets_automatic_verdicts_only(setup):
    client, conn = setup
    save(client)
    g = db.save(conn, Game("X", hw_verdict="no", hw_reason="weak", hw_override="runs"))
    db.set_setting(conn, "emu:Switch", "no")
    save(client, gpu="RTX 5090 32 GB")
    g = db.get(conn, g.id)
    assert (g.hw_verdict, g.hw_reason, g.hw_override) == (None, None, "runs")
    assert sync.emu_verdicts(conn, CFG.emulators) == {}


def test_first_or_same_machine_keeps_verdicts(setup):
    client, conn = setup
    g = db.save(conn, Game("X", hw_verdict="no"))
    save(client)
    save(client)
    assert db.get(conn, g.id).hw_verdict == "no"


def test_saving_settings_restarts_running_sync(setup, monkeypatch):
    client, conn = setup
    runs = []

    async def slow(conn, src, emulators, progress, *, prefetch=None):
        runs.append("started")
        try:
            await asyncio.sleep(0.05 if len(runs) > 1 else 60)
        except asyncio.CancelledError:
            runs.append("cancelled")
            raise
        finally:
            progress.running = False
    monkeypatch.setattr(sync, "sync_all", slow)
    client.post("/sync")
    save(client, steam_api_key="fixed")
    assert runs == ["started", "cancelled", "started"]
    assert db.get_setting(conn, "keys", {})["steam_api_key"] == "fixed"


def test_saved_keys_win_over_env():
    cfg = Config("env", "1", None, None, {})
    merged = with_saved(cfg, {"steam_api_key": "saved", "steam_id": ""})
    assert (merged.steam_api_key, merged.steam_id) == ("saved", "1")


def test_hardware_check_needs_machine_and_key():
    keyed = Config(None, None, "k", None, {})
    assert sync.real_sources(keyed, None).hardware is None
    assert sync.real_sources(Config(None, None, None, None, {}), "CPU").hardware is None
    assert sync.real_sources(keyed, "CPU").hardware is not None


def test_relabel_warns_and_reports_result(setup):
    client, conn = setup
    db.save(conn, Game("X", steam_appid=1, status="dropped"))
    db.save(conn, Game("Y", steam_appid=2))
    html = client.get("/settings").text
    assert 'hx-post="/relabel"' in html and "hx-confirm=" in html and "dropped: 1" in html
    assert "Steam не ответил" in client.post("/relabel").text  # the stub returns no metadata
