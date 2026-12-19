from contextlib import closing
import sqlite3
import time
from dataclasses import asdict

from fastapi.testclient import TestClient

from backlog import db, sync
from backlog.catalog import DEFAULT_CATALOG, load_catalog
from backlog.config import Config
from backlog.models import Game
from backlog.sources.machine import Machine
from backlog.web.app import create_app
from tests.test_sync import Stub

CFG = Config(None, None, None, None, {})
MIN = "Processor: AMD Ryzen 5 5600\nMemory: 8 GB\nGraphics: AMD Radeon RX 6600 (8 GB)\nDirectX: 12"
REC = MIN.replace("Memory: 8", "Memory: 16")
DATE = "2026-12-19T12:30:00+00:00"


def test_local_requirements_recompute_without_sync_for_each_profile(tmp_path):
    path = tmp_path / "shared.db"
    with closing(db.connect(path)) as conn, closing(db.connect(path, "friend")) as friend:
        game = db.save(conn, Game("Common", steam_appid=12, hw_verdict="no", gfn=False,
                                  requirements_min=MIN, requirements_recommended=REC,
                                  requirements_checked_at=DATE))
        copy = db.save(friend, Game("Common", steam_appid=12, list="wishlist"))
        machine = Machine("AMD Ryzen 5 5600", "AMD Radeon RX 6600", 16, "Windows")
        db.set_setting(conn, "machine", asdict(machine))
        db.set_setting(friend, "machine", asdict(Machine("", "", 4, "")))
        stub = Stub()
        with TestClient(create_app(path, CFG, stub.sources(), account="me")) as alice, \
             TestClient(create_app(path, CFG, stub.sources(), account="friend")) as bob:
            assert "Отлично" in alice.get("/backlog").text
            panel = alice.get(f"/games/{game.id}/panel").text
            assert "Требования Steam и совместимость ПК" in panel
            assert "16 ГБ" in panel and "8 ГБ" in panel
            assert "Не пойдёт" in bob.get("/wishlist").text
            assert bob.post("/settings", data={"ram_gb": 16, "sync": 0}, follow_redirects=False).status_code == 303
            assert "Неизвестно" in bob.get("/wishlist").text
            assert "Отлично" in alice.get("/backlog").text
            db.update_fields(friend, Game("Common", id=copy.id, gfn=True), ["gfn"])
            assert "GFN" in bob.get("/wishlist").text
            corrected = bob.patch(f"/games/{copy.id}?show_panel=1", data={"hw_override": "runs"})
            assert corrected.status_code == 200 and "Пойдёт · вручную" in corrected.text
            assert not stub.calls


def test_machine_catalog_search_save_and_manual_fallback(tmp_path):
    path = tmp_path / "machine.db"
    app = create_app(path, CFG, Stub().sources())
    with TestClient(app) as client:
        assert "5600" in client.get("/settings/models/cpu", params={"cpu": "rYzEn   5 5600"}).text
        options = client.get("/settings/models/gpu", params={"gpu": "RTX 3060"}).text
        assert "Laptop" in options and "RTX 3060 8 GB" in options and "RTX 3060 12 GB" in options
        response = client.post("/settings", data={"cpu": "Unknown processor", "gpu": "NVIDIA GeForce RTX 3060 12 GB",
                                                  "ram_gb": 32, "vram_gb": 12, "sync": 0}, follow_redirects=False)
        assert response.status_code == 303
        assert "Unknown processor" in client.get("/settings").text
        with closing(db.connect(path)) as conn:
            saved = db.get_setting(conn, "machine", {})
            assert saved["cpu_id"] is None
            assert saved["gpu_id"] == "gpu:rtx-3060-12gb"
            assert saved["vram_gb"] == 12
        client.post("/settings", data={"gpu": "NVIDIA GeForce RTX 3060 12 GB", "vram_gb": 8, "sync": 0})
        with closing(db.connect(path)) as conn:
            saved = db.get_setting(conn, "machine", {})
            assert saved["gpu_id"] == "gpu:rtx-3060-8gb"
            assert saved["vram_gb"] == 8


def test_invalid_catalogue_falls_back_to_the_bundled_version(tmp_path):
    path = tmp_path / "invalid.json"
    path.write_text('{"version":"custom","components":[{"id":"gpu:test","kind":"gpu","name":"Test",'
                    '"score":1,"metric":"sample","directx":"12"}]}')
    assert load_catalog(path).version == load_catalog(DEFAULT_CATALOG).version


