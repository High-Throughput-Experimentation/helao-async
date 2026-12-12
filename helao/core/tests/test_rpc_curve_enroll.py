"""CURVE enrollment and rpc_connect, client side (spec section 3, TLS phase 3)."""

import asyncio
import socket
import types

import pytest
import zmq
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from helao.core.rpc import curve, derive_rpc_port
from helao.core.tests.tls_fixtures import (
    free_port,
    make_pki,
    serve_uvicorn,
    stop_uvicorn,
    tls_env,
)
from helao.helpers import config_loader
from helao.helpers.dispatcher import aclose_all_rpc_clients, close_all_sync_rpc_clients
from helao.helpers.tls import reset_tls_cache, uvicorn_kwargs

HOST = "127.0.0.1"


def _free_http_port() -> int:
    """An HTTP port whose RPC port (+10000) is a valid, free port too."""
    while True:
        port = free_port()
        if derive_rpc_port(port) > 65535:
            continue
        with socket.socket() as s:
            try:
                s.bind((HOST, derive_rpc_port(port)))
            except OSError:
                continue
        return port


def _tls_off(monkeypatch) -> None:
    for var in ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(config_loader, "CONFIG", None)
    reset_tls_cache()


def _stub_app(reply: dict, seen: list) -> Starlette:
    """An enrollment endpoint that records client keys and answers ``reply``."""

    async def enroll(request):
        seen.append((await request.json())["client_pub"])
        return JSONResponse(reply)

    return Starlette(routes=[Route(curve.ENROLL_PATH, enroll, methods=["POST"])])


def _reset_curve_state() -> None:
    curve._SERVER_KEYS.clear()
    curve._ENROLL_LOGGED.clear()
    curve._ENROLL_BACKOFF.clear()
    reset_tls_cache()


class _Clock:
    """Stands in for ``curve.monotonic`` so the 60 s window can be crossed."""

    def __init__(self):
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture(autouse=True)
def _fresh_curve_state():
    yield
    _reset_curve_state()


