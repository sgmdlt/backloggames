import os
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path


@dataclass
class Config:
    steam_api_key: str | None
    steam_id: str | None
    anthropic_api_key: str | None
    opencritic_api_key: str | None
    emulators: dict[str, dict]
    gemini_api_key: str | None = None
    hardware_catalog: Path | None = None
    twitch_client_id: str | None = None
    twitch_client_secret: str | None = None


def _read_env(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    pairs = (line.split("=", 1) for line in path.read_text().splitlines() if "=" in line and not line.startswith("#"))
    return {k.strip(): v.strip() for k, v in pairs}


def read_env(root: Path = Path(".")) -> dict[str, str]:
    return {**_read_env(root / ".env"), **os.environ}


def load_config(root: Path = Path(".")) -> Config:
    env = read_env(root)
    toml = tomllib.loads((root / "config.toml").read_text())
    return Config(
        twitch_client_id=env.get("TWITCH_CLIENT_ID") or None,
        twitch_client_secret=env.get("TWITCH_CLIENT_SECRET") or None,
        steam_api_key=env.get("STEAM_API_KEY") or None,
        steam_id=env.get("STEAM_ID") or None,
        anthropic_api_key=env.get("ANTHROPIC_API_KEY") or None,
        opencritic_api_key=env.get("OPENCRITIC_API_KEY") or None,
        emulators=toml.get("emulators", {}),
        gemini_api_key=env.get("GEMINI_API_KEY") or None,
        hardware_catalog=(root / env["HARDWARE_CATALOG"]) if env.get("HARDWARE_CATALOG") else None,
    )


def with_saved(cfg: Config, saved: dict[str, str]) -> Config:
    """Keys entered on the settings page win over .env."""
    return replace(cfg, **{k: v for k, v in saved.items() if v})
