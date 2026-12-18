import asyncio
import io
from pathlib import Path

import httpx
import pytest
from PIL import Image

from uyerip.adapters.artwork import TidalArtwork, resize_jpeg, save_cover
from uyerip.adapters.tidal.http import RetryPolicy
from uyerip.services.errors import InvalidInputError, MediaError, TidalApiError

COVER = "1a2b3c4d-1111-2222-3333-444455556666"


def jpeg(size: int) -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (size, size), "red").save(output, format="JPEG")
    return output.getvalue()


def make_artwork(handler: httpx.MockTransport, retry: RetryPolicy) -> TidalArtwork:
    return TidalArtwork(httpx.AsyncClient(transport=handler), retry=retry)


async def test_concurrent_requests_share_one_download(retry: RetryPolicy) -> None:
    urls: list[str] = []
    gate = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        await gate.wait()
        return httpx.Response(200, content=b"jpeg")

    artwork = make_artwork(httpx.MockTransport(handler), retry)
    first = asyncio.create_task(artwork.get_cover(COVER, 640))
    second = asyncio.create_task(artwork.get_cover(COVER.upper(), 640))
    await asyncio.sleep(0)
    gate.set()

    assert await first == await second == b"jpeg"
    assert await artwork.get_cover(COVER, 640) == b"jpeg"
    assert urls == [
        "https://resources.tidal.com/images/1a2b3c4d/1111/2222/3333/444455556666/640x640.jpg"
    ]


async def test_sizes_are_cached_separately(retry: RetryPolicy) -> None:
    urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        urls.append(request.url.path)
        return httpx.Response(200, content=b"x")

    artwork = make_artwork(httpx.MockTransport(handler), retry)

    await artwork.get_cover(COVER, 80)
    await artwork.get_cover(COVER, 1280)

    assert len(urls) == 2


async def test_cancelled_caller_does_not_cancel_the_shared_download(retry: RetryPolicy) -> None:
    gate = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        await gate.wait()
        return httpx.Response(200, content=b"jpeg")

    artwork = make_artwork(httpx.MockTransport(handler), retry)
    first = asyncio.create_task(artwork.get_cover(COVER, 80))
    second = asyncio.create_task(artwork.get_cover(COVER, 80))
    await asyncio.sleep(0)

    first.cancel()
    gate.set()

    assert await second == b"jpeg"
    with pytest.raises(asyncio.CancelledError):
        await first


async def test_failures_are_retried_and_not_cached(retry: RetryPolicy) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500 if calls <= 3 else 200, content=b"ok")

    artwork = make_artwork(httpx.MockTransport(handler), retry)

    with pytest.raises(TidalApiError, match="3 attempts"):
        await artwork.get_cover(COVER, 80)
    assert await artwork.get_cover(COVER, 80) == b"ok"
    assert calls == 4


async def test_missing_cover_fails_without_retry(retry: RetryPolicy) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(404)

    artwork = make_artwork(httpx.MockTransport(handler), retry)

    with pytest.raises(TidalApiError, match="HTTP 404"):
        await artwork.get_cover(COVER, 80)
    assert calls == 1


@pytest.mark.parametrize(("cover_id", "size"), [("../x", 80), (COVER, 100)])
async def test_invalid_arguments(retry: RetryPolicy, cover_id: str, size: int) -> None:
    artwork = make_artwork(httpx.MockTransport(lambda request: httpx.Response(200)), retry)

    with pytest.raises(InvalidInputError):
        await artwork.get_cover(cover_id, size)


def test_resize_keeps_aspect_and_never_upscales() -> None:
    output = io.BytesIO()
    Image.new("RGB", (400, 200), "blue").save(output, format="JPEG")

    smaller = resize_jpeg(output.getvalue(), 100)
    unchanged = resize_jpeg(output.getvalue(), 800)

    assert Image.open(io.BytesIO(smaller)).size == (100, 50)
    assert unchanged == output.getvalue()


def test_resize_rejects_garbage() -> None:
    with pytest.raises(MediaError, match="cannot be read"):
        resize_jpeg(b"not an image", 100)


def test_save_cover_is_atomic(tmp_path: Path) -> None:
    target = tmp_path / "album" / "cover.jpg"

    save_cover(jpeg(8), target)

    assert target.read_bytes() == jpeg(8)
    assert [path.name for path in target.parent.iterdir()] == ["cover.jpg"]