@pytest.mark.asyncio
async def test_enroll_sends_client_key_and_caches_server_key(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    server_pub, _ = zmq.curve_keypair()
    seen: list = []
    port = _free_http_port()
    rpc_port = derive_rpc_port(port)
    server, task = await serve_uvicorn(
        _stub_app({"server_pub": server_pub.decode()}, seen), port, **uvicorn_kwargs()
    )
    try:
        assert await curve.ensure_enrolled(HOST, rpc_port) == server_pub
        assert await curve.ensure_enrolled(HOST, rpc_port) == server_pub  # cached
        assert seen == [curve.client_keypair()[0].decode()]
        curve.forget_server_key(HOST, rpc_port)
        await curve.ensure_enrolled(HOST, rpc_port)
        assert len(seen) == 2
    finally:
        await stop_uvicorn(server, task)
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_sync_enroll_uses_the_same_cache(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    server_pub, _ = zmq.curve_keypair()
    port = _free_http_port()
    rpc_port = derive_rpc_port(port)
    server, task = await serve_uvicorn(
        _stub_app({"server_pub": server_pub.decode()}, []), port, **uvicorn_kwargs()
    )
    try:
        got = await asyncio.get_running_loop().run_in_executor(
            None, curve.ensure_enrolled_sync, HOST, rpc_port
        )
        assert got == server_pub
        assert curve._SERVER_KEYS[(HOST, rpc_port)] == server_pub
    finally:
        close_all_sync_rpc_clients()
        await stop_uvicorn(server, task)
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_enroll_rejects_a_malformed_server_key(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    port = _free_http_port()
    rpc_port = derive_rpc_port(port)
    server, task = await serve_uvicorn(
        _stub_app({"server_pub": "short"}, []), port, **uvicorn_kwargs()
    )
    try:
        with pytest.raises(curve.EnrollError):
            await curve.ensure_enrolled(HOST, rpc_port)
        assert (HOST, rpc_port) not in curve._SERVER_KEYS
    finally:
        await stop_uvicorn(server, task)
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_enroll_failure_is_logged_once_per_peer(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    clock = _Clock()
    monkeypatch.setattr(curve, "monotonic", clock)
    warned: list = []
    monkeypatch.setattr(
        curve,
        "LOGGER",
        types.SimpleNamespace(warning=lambda msg, *a, **k: warned.append(msg)),
    )
    port = _free_http_port()  # nothing listening yet
    rpc_port = derive_rpc_port(port)
    try:
        for _ in range(2):
            with pytest.raises(curve.EnrollError):
                await curve.ensure_enrolled(HOST, rpc_port)
            clock.t += curve.ENROLL_RETRY_S + 1  # each attempt really POSTs
        assert len(warned) == 1

        server_pub, _ = zmq.curve_keypair()
        app = _stub_app({"server_pub": server_pub.decode()}, [])
        server, task = await serve_uvicorn(app, port, **uvicorn_kwargs())
        try:
            await curve.ensure_enrolled(HOST, rpc_port)  # success re-arms the log
        finally:
            await stop_uvicorn(server, task)
        curve.forget_server_key(HOST, rpc_port)
        with pytest.raises(curve.EnrollError):
            await curve.ensure_enrolled(HOST, rpc_port)
        assert len(warned) == 2
    finally:
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_failed_enrollment_skips_rpc_for_60_s(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    clock = _Clock()
    monkeypatch.setattr(curve, "monotonic", clock)
    posts: list = []

    async def refuse(request):
        posts.append(1)
        return JSONResponse({"detail": "no"}, status_code=500)

    port = _free_http_port()
    rpc_port = derive_rpc_port(port)
    app = Starlette(routes=[Route(curve.ENROLL_PATH, refuse, methods=["POST"])])
    server, task = await serve_uvicorn(app, port, **uvicorn_kwargs())
    try:
        assert curve.ENROLL_RETRY_S == 60.0
        for _ in range(3):
            with pytest.raises(curve.EnrollError):
                await curve.ensure_enrolled(HOST, rpc_port)
        assert posts == [1]  # one POST; the other two failed with no I/O
        with pytest.raises(curve.EnrollError):
            await asyncio.get_running_loop().run_in_executor(
                None, curve.ensure_enrolled_sync, HOST, rpc_port
            )
        assert posts == [1]  # the sync path shares the window
        clock.t += 59.0
        with pytest.raises(curve.EnrollError):
            await curve.ensure_enrolled(HOST, rpc_port)
        assert posts == [1]
        clock.t += 2.0  # 61 s after the failure
        with pytest.raises(curve.EnrollError):
            await curve.ensure_enrolled(HOST, rpc_port)
        assert posts == [1, 1]
    finally:
        close_all_sync_rpc_clients()
        await stop_uvicorn(server, task)
        await aclose_all_rpc_clients()


def test_rpc_connect_is_plain_when_tls_off(monkeypatch):
    _tls_off(monkeypatch)
    sock = zmq.Context.instance().socket(zmq.DEALER)
    try:
        curve.rpc_connect(sock, HOST, 45999)
        assert sock.getsockopt(zmq.MECHANISM) == zmq.NULL
    finally:
        sock.close(linger=0)


def test_rpc_connect_is_curve_when_tls_on(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    sock = zmq.Context.instance().socket(zmq.DEALER)
    try:
        with pytest.raises(curve.EnrollError):
            curve.rpc_connect(sock, HOST, 45999)  # not enrolled
        curve._SERVER_KEYS[(HOST, 45999)] = zmq.curve_keypair()[0]
        curve.rpc_connect(sock, HOST, 45999)
        assert sock.getsockopt(zmq.MECHANISM) == zmq.CURVE
        assert sock.getsockopt(zmq.CURVE_SERVER) == 0
    finally:
        sock.close(linger=0)


def test_rpc_connect_sets_the_enrolled_server_key_and_client_keys(
    tmp_path, monkeypatch
):
    """zmq's CURVE key options are write-only, so record what is set."""
    tls_env(monkeypatch, make_pki(tmp_path))
    server_pub = zmq.curve_keypair()[0]
    curve._SERVER_KEYS[(HOST, 45998)] = server_pub

    class Rec:
        connected = None
        curve_serverkey = curve_publickey = curve_secretkey = b""

        def connect(self, url):
            self.connected = url

    sock = Rec()
    curve.rpc_connect(sock, HOST, 45998)  # type: ignore
    public, secret = curve.client_keypair()
    assert sock.curve_serverkey == server_pub
    assert sock.curve_publickey == public
    assert sock.curve_secretkey == secret
    assert sock.connected == f"tcp://{HOST}:45998"


@pytest.mark.asyncio
async def test_successful_enrollment_clears_the_failure_window(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    clock = _Clock()
    monkeypatch.setattr(curve, "monotonic", clock)
    port = _free_http_port()  # nothing listening yet
    rpc_port = derive_rpc_port(port)
    try:
        with pytest.raises(curve.EnrollError):
            await curve.ensure_enrolled(HOST, rpc_port)
        assert (HOST, rpc_port) in curve._ENROLL_BACKOFF
        clock.t += curve.ENROLL_RETRY_S + 1
        server_pub, _ = zmq.curve_keypair()
        app = _stub_app({"server_pub": server_pub.decode()}, [])
        server, task = await serve_uvicorn(app, port, **uvicorn_kwargs())
        try:
            await curve.ensure_enrolled(HOST, rpc_port)
        finally:
            await stop_uvicorn(server, task)
        assert (HOST, rpc_port) not in curve._ENROLL_BACKOFF
    finally:
        await aclose_all_rpc_clients()
