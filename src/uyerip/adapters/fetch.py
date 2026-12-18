from pathlib import Path

import httpx

from uyerip.adapters.files import remove_file
from uyerip.adapters.tidal.crypto import StreamDecryptor, make_decryptor
from uyerip.adapters.tidal.http import RetryPolicy
from uyerip.adapters.transfer import TransientError, check_status, retry_transient
from uyerip.services.models import StreamInfo
from uyerip.services.ports import ByteProgress

CHUNK_SIZE = 1024 * 1024


class HttpAudioFetcher:
    """Download and decrypt stream bytes with the shared HTTP client."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        retry: RetryPolicy | None = None,
        chunk_size: int = CHUNK_SIZE,
    ) -> None:
        self._client = client
        self._retry = retry or RetryPolicy()
        self._chunk_size = chunk_size

    async def fetch(self, stream: StreamInfo, dest_part: Path, on_bytes: ByteProgress) -> None:
        """Write the decrypted stream to `dest_part`; a transient failure restarts the file."""
        dest_part.parent.mkdir(parents=True, exist_ok=True)
        try:
            await retry_transient(
                lambda: self._download(stream, dest_part, on_bytes),
                self._retry,
                what="Audio download",
            )
        except BaseException:
            remove_file(dest_part)
            raise

    async def _download(self, stream: StreamInfo, dest_part: Path, on_bytes: ByteProgress) -> None:
        decryptor: StreamDecryptor | None = None
        if stream.encryption_key is not None:
            decryptor = make_decryptor(stream.encryption_key)

        done = 0
        with dest_part.open("wb") as output:
            for url in stream.urls:
                async with self._client.stream("GET", url) as response:
                    check_status(response, "Audio download")
                    total = self._total(stream, response)
                    written = 0
                    on_bytes(done, total)
                    async for chunk in response.aiter_bytes(self._chunk_size):
                        output.write(decryptor.update(chunk) if decryptor else chunk)
                        written += len(chunk)
                        done += len(chunk)
                        on_bytes(done, total)
                    expected = self._content_length(response)
                    if expected is not None and written != expected:
                        raise TransientError(f"received {written} of {expected} bytes")
            if decryptor is not None:
                output.write(decryptor.finalize())

    def _total(self, stream: StreamInfo, response: httpx.Response) -> int | None:
        return self._content_length(response) if len(stream.urls) == 1 else None

    @staticmethod
    def _content_length(response: httpx.Response) -> int | None:
        # Decoded bodies differ in size from Content-Length, so only trust it for identity encoding.
        if response.headers.get("Content-Encoding", "identity") != "identity":
            return None
        value = response.headers.get("Content-Length")
        return int(value) if value is not None and value.isdigit() else None
