---
name: verify
description: Check a change by running the real app with a throwaway library, the way a user would. Use before committing or saying a change to backlog/ works.
---

`uv run backlog` in the repo root opens the owner's real `backlog.db`, so use `run.sh`, which
starts the same app on an empty library without any keys.

1. Fresh clone only: `uv sync --locked && uv run playwright install chromium`
   (without Chromium the browser tests are skipped, not failed).
2. In the background: `d=$(mktemp -d); echo "$d"; sh .claude/skills/verify/run.sh "$d"`
3. Add test data once http://127.0.0.1:8765 answers:

       curl -sf -o /dev/null http://127.0.0.1:8765/games -d title=Celeste -d f_list=backlog -d platform=Switch

4. Drive the part that changed with Playwright and take a screenshot, starting from:

   ```python
   from playwright.sync_api import sync_playwright
   with sync_playwright() as p:
       page = p.chromium.launch().new_page()  # launch(channel="chrome") for system Chrome
       page.goto("http://127.0.0.1:8765/backlog")
       page.get_by_text("Celeste").first.wait_for()
       page.screenshot(path="<the folder from step 2>/shot.png")
   ```

5. Also try something that should fail, e.g. `/games/999/panel` must return 404.
6. Look at the screenshot, report what you saw, stop the server you started.
