import asyncio
import gzip
import os
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from uyerip.adapters.fetch import HttpAudioFetcher
from uyerip.adapters.tidal.http import RetryPolicy
from uyerip.services.errors import TidalApiError
from uyerip.services.models import Quality, StreamInfo

type MakeFetcher = Callable[..., HttpAudioFetcher]

URL = "https://cdn.test/a.flac"


def stream(*urls: str, key: bytes | None = None) -> StreamInfo:
    return StreamInfo(
        urls=urls or (URL,),
        codec="flac",
        extension="flac",
        quality=Quality.LOSSLESS,
        encryption_key=key,
    )


def encrypt(key: bytes, nonce: bytes, data: bytes) -> bytes:
    encryptor = Cipher(algorithms.AES(key), modes.CTR(nonce + bytes(8))).encryptor()
    return encryptor.update(data) + encryptor.finalize()


@pytest.fixture
def make_fetcher(retry: RetryPolicy) -> MakeFetcher:
    def make(transport: httpx.MockTransport, *, chunk_size: int = 1024) -> HttpAudioFetcher:
        client = httpx.AsyncClient(transport=transport)
        return HttpAudioFetcher(client, retry=retry, chunk_size=chunk_size)

    return make


async def test_fetch_reports_progress_and_writes_file(
    tmp_path: Path, make_fetcher: Callable[..., HttpAudioFetcher]
) -> None:
    data = os.urandom(5000)
    fetcher = make_fetcher(httpx.MockTransport(lambda request: httpx.Response(200, content=data)))
    events: list[tuple[int, int | None]] = []

    await fetcher.fetch(
        stream(), tmp_path / "a.part", lambda done, total: events.append((done, total))
    )

    assert (tmp_path / "a.part").read_bytes() == data
    assert events[0] == (0, 5000)
    assert events[-1] == (5000, 5000)
    assert [done for done, _ in events] == sorted(done for done, _ in events)


async def test_fetch_concatenates_urls_with_unknown_total(
    tmp_path: Path, make_fetcher: Callable[..., HttpAudioFetcher]
) -> None:
    parts = {"https://cdn.test/1": b"abc", "https://cdn.test/2": b"def"}
    fetcher = make_fetcher(
        httpx.MockTransport(lambda request: httpx.Response(200, content=parts[str(request.url)]))
    )
    events: list[tuple[int, int | None]] = []

    await fetcher.fetch(
        stream(*parts), tmp_path / "a.part", lambda done, total: events.append((done, total))
    )

    assert (tmp_path / "a.part").read_bytes() == b"abcdef"
    assert {total for _, total in events} == {None}
    assert events[-1][0] == 6


async def test_fetch_decrypts_on_the_fly(
    tmp_path: Path, make_fetcher: Callable[..., HttpAudioFetcher]
) -> None:
    key, nonce = os.urandom(16), os.urandom(8)
    audio = os.urandom(4000)
    encrypted = encrypt(key, nonce, audio)
    fetcher = make_fetcher(
        httpx.MockTransport(lambda request: httpx.Response(200, content=encrypted)),
        chunk_size=333,
    )

    await fetcher.fetch(stream(key=key + nonce), tmp_path / "a.part", lambda done, total: None)

    assert (tmp_path / "a.part").read_bytes() == audio


async def test_fetch_retries_then_succeeds_from_scratch(
    tmp_path: Path, make_fetcher: Callable[..., HttpAudioFetcher]
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503)
        if calls == 2:
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(200, content=b"good")

    fetcher = make_fetcher(httpx.MockTransport(handler))

    await fetcher.fetch(stream(), tmp_path / "a.part", lambda done, total: None)

    assert calls == 3
    assert (tmp_path / "a.part").read_bytes() == b"good"


async def test_fetch_length_mismatch_is_retried_and_removes_part(
    tmp_path: Path, make_fetcher: Callable[..., HttpAudioFetcher]
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, content=b"abc", headers={"Content-Length": "10"})

    fetcher = make_fetcher(httpx.MockTransport(handler))

    with pytest.raises(TidalApiError, match="received 3 of 10"):
        await fetcher.fetch(stream(), tmp_path / "a.part", lambda done, total: None)

    assert calls == 3
    assert not (tmp_path / "a.part").exists()


async def test_fetch_client_error_is_not_retried(
    tmp_path: Path, make_fetcher: Callable[..., HttpAudioFetcher]
) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(403)

    fetcher = make_fetcher(httpx.MockTransport(handler))

    with pytest.raises(TidalApiError, match="HTTP 403"):
        await fetcher.fetch(stream(), tmp_path / "nested" / "a.part", lambda done, total: None)

    assert calls == 1
    assert not (tmp_path / "nested" / "a.part").exists()


async def test_fetch_cancellation_removes_part(
    tmp_path: Path, make_fetcher: Callable[..., HttpAudioFetcher]
) -> None:
    started = asyncio.Event()

    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"x" * 10
            started.set()
            await asyncio.sleep(30)
            yield b"y"

    fetcher = make_fetcher(httpx.MockTransport(lambda request: httpx.Response(200, stream=Slow())))
    task = asyncio.create_task(
        fetcher.fetch(stream(), tmp_path / "a.part", lambda done, total: None)
    )
    await started.wait()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert not (tmp_path / "a.part").exists()


async def test_fetch_ignores_content_length_of_encoded_bodies(
    tmp_path: Path, make_fetcher: MakeFetcher
) -> None:
    body = gzip.compress(b"audio" * 100)
    fetcher = make_fetcher(
        httpx.MockTransport(
            lambda request: httpx.Response(200, content=body, headers={"Content-Encoding": "gzip"})
        )
    )

    await fetcher.fetch(stream(), tmp_path / "a.part", lambda done, total: None)

    assert (tmp_path / "a.part").read_bytes() == b"audio" * 100
