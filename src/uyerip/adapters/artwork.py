import asyncio
import io
import re
from pathlib import Path
from typing import Final

import httpx
from PIL import Image

from uyerip.adapters.files import atomic_write_bytes
from uyerip.adapters.tidal.http import RetryPolicy
from uyerip.adapters.transfer import check_status, retry_transient
from uyerip.services.errors import InvalidInputError, MediaError
from uyerip.services.jobs import ARTWORK_SIZES

IMAGE_URL: Final = "https://resources.tidal.com/images"

_COVER_ID: Final = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)


class TidalArtwork:
    """Download cover art, sharing one request per cover and size."""

    def __init__(self, client: httpx.AsyncClient, *, retry: RetryPolicy | None = None) -> None:
        self._client = client
        self._retry = retry or RetryPolicy()
        self._tasks: dict[tuple[str, int], asyncio.Task[bytes]] = {}

    async def get_cover(self, cover_id: str, size_px: int) -> bytes:
        """Return JPEG bytes of a square cover; concurrent calls for it share one download."""
        if _COVER_ID.fullmatch(cover_id) is None:
            raise InvalidInputError(f"Invalid cover ID {cover_id!r}")
        if size_px not in ARTWORK_SIZES:
            sizes = ", ".join(map(str, ARTWORK_SIZES))
            raise InvalidInputError(f"Cover size must be one of {sizes}, got {size_px}")

        key = (cover_id.lower(), size_px)
        task = self._tasks.get(key)
        if task is None:
            task = asyncio.ensure_future(self._download(*key))
            self._tasks[key] = task
            task.add_done_callback(lambda done: self._finished(key, done))

        # Shielded so that cancelling one caller does not cancel the others.
        return await asyncio.shield(task)

    def _finished(self, key: tuple[str, int], task: asyncio.Task[bytes]) -> None:
        # Failures are not cached; reading the exception marks it as retrieved.
        if task.cancelled() or task.exception() is not None:
            self._tasks.pop(key, None)

    async def _download(self, cover_id: str, size_px: int) -> bytes:
        url = f"{IMAGE_URL}/{cover_id.replace('-', '/')}/{size_px}x{size_px}.jpg"

        async def attempt() -> bytes:
            response = await self._client.get(url)
            check_status(response, "Cover download")
            return response.content

        return await retry_transient(attempt, self._retry, what="Cover download")


def resize_jpeg(data: bytes, max_px: int) -> bytes:
    """Scale a JPEG down to fit `max_px` on both edges; never upscale."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            if max(image.size) <= max_px:
                return data
            image.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            image.convert("RGB").save(output, format="JPEG", quality=95)
    except OSError as error:
        raise MediaError(f"Cover image cannot be read: {error}") from error
    return output.getvalue()


def save_cover(data: bytes, path: Path) -> None:
    """Write the cover atomically."""
    atomic_write_bytes(path, data)
