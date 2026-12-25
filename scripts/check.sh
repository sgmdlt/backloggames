#!/bin/sh
# Every check a change must pass. Run by CI and by the Claude Code Stop hook.
cd "$(dirname "$0")/.." || exit 1
failed=

uv run --locked python -m pytest -q || failed="$failed tests"
uvx pyright@1.1.414 --pythonpath .venv/bin/python backlog || failed="$failed types"

[ -z "$failed" ] || { echo "FAILED:$failed"; exit 1; }
echo "All checks passed"
