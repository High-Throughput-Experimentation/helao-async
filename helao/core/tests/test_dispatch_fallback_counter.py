"""The dispatcher counts every call the ZMQ fast path failed to carry.

The TLS latency gate (spec 2026-12-11, section 6) must know that ZMQ carried
every dispatch. Before this counter, a fallback left only a DEBUG log line.
"""

import asyncio
import contextlib
import inspect
import re
import socket
from unittest.mock import patch

import pytest

from helao.core.error import ErrorCodes
from helao.helpers import dispatcher, tls

TLS_ENV = ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY")


@pytest.fixture(autouse=True)
def tls_off(monkeypatch):
    """These tests are about the counter, not TLS: run with TLS off."""
    for var in TLS_ENV:
        monkeypatch.delenv(var, raising=False)
    tls.reset_tls_cache()
    yield
    tls.reset_tls_cache()


def _free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _closed_port() -> int:
    """A port with nothing on it and nothing on its RPC port (+10000) either."""
    for port in range(23000, 23200):
        if _free(port) and _free(port + 10000):
            return port
    pytest.skip("no closed port pair in 23000-23200")


def test_async_private_fallback_is_counted():
    port = _closed_port()
    before = dispatcher.HTTP_FALLBACKS["async_private"]

    async def call():
        try:
            return await dispatcher.async_private_dispatcher(
                "NOBODY", "127.0.0.1", port, "get_status", timeout=1, retries=1
            )
        finally:
            await dispatcher.aclose_all_rpc_clients()

    with contextlib.suppress(Exception):  # the HTTP leg fails too; not under test
        asyncio.run(call())
    assert dispatcher.HTTP_FALLBACKS["async_private"] == before + 1


def test_sync_private_fallback_is_counted():
    port = _closed_port()
    before = dispatcher.HTTP_FALLBACKS["private"]
    try:
        with contextlib.suppress(Exception):  # the sync HTTP leg raises on refusal
            dispatcher.private_dispatcher(
                "NOBODY", "127.0.0.1", port, "get_status", timeout=1
            )
    finally:
        dispatcher.close_all_sync_rpc_clients()
    assert dispatcher.HTTP_FALLBACKS["private"] == before + 1


def test_sync_private_handler_error_is_not_resent_over_http():
    """A handler that raised ran once; an HTTP re-send would run it twice."""
    calls = {"rpc": 0, "http": 0}

    class _RaisingClient:
        def call(self, *args, **kwargs):
            calls["rpc"] += 1
            raise dispatcher.RPCHandlerError("TypeError: boom")

    class _Session:
        def post(self, *args, **kwargs):
            calls["http"] += 1
            raise AssertionError("HTTP fallback after a handler error")

    before = dispatcher.HTTP_FALLBACKS["private"]
    with (
        patch.object(
            dispatcher, "_get_sync_rpc_client", lambda *a, **k: _RaisingClient()
        ),
        patch.object(dispatcher, "get_sync_http_client", lambda *a, **k: _Session()),
    ):
        result = dispatcher.private_dispatcher("X", "127.0.0.1", 9, "act")
    assert result == (None, ErrorCodes.http)
    assert calls == {"rpc": 1, "http": 0}
    assert dispatcher.HTTP_FALLBACKS["private"] == before


def test_every_fallback_site_counts():
    """A fallback path added later (e.g. failed CURVE enrollment) must count too."""
    source = inspect.getsource(dispatcher)
    sites = len(re.findall(r"falling back to HTTP", source))
    counted = len(re.findall(r"HTTP_FALLBACKS\[\"[a-z_]+\"\] \+= 1", source))
    assert sites >= 3
    assert counted == sites, f"{sites} fallback log sites, {counted} counted"
