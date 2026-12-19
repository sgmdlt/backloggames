"""Run reproducible browser and Sync measurements with synthetic profiles."""
import argparse
import asyncio
from collections import Counter
from io import BytesIO
import json
from pathlib import Path
from starlette.responses import FileResponse, Response
import random
import socket
import sys
import statistics
import subprocess
import tempfile
import threading
import time
from typing import Any

import httpx
from PIL import Image
import uvicorn

from backlog import db, sync
from backlog.config import Config
from backlog.models import Game
from backlog.sources import Match
from backlog.sources.gfn import GfnIndex
from backlog.sources.steam import OwnedGame, StoreMeta
from backlog.web.app import create_app

CDN = {
    "https://unpkg.com/htmx.org@2.0.4": "node_modules/htmx.org/dist/htmx.min.js",
    "https://cdn.jsdelivr.net/npm/@tailwindcss/browser@4": "tailwind-browser.js",
    "https://cdn.jsdelivr.net/npm/flowbite@2.5.2/dist/flowbite.min.js": "node_modules/flowbite/dist/flowbite.min.js",
}


def fixtures(size):
    rng = random.Random(73)
    images = {}
    for i in range(24):
        pixels = rng.randbytes(460 * 215 * 3)
        stream = BytesIO()
        Image.frombytes("RGB", (460, 215), pixels).save(stream, "JPEG", quality=85)
        images[f"https://fixture.invalid/{i}.jpg"] = stream.getvalue()
    return [Game(f"Fixture {i:05}", steam_appid=i,
                 list="backlog" if i % 2 else "wishlist",
                 cover_url=list(images)[i % len(images)], description="Synthetic game",
                 hours_auto=None if i % 10 == 1 else 12, score_auto=80)
            for i in range(1, size + 1)], images


def fake_sources(games, images):
    calls = Counter()

    def source(name: str, result: Any, delay: float = .002):
        async def fetch(*args: Any) -> Any:
            calls[name] += 1
            await asyncio.sleep(delay)
            return result(*args) if callable(result) else result
        return fetch

    def meta(ids):
        requested = set(ids)
        return {g.steam_appid: StoreMeta(g.description, g.cover_url, name=g.title)
                for g in games if g.steam_appid in requested}

    return sync.Sources(
        owned=source("owned", [OwnedGame(g.steam_appid, g.title, 0) for g in games if g.list == "backlog"], .025),
        wishlist=source("wishlist", [g.steam_appid for g in games if g.list == "wishlist"], .025),
        appdetails=source("store", None), review_pct=source("reviews", 80),
        hltb=source("hltb", lambda title, appid: None if appid and appid % 20 == 1 else Match(title, 12), .012),
        metacritic=source("metacritic", None), opencritic=None,
        gfn=source("gfn", GfnIndex(set(), set()), .025), hardware=None,
        prices=source("prices", {}, .025),
        meta=source("meta", meta, .025),
        cover=source("cover", images.get, .015), fallback_cover=source("fallback", ""),
        hltb_page=source("hltb_page", None), metacritic_page=source("metacritic_page", None),
    ), calls


async def wait_for_server(server, thread):
    for _ in range(500):
        if server.started:
            return
        if not thread.is_alive():
            break
        await asyncio.sleep(.01)
    raise RuntimeError("Benchmark server did not start")


async def browser_pages(browser, url):
    measurements = {}
    for name in ("backlog", "wishlist"):
        context = await browser.new_context(viewport={"width": 1440, "height": 900})
        page = await context.new_page()
        cdp = await context.new_cdp_session(page)
        await cdp.send("Network.enable")
        finished = []
        cdp.on("Network.loadingFinished", lambda event: finished.append(event["encodedDataLength"]))
        for mode in ("cold", "warm"):
            finished.clear()
            start = time.perf_counter()
            await page.goto(f"{url}/{name}", wait_until="domcontentloaded", timeout=90000)
            await page.locator("tr[data-title]").first.wait_for(state="visible")
            await page.wait_for_function(
                """() => getComputedStyle(document.getElementById('table')).overflowY === 'auto'""",
                timeout=90000,
            )
            rows_ms = (time.perf_counter() - start) * 1000
            await page.wait_for_function(
                """() => [...document.querySelectorAll('#table img')].some(
                    img => img.naturalWidth && img.getBoundingClientRect().top < innerHeight)""",
                timeout=90000,
            )
            covers_ms = (time.perf_counter() - start) * 1000
            # Use a fixed observation window. A large document may keep
            # discovering lazy images and never reach network idle.
            await asyncio.sleep(max(0, 2 - (time.perf_counter() - start)))
            nav = await page.evaluate("performance.getEntriesByType('navigation')[0].toJSON()")
            requests, wire_bytes = len(finished), sum(finished)
            interaction = await page.evaluate("""async () => {
                const table = document.querySelector('#table'), frames = [];
                let last = performance.now();
                for (let i = 0; i < 12; i++) {
                    await new Promise(requestAnimationFrame);
                    const now = performance.now();
                    frames.push(now - last);
                    last = now;
                    table.scrollTop += 240;
                }
                table.scrollTop = 0;
                const input = document.querySelector('#q');
                const start = performance.now();
                input.value = 'Fixture 000';
                input.dispatchEvent(new Event('input', {bubbles: true}));
                await new Promise(requestAnimationFrame);
                await new Promise(requestAnimationFrame);
                return {scroll_max_frame_ms: Math.max(...frames), search_ms: performance.now() - start};
            }""")
            measurements[f"{name}_{mode}"] = {
                "server_ms": nav["responseStart"] - nav["requestStart"], "rows_ms": rows_ms,
                "visible_cover_ms": covers_ms, "requests": requests, "wire_bytes": wire_bytes,
                **interaction,
            }
        await context.close()
    return measurements


