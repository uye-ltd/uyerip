import asyncio
import errno
from http import HTTPStatus

import pytest

from uyerip.adapters.spotify.login import (
    ConnectionHandler,
    LoopbackListener,
    handle_callback,
)
from uyerip.services.errors import ServiceError, SpotifyAuthRequiredError

GOOD = b"GET /callback?code=the-code&state=right HTTP/1.1"


@pytest.mark.parametrize(
    ("line", "status"),
    [
        (b"", HTTPStatus.BAD_REQUEST),
        (b"\xff\xfe a b", HTTPStatus.BAD_REQUEST),
        (b"GET //[broken HTTP/1.1", HTTPStatus.BAD_REQUEST),
        (b"GET /callback?code=c&state=right SPDY/3", HTTPStatus.BAD_REQUEST),
        (b"GET /favicon.ico HTTP/1.1", HTTPStatus.NOT_FOUND),
        (b"POST /callback?code=c&state=right HTTP/1.1", HTTPStatus.METHOD_NOT_ALLOWED),
        (b"GET /callback?code=c HTTP/1.1", HTTPStatus.BAD_REQUEST),
        (b"GET /callback?code=c&state=wrong HTTP/1.1", HTTPStatus.BAD_REQUEST),
        (b"GET /callback?code=c&state=%C3%A9 HTTP/1.1", HTTPStatus.BAD_REQUEST),
        (b"GET /callback?code=c&state=right&state=x HTTP/1.1", HTTPStatus.BAD_REQUEST),
        (b"GET /callback?error=access_denied&state=wrong HTTP/1.1", HTTPStatus.BAD_REQUEST),
        (b"GET /callback?state=right HTTP/1.1", HTTPStatus.BAD_REQUEST),
        (b"GET /callback?code=a&code=b&state=right HTTP/1.1", HTTPStatus.BAD_REQUEST),
    ],
)
def test_invalid_requests_do_not_end_the_login(line: bytes, status: HTTPStatus) -> None:
    reply = handle_callback(line, "right")

    assert (reply.status, reply.code, reply.error) == (status, None, None)


@pytest.mark.parametrize(
    ("query", "message"),
    [
        (b"error=access_denied", "The Spotify login was declined"),
        (b"error=server_error", "Spotify refused the login (server_error)"),
        (b"error=%3Cscript%3E", "Spotify refused the login (unknown error)"),
    ],
)
def test_error_redirect(query: bytes, message: str) -> None:
    reply = handle_callback(b"GET /callback?state=right&" + query + b" HTTP/1.1", "right")

    assert reply.error == message
    assert b"script" not in reply.to_bytes()


def test_successful_redirect() -> None:
    reply = handle_callback(GOOD, "right")

    page = reply.to_bytes()
    assert reply.code == "the-code"
    assert page.startswith(b"HTTP/1.1 200 OK\r\n")
    assert b"Referrer-Policy: no-referrer" in page
    assert b"the-code" not in page
    assert b"right" not in page
    assert "the-code" not in repr(reply)


class Transport(asyncio.Transport):
    """Transport that keeps the written bytes."""

    def __init__(self, protocol: asyncio.StreamReaderProtocol) -> None:
        super().__init__()
        self.protocol = protocol
        self.sent = b""
        self.closed = False

    def write(self, data: bytes | bytearray | memoryview) -> None:
        self.sent += bytes(data)

    def is_closing(self) -> bool:
        return self.closed

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            asyncio.get_running_loop().call_soon(self.protocol.connection_lost, None)


class FakeServer:
    """In-memory server that connects clients to the handler."""

    def __init__(self, error: OSError | None = None) -> None:
        self.error = error
        self.address: tuple[str, int] | None = None
        self.handler: ConnectionHandler | None = None
        self.transports: list[Transport] = []
        self.events: list[str] = []

    async def start(
        self, client_connected_cb: ConnectionHandler, /, host: str, port: int
    ) -> FakeServer:
        if self.error:
            raise self.error
        self.address = (host, port)
        self.handler = client_connected_cb
        return self

    def connect(self, request: bytes) -> Transport:
        assert self.handler is not None
        reader = asyncio.StreamReader()
        protocol = asyncio.StreamReaderProtocol(reader, self.handler)
        transport = Transport(protocol)
        self.transports.append(transport)
        protocol.connection_made(transport)
        if request:
            protocol.data_received(request)
        return transport

    def close(self) -> None:
        self.events.append("close")

    def close_clients(self) -> None:
        self.events.append("close_clients")

    async def wait_closed(self) -> None:
        self.events.append("wait_closed")

    @property
    def stopped(self) -> bool:
        return self.events == ["close", "close_clients", "wait_closed"] and all(
            transport.closed for transport in self.transports
        )


def request(line: bytes) -> bytes:
    return line + b"\r\nHost: 127.0.0.1:8888\r\n\r\n"


async def test_listener_returns_the_code_and_closes() -> None:
    server = FakeServer()
    listener = LoopbackListener(start_server=server.start)

    async with listener.listen("right") as wait_for_code:
        spare = server.connect(b"")
        wrong = server.connect(request(b"GET /callback?code=evil&state=wrong HTTP/1.1"))
        await asyncio.sleep(0.01)
        good = server.connect(request(GOOD))
        again = server.connect(request(GOOD))
        code = await wait_for_code()

    assert code == "the-code"
    assert listener.redirect_uri == "http://127.0.0.1:8888/callback"
    assert server.address == ("127.0.0.1", 8888)
    assert wrong.sent.startswith(b"HTTP/1.1 400 ")
    assert good.sent.startswith(b"HTTP/1.1 200 ")
    assert again.closed
    assert spare.sent == b""
    assert server.stopped


async def test_listener_reports_a_declined_login() -> None:
    server = FakeServer()

    async with LoopbackListener(9000, start_server=server.start).listen("right") as wait_for_code:
        server.connect(request(b"GET /callback?error=access_denied&state=right HTTP/1.1"))
        with pytest.raises(SpotifyAuthRequiredError, match="declined; run 'uyerip spotify login'"):
            await wait_for_code()

    assert server.stopped


async def test_listener_times_out() -> None:
    server = FakeServer()
    listener = LoopbackListener(timeout=0.01, start_server=server.start)

    with pytest.raises(SpotifyAuthRequiredError, match="not approved in time"):
        async with listener.listen("right") as wait_for_code:
            await wait_for_code()
    assert server.stopped


async def test_listener_closes_when_cancelled() -> None:
    server = FakeServer()
    listening = asyncio.Event()

    async def login() -> None:
        async with LoopbackListener(start_server=server.start).listen("right") as wait_for_code:
            server.connect(b"GET /unfinished")
            listening.set()
            await wait_for_code()

    task = asyncio.create_task(login())
    await listening.wait()
    await asyncio.sleep(0)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert server.stopped


async def test_slow_connection_is_dropped() -> None:
    server = FakeServer()
    listener = LoopbackListener(start_server=server.start, connection_timeout=0.01)

    async with listener.listen("right"):
        slow = server.connect(b"GET /callback")
        await asyncio.sleep(0.05)
        assert slow.closed
        assert slow.sent == b""


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (OSError(errno.EADDRINUSE, "Address already in use"), "8888 .*the port is in use"),
        (PermissionError(errno.EACCES, "Permission denied"), "Permission denied"),
        (OSError(), "unknown error"),
    ],
)
async def test_listener_cannot_start(error: OSError, message: str) -> None:
    listener = LoopbackListener(start_server=FakeServer(error).start)

    with pytest.raises(ServiceError, match=message):
        async with listener.listen("right"):
            pytest.fail("the listener started")
