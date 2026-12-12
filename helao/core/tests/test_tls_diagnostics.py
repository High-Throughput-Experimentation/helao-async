"""TLS diagnostics (spec sections 1 and 5): the startup banner, and the hint a
client error carries after a real handshake failure.

The failing peers are plain asyncio TLS servers capped at TLS 1.2, so a
refused client certificate fails inside the handshake (under TLS 1.3 the
server's alert would only arrive on the first read).
"""

import asyncio
import datetime
import re
import socket
import ssl

import httpx
import pytest
import websockets

from helao.core.rpc import RPCError
from helao.core.tests.tls_fixtures import free_port, make_pki, tls_env
from helao.helpers import dispatcher, ws_utils
from helao.helpers.tls import (
    client_context,
    explain_tls_error,
    reset_tls_cache,
    startup_banner,
    tls_hint,
    ws_url,
)
from helao.helpers.tls import _url, http_url

_TLS_VARS = ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY")
# server_from_foreign_ca: the peer's certificate chains to a CA we do not trust.
# client_cert_refused: we trust the peer, but it trusts only another CA, so it
# refuses our client certificate.
CASES = ("server_from_foreign_ca", "client_cert_refused")


@pytest.fixture(autouse=True)
def _fresh():
    reset_tls_cache()
    yield
    dispatcher.close_all_sync_rpc_clients()
    reset_tls_cache()


def _off(monkeypatch) -> None:
    for var in _TLS_VARS:
        monkeypatch.delenv(var, raising=False)
    reset_tls_cache()


@pytest.fixture
def two_pkis(tmp_path, monkeypatch):
    (tmp_path / "ours").mkdir()
    (tmp_path / "theirs").mkdir()
    ours = make_pki(tmp_path / "ours")
    theirs = make_pki(tmp_path / "theirs")
    tls_env(monkeypatch, ours)
    return ours, theirs


def _peer_files(ours, theirs, case):
    if case == "server_from_foreign_ca":
        return theirs["server_cert"], theirs["server_key"], theirs["ca"]
    return ours["server_cert"], ours["server_key"], theirs["ca"]


async def _tls_peer(cert, key, trust_ca, port):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(str(cert), str(key))
    ctx.load_verify_locations(cafile=str(trust_ca))
    ctx.verify_mode = ssl.CERT_REQUIRED

    async def handle(reader, writer):
        writer.close()

    return await asyncio.start_server(handle, "127.0.0.1", port, ssl=ctx)


async def _close(server) -> None:
    server.close()
    await asyncio.wait_for(server.wait_closed(), 5)


def _assert_hint(exc: BaseException, ca, port: int, loaded: bool) -> None:
    msg = str(exc)
    assert f"127.0.0.1:{port}" in msg, msg
    assert str(ca) in msg, msg
    assert ("Client certificate: loaded" in msg) is loaded, msg
    assert exc.__cause__ is not None and type(exc) is type(exc.__cause__)


def test_banner_is_none_with_tls_off(monkeypatch):
    _off(monkeypatch)
    assert startup_banner() is None


def test_banner_names_the_ca_and_the_expiry(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    banner = startup_banner()
    m = re.fullmatch(
        r"TLS: mTLS required \(CA (?P<ca>.+), cert expires (?P<d>\d{4}-\d{2}-\d{2})\)",
        banner or "",
    )
    assert m, banner
    assert "CN=" in m["ca"]
    days = (datetime.date.fromisoformat(m["d"]) - datetime.date.today()).days
    assert 0 < days <= 3660


def test_explain_says_when_no_client_cert_is_loaded(monkeypatch):
    _off(monkeypatch)
    text = explain_tls_error(ssl.SSLError("boom"), "h", 1)
    assert "h:1" in text and "Client certificate: not loaded" in text


def test_tls_hint_passes_other_errors_through_untouched():
    original = ConnectionRefusedError("nope")
    with pytest.raises(ConnectionRefusedError) as ei:
        with tls_hint("127.0.0.1", 1):
            raise original
    assert ei.value is original


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES)
async def test_sync_private_dispatcher_raises_with_the_hint(
    two_pkis, case, monkeypatch
):
    ours, theirs = two_pkis

    class _NoRpc:
        @staticmethod
        def call(*a, **kw):
            raise RPCError("unregistered")

    monkeypatch.setattr(dispatcher, "_get_sync_rpc_client", lambda *a, **kw: _NoRpc())
    port = free_port()
    peer = await _tls_peer(*_peer_files(ours, theirs, case), port)
    try:
        with pytest.raises(httpx.TransportError) as ei:
            await asyncio.to_thread(
                dispatcher.private_dispatcher,
                "SIM",
                "127.0.0.1",
                port,
                "get_status",
                timeout=5,
            )
    finally:
        await _close(peer)
    _assert_hint(ei.value, ours["ca"], port, loaded=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES)
async def test_pooled_async_client_raises_with_the_hint(two_pkis, case):
    ours, theirs = two_pkis
    port = free_port()
    peer = await _tls_peer(*_peer_files(ours, theirs, case), port)
    try:
        with pytest.raises(httpx.TransportError) as ei:
            await dispatcher.check_endpoint(f"https://127.0.0.1:{port}/")
    finally:
        await _close(peer)
        await dispatcher.aclose_all_rpc_clients()
    _assert_hint(ei.value, ours["ca"], port, loaded=True)


