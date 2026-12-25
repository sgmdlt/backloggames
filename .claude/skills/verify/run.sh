#!/bin/sh
# Start the app on port 8765 with an empty library in the folder given as $1.
# The app reads the DB, .env and covers from the current folder, so nothing personal is used.
set -eu
repo=$(cd "$(dirname "$0")/../../.." && pwd)
cp "$repo/config.toml" "$1/"
cd "$1"
exec env -u STEAM_API_KEY -u STEAM_ID -u ANTHROPIC_API_KEY -u GEMINI_API_KEY \
  -u OPENCRITIC_API_KEY -u TWITCH_CLIENT_ID -u TWITCH_CLIENT_SECRET \
  uv run --project "$repo" python -c '
from pathlib import Path
import uvicorn
from backlog.config import load_config
from backlog.web.app import create_app
uvicorn.run(create_app(Path("backlog.db"), load_config()), host="127.0.0.1", port=8765)'