async def measure(root, size, browser, cdn_dir=None):
    root.mkdir()
    games, images = fixtures(size)
    src, calls = fake_sources(games, images)
    sync_path = root / "sync.db"
    conn = db.connect(sync_path)
    progress = sync.Progress()
    results = {}
    for mode in ("first", "repeat"):
        calls.clear()
        start = time.perf_counter()
        task = asyncio.create_task(sync.sync_all(conn, src, {}, progress))
        stages = {}
        visible = None
        while not task.done():
            if visible is None and conn.execute(
                "SELECT count(*) FROM games WHERE description IS NOT NULL AND cover_url != ''"
            ).fetchone()[0] == size:
                visible = (time.perf_counter() - start) * 1000
            stage = getattr(progress, "stage", progress.current)
            if stage and not stage.startswith("Fixture"):
                stages.setdefault(stage, round((time.perf_counter() - start) * 1000, 2))
            await asyncio.sleep(.003)
        await task
        total = (time.perf_counter() - start) * 1000
        results[mode] = {"total_ms": total, "data_ready_ms": visible or total,
                         "calls": dict(calls), "stage_start_ms": stages}
    conn.close()
    output = {"games": size, "sync": results}
    if browser is None:
        return output

    path = root / "browser.db"
    conn = db.connect(path)
    with conn:
        conn.executemany(
            """INSERT INTO games(title,list,status,steam_appid,description,cover_url,hours_auto,score_auto)
               VALUES (?,?,?,?,?,?,?,?)""",
            [(g.title, g.list, g.status, g.steam_appid, g.description, g.cover_url, g.hours_auto, g.score_auto)
             for g in games],
        )
    conn.close()
    app = create_app(path, Config(None, None, None, None, {}), sources=src)
    if cdn_dir:
        @app.middleware("http")
        async def replay_cdn(request, call_next):
            if request.url.path.startswith("/benchmark-cdn/"):
                index = int(request.url.path.rsplit("/", 1)[1])
                return FileResponse(cdn_dir / list(CDN.values())[index], media_type="text/javascript",
                                    headers={"Cache-Control": "public, max-age=3600"})
            response = await call_next(request)
            if request.url.path not in ("/backlog", "/wishlist"):
                return response
            body = b"".join([chunk async for chunk in response.body_iterator])
            for i, url in enumerate(CDN):
                body = body.replace(url.encode(), f"/benchmark-cdn/{i}".encode())
            return Response(body, media_type="text/html")

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            await wait_for_server(server, thread)
            url = f"http://127.0.0.1:{sock.getsockname()[1]}"
            output["browser"] = await browser_pages(browser, url)
            async with httpx.AsyncClient(base_url=url) as client:
                output["html_bytes"] = {name: len((await client.get(f"/{name}")).content)
                                        for name in ("backlog", "wishlist")}
        finally:
            server.should_exit = True
            thread.join(10)
    return output


def report(samples):
    def median(values):
        first = values[0]
        if isinstance(first, dict):
            keys = set().union(*(value.keys() for value in values))
            return {key: median([value[key] for value in values if key in value]) for key in sorted(keys)}
        return round(statistics.median(values), 2)
    return {"samples": len(samples), **median(samples)}


async def main():
    from playwright.async_api import async_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", type=int, nargs="+", default=[1000, 5000])
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--chromium", help="Use an installed Chrome/Chromium executable")
    parser.add_argument("--temp-dir", type=Path, help="Parent directory for temporary databases")
    parser.add_argument("--revision", help="Source revision when running against a separate checkout")
    parser.add_argument("--cdn-dir", type=Path, help="Replay baseline CDN dependencies from this directory")
    args = parser.parse_args()
    if min(args.sizes) < 2 or args.repeat < 1:
        parser.error("Need at least two games per run and one repeat")
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(executable_path=args.chromium)
        with tempfile.TemporaryDirectory(prefix="backlog-benchmark-", dir=args.temp_dir) as directory:
            root = Path(directory)
            measurements = []
            for size in args.sizes:
                samples = []
                for i in range(args.repeat):
                    print(f"{size} games, sample {i + 1}/{args.repeat}", file=sys.stderr)
                    samples.append(await measure(root / f"{size}-{i}", size, browser, args.cdn_dir))
                measurements.append(report(samples))
        print(json.dumps({"revision": args.revision or subprocess.check_output(
                              ["git", "rev-parse", "HEAD"], text=True).strip(),
                          "temp_dir": str(args.temp_dir or tempfile.gettempdir()),
                          "chromium": browser.version, "simulated_sources": True,
                          "cdn_replay": bool(args.cdn_dir), "measurements": measurements}, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
