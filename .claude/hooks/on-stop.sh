#!/bin/bash
# Claude can't finish while scripts/check.sh fails. Exit 2 sends it back with stderr.
cd "$CLAUDE_PROJECT_DIR" || exit 2
state=$(git rev-parse --absolute-git-dir)

# Skip when the code is the same as at the last green run
code=$(git ls-files -co --exclude-standard -- backlog tests scripts config.toml pyproject.toml uv.lock \
  | xargs -d '\n' sha1sum 2>/dev/null | sha1sum)
[ "$code" = "$(cat "$state/check.passed" 2>/dev/null)" ] && exit 0

if sh scripts/check.sh > "$state/check.log" 2>&1 < /dev/null; then
  echo "$code" > "$state/check.passed"
  rm -f "$state/check.tries"
  exit 0
fi

# Still failing after three tries, so let Claude stop
echo try >> "$state/check.tries"
if [ "$(wc -l < "$state/check.tries")" -gt 3 ]; then
  rm -f "$state/check.tries"
  echo '{"systemMessage": "scripts/check.sh is still failing after three tries"}'
  exit 0
fi

tail -n 80 "$state/check.log" | tail -c 8000 >&2
echo "scripts/check.sh failed. If a check is wrong, don't work around it: say what's blocking you." >&2
echo "Checks failed"
exit 2
