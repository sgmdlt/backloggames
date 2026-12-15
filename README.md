# Backlog ranker

1. `cp .env.example .env` and fill `STEAM_API_KEY` (https://steamcommunity.com/dev/apikey), `STEAM_ID` (SteamID64) and one LLM key: `GEMINI_API_KEY` (https://aistudio.google.com/apikey, free tier) or `ANTHROPIC_API_KEY`.
2. Edit `config.toml` if your hardware differs.
3. `uv run backlog`, open http://127.0.0.1:8000.
4. Click **Sync**: library and wishlist come from Steam.
