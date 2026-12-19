import asyncio
import os
import socket
from collections.abc import Iterator
from threading import local
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy.engine import make_url

from vibecoding.config import Settings


class OfflineNetworkError(AssertionError):
    pass


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--run-live", action="store_true", help="Opt in to tests marked live.")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if not config.getoption("--run-live"):
        for item in items:
            if item.get_closest_marker("live"):
                item.add_marker(pytest.mark.skip(reason="live tests require --run-live"))


@pytest.fixture
def test_database_dsn() -> str:
    try:
        configured = Settings().test_database_url
    except ValidationError:
        pytest.fail("Invalid settings for the isolated PostgreSQL tests.")
    if configured is None:
        message = "Set TEST_DATABASE_URL for the dedicated PostgreSQL database."
        if os.environ.get("VC_REQUIRE_TEST_DB") == "1":
            pytest.fail(message)
        pytest.skip(message)
    return configured.get_secret_value()


@pytest.fixture(autouse=True)
def offline_network(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    if request.node.get_closest_marker("live") and request.config.getoption("--run-live"):
        yield
        return

    permitted = None
    if request.node.get_closest_marker("integration"):
        url = make_url(request.getfixturevalue("test_database_dsn"))
        permitted = (url.host, url.port)

    connect = socket.socket.connect
    connect_ex = socket.socket.connect_ex
    getaddrinfo = socket.getaddrinfo
    socketpair = socket.socketpair
    ipc = local()

    def check(address: Any) -> None:
        if getattr(ipc, "socketpair", False) and isinstance(address, tuple):
            if address[0] in {"127.0.0.1", "::1"}:
                return
        if permitted is None or not isinstance(address, tuple) or tuple(address[:2]) != permitted:
            raise OfflineNetworkError("Network access blocked by the offline test profile.")

    def guarded_connect(sock: socket.socket, address: Any) -> None:
        check(address)
        connect(sock, address)

    def guarded_connect_ex(sock: socket.socket, address: Any) -> int:
        check(address)
        return connect_ex(sock, address)

    def guarded_lookup(host: str | None, port: str | int | None, *args: Any, **kwargs: Any) -> Any:
        check((host, port))
        return getaddrinfo(host, port, *args, **kwargs)

    def blocked(*args: Any, **kwargs: Any) -> Any:
        raise OfflineNetworkError("Network access blocked by the offline test profile.")

    def guarded_socketpair(*args: Any, **kwargs: Any) -> tuple[socket.socket, socket.socket]:
        # Windows implements socketpair using a private loopback listener for asyncio wakeups.
        ipc.socketpair = True
        try:
            return socketpair(*args, **kwargs)
        finally:
            ipc.socketpair = False

    def guard_event_loop(loop_type: type[asyncio.AbstractEventLoop]) -> None:
        original = loop_type.sock_connect

        async def guarded(
            loop: asyncio.AbstractEventLoop, sock: socket.socket, address: Any
        ) -> None:
            check(address)
            await original(loop, sock, address)

        monkeypatch.setattr(loop_type, "sock_connect", guarded)

    guard_event_loop(asyncio.SelectorEventLoop)
    if proactor := getattr(asyncio, "ProactorEventLoop", None):
        guard_event_loop(proactor)
    monkeypatch.setattr(socket, "socketpair", guarded_socketpair)
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_lookup)
    for lookup in ("gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
        monkeypatch.setattr(socket, lookup, blocked)
    monkeypatch.setattr(socket.socket, "sendto", blocked)
    yield
