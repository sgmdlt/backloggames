"""Disk-backed originals and table thumbnails shared across profiles."""
import asyncio
import argparse
import logging
import re
from collections.abc import Awaitable, Callable, Iterable
from hashlib import sha1
from io import BytesIO
from pathlib import Path
import tempfile

from PIL import Image, ImageOps

from backlog.sources import SourceHTTPError, error_text

log = logging.getLogger(__name__)

THUMBNAIL = "thumb-v1"
PREFETCH_LIMIT = 256


def cover_key(url: str) -> str:
    return sha1(url.encode()).hexdigest()[:16]


def _write_atomic(path: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(data)
            file.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def original_media_type(path: Path) -> str:
    with path.open("rb") as file:
        magic = file.read(12)
    if magic.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if magic.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if magic.startswith(b"RIFF") and magic[8:] == b"WEBP":
        return "image/webp"
    if magic[4:12] == b"ftypavif":
        return "image/avif"
    return "image/jpeg"


def _make_thumbnail(original: Path, path: Path) -> bool:
    try:
        with Image.open(original) as image:
            thumbnail = ImageOps.fit(ImageOps.exif_transpose(image).convert("RGB"),
                                     (160, 75), Image.Resampling.LANCZOS)
            stream = BytesIO()
            thumbnail.save(stream, "WEBP", quality=78)
            _write_atomic(path, stream.getvalue())
            return True
    except (OSError, ValueError, Image.DecompressionBombError):
        return False


class CoverCache:
    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(exist_ok=True)
        self.download_slots = asyncio.Semaphore(6)
        self.pending: dict[str, Callable[[str], Awaitable[bytes | None]]] = {}
        self.active: dict[Path, asyncio.Task] = {}
        self.workers: set[asyncio.Task] = set()

    def path(self, key: str, variant: str) -> Path:
        name = f"{key}.jpg" if variant == "original" else f"{key}-{THUMBNAIL}.webp"
        return self.directory / name

    async def _once(self, path: Path, create: Callable[[], Awaitable[bool]]) -> bool:
        if path.is_file():
            return True
        task = self.active.get(path)
        if task is None:
            async def run():
                try:
                    return await create()
                finally:
                    self.active.pop(path, None)

            task = self.active[path] = asyncio.create_task(run())
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            caller = asyncio.current_task()
            if task.cancelled() and caller and not caller.cancelling():
                return False
            raise

    async def get(self, url: str, variant: str, fetch: Callable[[str], Awaitable[bytes | None]],
                  *, prefetch: bool = False) -> Path | None:
        key = cover_key(url)
        original = self.path(key, "original")
        path = self.path(key, variant)
        if path.is_file():
            return path

        async def download():
            delay = .25
            for attempt in range(2 if prefetch else 1):
                if attempt:
                    await asyncio.sleep(delay)
                try:
                    async with self.download_slots, asyncio.timeout(15):
                        data = await fetch(url)
                except Exception as error:
                    log.warning("Cover request failed: %s", error_text(error))
                    if isinstance(error, SourceHTTPError) and 400 <= error.status < 500:
                        if error.status == 429:
                            delay = error.retry_delay()
                            if delay > 30:
                                return False
                        elif error.status != 408:
                            return False
                    continue
                if not data:
                    return False
                await asyncio.to_thread(_write_atomic, original, data)
                return True
            return False

        if not await self._once(original, download):
            return None
        if variant == "original":
            return original

        async def convert():
            return await asyncio.to_thread(_make_thumbnail, original, path)

        if await self._once(path, convert):
            return path
        return original

    def prefetch(self, urls: Iterable[str], fetch: Callable[[str], Awaitable[bytes | None]]) -> None:
        for url in urls:
            # Requests beyond the prefetch budget can still load on demand.
            if len(self.pending) >= PREFETCH_LIMIT:
                break
            if url and not self.path(cover_key(url), THUMBNAIL).is_file():
                self.pending.setdefault(url, fetch)
        # Reserve two download slots for browser requests.
        for _ in range(min(len(self.pending), 4 - len(self.workers))):
            task = asyncio.create_task(self._prefetch())
            self.workers.add(task)
            task.add_done_callback(self._worker_done)

    def _worker_done(self, task: asyncio.Task) -> None:
        self.workers.discard(task)
        if not task.cancelled() and task.exception():
            asyncio.get_running_loop().call_exception_handler(
                {"message": "Cover prefetch failed", "exception": task.exception()})

    async def _prefetch(self) -> None:
        while self.pending:
            url = next(iter(self.pending))
            fetch = self.pending.pop(url)
            await self.get(url, THUMBNAIL, fetch, prefetch=True)

    async def stop(self) -> None:
        self.pending.clear()
        tasks = [*self.workers, *self.active.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Build thumbnails for previously downloaded covers.")
    parser.add_argument("directory", type=Path, nargs="?", default=Path("covers"))
    args = parser.parse_args()
    if not args.directory.is_dir():
        parser.error(f"Cover directory does not exist: {args.directory}")
    cache = CoverCache(args.directory)
    ready = created = failed = 0
    for original in args.directory.glob("*.jpg"):
        if not re.fullmatch(r"[a-f0-9]{16}", original.stem):
            continue
        thumbnail = cache.path(original.stem, THUMBNAIL)
        if thumbnail.is_file():
            ready += 1
        elif _make_thumbnail(original, thumbnail):
            created += 1
        else:
            failed += 1
    print(f"Created {created} thumbnails, reused {ready}, failed {failed}.")


if __name__ == "__main__":
    main()