def test_existing_shared_library_migrates_without_losing_manual_data(tmp_path):
    path = tmp_path / "old.db"
    with closing(db.connect(path)) as conn, closing(db.connect(path, "friend")) as friend:
        game = db.save(conn, Game("Shared", steam_appid=33, hours_override=11))
        other = db.save(friend, Game("Shared", steam_appid=33, hw_override="runs"))
    with closing(sqlite3.connect(path)) as legacy:
        for name in ("requirements_min", "requirements_recommended", "requirements_checked_at"):
            legacy.execute(f"ALTER TABLE games DROP COLUMN {name}")
        legacy.execute("ALTER TABLE user_games DROP COLUMN hw_context")
    with closing(db.connect(path)) as conn, closing(db.connect(path, "friend")) as friend:
        saved = db.get(conn, game.id)
        assert saved.hours_override == 11
        assert saved.requirements_checked_at is None
        saved.requirements_min = MIN
        db.update_fields(conn, saved, ["requirements_min"])
        assert (db.get(friend, other.id).requirements_min, db.get(friend, other.id).hw_override) == (MIN, "runs")


def test_bundled_catalogue_matching_sample_keeps_mobile_and_memory_variants():
    catalog = load_catalog()
    samples = [
        ("cpu", "Intel(R) Core(TM) i5-8400 CPU @ 2.80GHz", "cpu:core-i5-8400"),
        ("cpu", "AMD Ryzen 5 2600 6-Core Processor", "cpu:ryzen-5-2600"),
        ("cpu", "AMD Ryzen 5 5600X", "cpu:ryzen-5-5600x"),
        ("cpu", "Intel Core i5-1235U", "cpu:core-i5-1235u"),
        ("cpu", "AMD Ryzen 5 5600H", "cpu:ryzen-5-5600h"),
        ("cpu", "Pentium 4 3.0GHz", None),
        ("gpu", "NVIDIA RTX 3060 8GB", "gpu:rtx-3060-8gb"),
        ("gpu", "NVIDIA RTX 3060 12 GB", "gpu:rtx-3060-12gb"),
        ("gpu", "GeForce RTX 3060 Laptop GPU", "gpu:rtx-3060-laptop"),
        ("gpu", "NVIDIA GeForce RTX 3060", None),
        ("gpu", "AMD Radeon RX 6600", "gpu:rx-6600"),
        ("gpu", "Intel Arc A770M", "gpu:arc-a770m"),
    ]
    for kind, query, expected in samples:
        result = catalog.get(kind, query)
        assert (result.id if result else None) == expected, query


def test_ai_fallback_requires_consent_and_skips_known_results(tmp_path, monkeypatch):
    path = tmp_path / "ai.db"
    provider_calls = []
    stub = Stub()
    src = stub.sources()

    def provider(cfg, description):
        provider_calls.append(description)
        if description:
            return src
        no_ai = Stub().sources()
        no_ai.hardware = None
        return no_ai

    monkeypatch.setattr(sync, "real_sources", provider)
    with closing(db.connect(path)) as conn:
        db.set_setting(conn, "machine", asdict(Machine("AMD Ryzen 5 5600", "AMD Radeon RX 6600", 8, "")))
        db.save(conn, Game("Known", steam_appid=17, requirements_min=MIN, requirements_checked_at=DATE))
        unresolved = db.save(conn, Game("Unknown", steam_appid=18, requirements_min="Memory: 4 GB", requirements_checked_at=DATE))
        with TestClient(create_app(path, CFG)) as client:
            assert client.post("/sync").status_code == 200
            assert provider_calls == [None]
            assert client.post("/settings", data={"cpu": "AMD Ryzen 5 5600", "gpu": "AMD Radeon RX 6600",
                                                  "ram_gb": 8, "llm_fallback": "true"}).status_code == 200
            for _ in range(60):
                if "Синхронизация" not in client.get("/sync/status").text:
                    break
                time.sleep(.01)
            assert len(provider_calls) == 2 and provider_calls[1]
            assert stub.calls["hardware"] == 1
            assert "Дополнительная проверка" in client.get(f"/games/{unresolved.id}/panel").text
