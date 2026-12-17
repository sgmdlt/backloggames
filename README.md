# Backlog ranker

Ranks your Steam library and wishlist into "play first → play last" by length, score, hype and whether your PC can run the game. Runs on your own computer; your games and keys stay there.

## Setup

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/). On Windows, in PowerShell: `winget install astral-sh.uv`, then open a new window.
2. Download this repository (Code → Download ZIP) and unpack it.
3. In the unpacked folder run `uv run backlog` and open http://127.0.0.1:8000. uv installs Python and everything else on the first run.
4. Fill in the settings page: press "Определить" to read your hardware, enter your Steam ID and keys, save. The library starts loading.

Keys: [Steam](https://steamcommunity.com/dev/apikey) for the library, [Gemini](https://aistudio.google.com/apikey) (has a free tier) or Anthropic for the hardware check. All but the Steam ID are optional.

Run `uv run backlog` from the same folder next time. Games and settings are in `backlog.db`, covers in `covers/`; `backlog.db` contains your keys, so do not share it.

Keys can also be set in `.env` (see `.env.example`); the settings page wins. Emulators are listed in `config.toml`.