@pytest.mark.asyncio
async def test_a_tls_off_client_on_an_https_url_says_no_client_cert(
    tmp_path, monkeypatch
):
    ours = make_pki(tmp_path)
    _off(monkeypatch)
    port = free_port()
    peer = await _tls_peer(ours["server_cert"], ours["server_key"], ours["ca"], port)
    try:
        with pytest.raises(httpx.ConnectError) as ei:
            await dispatcher.check_endpoint(f"https://127.0.0.1:{port}/")
    finally:
        await _close(peer)
        await dispatcher.aclose_all_rpc_clients()
    msg = str(ei.value)
    assert f"127.0.0.1:{port}" in msg and "Client certificate: not loaded" in msg
    assert isinstance(ei.value.__cause__, httpx.ConnectError)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES)
async def test_tls_hint_around_a_websocket_connect(two_pkis, case):
    ours, theirs = two_pkis
    port = free_port()
    peer = await _tls_peer(*_peer_files(ours, theirs, case), port)
    try:
        with pytest.raises(OSError) as ei:
            with tls_hint("127.0.0.1", port):
                async with websockets.connect(
                    ws_url("127.0.0.1", port, "/ws_data"),
                    ssl=client_context(),
                    proxy=None,
                    open_timeout=5,
                ):
                    pass
    finally:
        await _close(peer)
    if case == "client_cert_refused" and (
        not isinstance(ei.value, ssl.SSLError) or isinstance(ei.value, ssl.SSLEOFError)
    ):
        # The peer closes right after its alert, so the client can see a bare
        # ConnectionResetError or a mid-stream SSLEOFError: nothing to hint.
        assert isinstance(ei.value, (ConnectionResetError, ssl.SSLEOFError))
        return
    assert isinstance(ei.value, ssl.SSLError)
    _assert_hint(ei.value, ours["ca"], port, loaded=True)


@pytest.mark.asyncio
async def test_ws_subscriber_logs_the_hint(two_pkis, monkeypatch):
    ours, theirs = two_pkis
    warnings: list[str] = []
    monkeypatch.setattr(
        ws_utils.LOGGER, "warning", lambda msg, *a, **kw: warnings.append(msg)
    )
    port = free_port()
    peer = await _tls_peer(
        theirs["server_cert"], theirs["server_key"], theirs["ca"], port
    )
    sub = ws_utils.WsSubscriber("127.0.0.1", port, "ws_data")
    try:
        for _ in range(100):
            if warnings:
                break
            await asyncio.sleep(0.05)
    finally:
        sub.subscriber_task.cancel()
        await asyncio.gather(sub.subscriber_task, return_exceptions=True)
        await _close(peer)
    assert warnings, "WsSubscriber logged nothing"
    assert f"127.0.0.1:{port}" in warnings[0] and str(ours["ca"]) in warnings[0]


def test_tls_off_hint_keeps_the_type_and_the_original_message(monkeypatch):
    """TLS off: a non-SSL failure is the very same object (retry logic keys on type)."""
    _off(monkeypatch)
    original = httpx.ConnectError("refused")
    with pytest.raises(httpx.ConnectError) as ei:
        with tls_hint("h", 1):
            raise original
    assert ei.value is original and str(ei.value) == "refused"


def test_url_with_a_none_host_renders_like_the_old_fstring(monkeypatch):
    _off(monkeypatch)
    assert http_url(None, None, "/x") == "http://None:None/x"
    assert _url("http", "::1", 5, "") == "http://[::1]:5"


def test_ws_ssl_argument_follows_the_url_scheme(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    assert ws_utils._tls_ctx("ws://h:1/p") is None
    assert ws_utils._tls_ctx("wss://h:1/p") is client_context()
    _off(monkeypatch)
    assert ws_utils._tls_ctx("ws://h:1/p") is None


def test_ws_sync_client_with_a_ws_url_connects_without_a_context(tmp_path, monkeypatch):
    """TLS on, URL fixed as ws:// (built before config load): no ssl is passed."""
    _off(monkeypatch)
    client = ws_utils.WsSyncClient("127.0.0.1", 1, "p")  # ws:// URL
    tls_env(monkeypatch, make_pki(tmp_path))
    seen = {}

    def fake_connect(url, ssl=None):
        seen["ssl"] = ssl
        raise TimeoutError

    monkeypatch.setattr(ws_utils, "connect", fake_connect)
    assert client.read_messages() == {}
    assert seen["ssl"] is None


def test_importing_tls_has_no_logging_side_effects():
    import subprocess
    import sys

    out = subprocess.run(
        [sys.executable, "-c", "import helao.helpers.tls"],
        capture_output=True,
        text=True,
    )
    assert "make_logger" not in out.stdout + out.stderr, out.stderr


def test_tls_hint_ignores_a_peer_dropping_mid_stream(monkeypatch):
    """SSLEOFError behind a ReadError is not a cert/handshake failure: no hint."""
    _off(monkeypatch)
    original = httpx.ReadError("eof")
    original.__cause__ = ssl.SSLEOFError(8, "EOF occurred in violation of protocol")
    with pytest.raises(httpx.ReadError) as ei:
        with tls_hint("h", 1):
            raise original
    assert ei.value is original and str(ei.value) == "eof"
