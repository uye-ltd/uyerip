import asyncio
import errno
import re
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Final, Protocol
from urllib.parse import parse_qs, urlsplit

from uyerip.services.errors import SPOTIFY_LOGIN_HINT, ServiceError, SpotifyAuthRequiredError
from uyerip.utils.log import get_logger

HOST: Final = "127.0.0.1"
DEFAULT_PORT: Final = 8888
CALLBACK_PATH: Final = "/callback"

# Seconds the user has to approve the login.
LOGIN_TIMEOUT: Final = 300.0

# Seconds a connection has to send its request and take the response.
CONNECTION_TIMEOUT: Final = 10.0

_ERROR_CODE: Final = re.compile(r"[a-z_]{1,40}")

type ConnectionHandler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], None]

log = get_logger()


class CallbackServer(Protocol):
    """Part of `asyncio.Server` used by the listener."""

    def close(self) -> None:
        """Stop accepting connections."""
        ...

    def close_clients(self) -> None:
        """Close the open connections."""
        ...

    async def wait_closed(self) -> None:
        """Wait until the server and its connections are closed."""
        ...


class StartServer(Protocol):
    """Start listening, such as `asyncio.start_server`."""

    async def __call__(
        self, client_connected_cb: ConnectionHandler, /, host: str, port: int
    ) -> CallbackServer:
        """Listen on `host` and `port`."""
        ...


@dataclass(frozen=True, slots=True)
class CallbackReply:
    """Response to one request; `code` or `error` is set when the request ends the login."""

    status: HTTPStatus
    message: str
    code: str | None = field(default=None, repr=False)
    error: str | None = None

    def to_bytes(self) -> bytes:
        """Encode the HTTP response with a page that never contains request data."""
        page = (
            '<!doctype html><html lang="en"><meta charset="utf-8"><title>uyerip</title>'
            f"<p>{self.message}</p></html>"
        ).encode()
        head = (
            f"HTTP/1.1 {self.status.value} {self.status.phrase}\r\n"
            "Content-Type: text/html; charset=utf-8\r\n"
            f"Content-Length: {len(page)}\r\n"
            "Cache-Control: no-store\r\n"
            "Content-Security-Policy: default-src 'none'\r\n"
            "Referrer-Policy: no-referrer\r\n"
            "X-Content-Type-Options: nosniff\r\n"
            "Connection: close\r\n\r\n"
        )
        return head.encode("ascii") + page


def handle_callback(request_line: bytes, state: str) -> CallbackReply:
    """Answer the first line of an HTTP request to the callback address.

    Only a request with the expected `state` can end the login, so other local pages can neither
    complete nor abort it.
    """
    invalid = CallbackReply(HTTPStatus.BAD_REQUEST, "This request is not valid.")
    try:
        method, target, version = request_line.decode("ascii").split()
        url = urlsplit(target)
        query = parse_qs(url.query)
    except ValueError:
        return invalid
    if not version.startswith("HTTP/1."):
        return invalid
    if url.path != CALLBACK_PATH:
        return CallbackReply(HTTPStatus.NOT_FOUND, "This page does not exist.")
    if method != "GET":
        return CallbackReply(HTTPStatus.METHOD_NOT_ALLOWED, "This method is not supported.")

    received = query.get("state", [])
    if len(received) != 1 or not secrets.compare_digest(received[0].encode(), state.encode()):
        log.warning("spotify login callback with a wrong state ignored")
        return CallbackReply(
            HTTPStatus.BAD_REQUEST, "This login does not belong to the current request."
        )
    return _login_result(query) or invalid


def _login_result(query: dict[str, list[str]]) -> CallbackReply | None:
    match query:
        case {"error": ["access_denied"]}:
            return CallbackReply(
                HTTPStatus.OK,
                "The login was declined. You can close this window.",
                error="The Spotify login was declined",
            )
        case {"error": [str() as error, *_]}:
            name = error if _ERROR_CODE.fullmatch(error) else "unknown error"
            return CallbackReply(
                HTTPStatus.OK,
                "Spotify refused the login. You can close this window.",
                error=f"Spotify refused the login ({name})",
            )
        case {"code": [str() as code]}:
            return CallbackReply(
                HTTPStatus.OK, "The login is complete. You can close this window.", code=code
            )
        case _:
            return None


class LoopbackListener:
    """`LoginListener` on 127.0.0.1; it runs only while a login waits for its redirect."""

    def __init__(
        self,
        port: int = DEFAULT_PORT,
        *,
        timeout: float = LOGIN_TIMEOUT,
        start_server: StartServer = asyncio.start_server,
        connection_timeout: float = CONNECTION_TIMEOUT,
    ) -> None:
        self._port = port
        self._timeout = timeout
        self._start_server = start_server
        self._connection_timeout = connection_timeout

    @property
    def redirect_uri(self) -> str:
        """Redirect URI, which must be registered in the Spotify app exactly like this."""
        return f"http://{HOST}:{self._port}{CALLBACK_PATH}"

    @asynccontextmanager
    async def listen(self, state: str) -> AsyncIterator[Callable[[], Awaitable[str]]]:
        """Listen until the context exits; the yielded function waits for the authorization code."""
        result: asyncio.Future[CallbackReply] = asyncio.get_running_loop().create_future()
        connections: set[asyncio.Task[None]] = set()

        def connected(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            work = asyncio.create_task(self._serve(reader, writer, state, result))
            connections.add(work)
            work.add_done_callback(connections.discard)

        async def wait() -> str:
            try:
                async with asyncio.timeout(self._timeout):
                    reply = await result
            except TimeoutError as error:
                raise SpotifyAuthRequiredError(
                    f"The Spotify login was not approved in time; {SPOTIFY_LOGIN_HINT} again"
                ) from error
            if reply.code is None:
                raise SpotifyAuthRequiredError(f"{reply.error}; {SPOTIFY_LOGIN_HINT} again")
            return reply.code

        server = await self._start(connected)
        try:
            yield wait
        finally:
            server.close()
            for connection in tuple(connections):
                connection.cancel()
            await asyncio.gather(*connections, return_exceptions=True)

            # Browsers open spare connections, which would otherwise keep the server waiting.
            server.close_clients()
            await server.wait_closed()

    async def _start(self, connected: ConnectionHandler) -> CallbackServer:
        try:
            return await self._start_server(connected, host=HOST, port=self._port)
        except OSError as error:
            if error.errno == errno.EADDRINUSE:
                reason = "the port is in use; close the other program or use another port"
            else:
                reason = error.strerror or "unknown error"
            raise ServiceError(
                f"Cannot listen on {HOST}:{self._port} for the Spotify login: {reason}"
            ) from error

    async def _serve(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        state: str,
        result: asyncio.Future[CallbackReply],
    ) -> None:
        reply: CallbackReply | None = None
        try:
            async with asyncio.timeout(self._connection_timeout):
                head = await reader.readuntil(b"\r\n\r\n")
                reply = handle_callback(head.partition(b"\r\n")[0], state)
                writer.write(reply.to_bytes())
                await writer.drain()
                writer.close()
                await writer.wait_closed()
        except OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError:
            log.debug("spotify login connection failed")
        finally:
            writer.close()

            # The login ends after the response is sent, because the listener then closes.
            if reply is not None and (reply.code or reply.error) and not result.done():
                result.set_result(reply)
