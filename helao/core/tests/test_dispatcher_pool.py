"""Pooled httpx clients in the dispatcher (TLS spec section 3, "Pooled httpx clients").

One AsyncClient per (running loop, timeout profile) and one sync Client per
(thread, timeout profile), in both TLS modes, so a TLS handshake is paid once
per peer and not once per call.
"""

import asyncio
import threading

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from helao.core.error import ErrorCodes
from helao.core.models.machine import MachineModel
from helao.core.rpc import RPCError
from helao.core.tests.tls_fixtures import (
    free_port,
    make_pki,
    serve_uvicorn,
    stop_uvicorn,
    tls_env,
)
from helao.helpers import dispatcher
from helao.helpers.dispatcher import (
    aclose_all_rpc_clients,
    async_action_dispatcher,
    close_all_sync_rpc_clients,
    get_http_client,
    get_sync_http_client,
)
from helao.helpers.premodels import Action
from helao.helpers.tls import (
    TlsConfigError,
    client_context,
    reset_tls_cache,
    uvicorn_kwargs,
)
from helao.helpers.yml_tools import yml_finisher

SERVER = "SIM"
ACTION = "noop"
_TLS_VARS = ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY")


@pytest.fixture(autouse=True)
def _fresh_tls_and_pools():
    reset_tls_cache()
    yield
    close_all_sync_rpc_clients()
    reset_tls_cache()


@pytest.fixture
def no_rpc(monkeypatch):
    """Skip the ZMQ fast path so every dispatch takes the pooled HTTP path."""

    class _Client:
        @staticmethod
        async def call(*a, **kw):
            raise RPCError("unregistered")

    async def _get(*a, **kw):
        return _Client()

    monkeypatch.setattr(dispatcher, "_get_rpc_client", _get)


def _tls(on: bool, tmp_path, monkeypatch) -> None:
    if on:
        tls_env(monkeypatch, make_pki(tmp_path))
    else:
        for var in _TLS_VARS:
            monkeypatch.delenv(var, raising=False)
        reset_tls_cache()


def _action() -> Action:
    return Action(
        action_name=ACTION,
        action_server=MachineModel(server_name=SERVER, machine_name="testhost"),
        action_params={},
    )


def _app() -> Starlette:
    async def noop(request):
        return JSONResponse({"ok": True})

    return Starlette(routes=[Route(f"/{SERVER}/{ACTION}", noop, methods=["POST"])])


@pytest.mark.asyncio
async def test_same_loop_and_timeout_share_one_client():
    try:
        a = await get_http_client(httpx.Timeout(None, connect=3))
        b = await get_http_client(httpx.Timeout(None, connect=3))
        c = await get_http_client(httpx.Timeout(None, connect=4))
        assert a is b
        assert c is not a
    finally:
        await aclose_all_rpc_clients()
    assert a.is_closed and c.is_closed
    fresh = await get_http_client(httpx.Timeout(None, connect=3))
    assert fresh is not a
    await aclose_all_rpc_clients()


def test_a_new_event_loop_gets_its_own_client():
    timeout = httpx.Timeout(None, connect=3)

    async def grab():
        return await get_http_client(timeout)

    first = asyncio.run(grab())
    second = asyncio.run(grab())
    assert first is not second
    # The second miss pruned every closed loop's entry; only the last loop's
    # (closed when asyncio.run returned, pruned on the next miss) remains.
    assert len(dispatcher._HTTP_CLIENTS) == 1


def test_sync_clients_are_per_thread_and_closed_by_close_all():
    timeout = httpx.Timeout(5)
    main_a = get_sync_http_client(timeout)
    main_b = get_sync_http_client(httpx.Timeout(5))
    other = []
    worker = threading.Thread(
        target=lambda: other.append(get_sync_http_client(timeout))
    )
    worker.start()
    worker.join()
    assert main_a is main_b
    assert other[0] is not main_a
    close_all_sync_rpc_clients()
    assert main_a.is_closed and other[0].is_closed
    assert get_sync_http_client(timeout) is not main_a


def test_pooled_keepalive_expires_before_uvicorns():
    limits = dispatcher._client_kwargs(httpx.Timeout(5))["limits"]
    assert limits.keepalive_expiry < uvicorn.Config(app=None).timeout_keep_alive


def test_ssl_context_is_the_tls_client_context_when_on(tmp_path, monkeypatch):
    _tls(True, tmp_path, monkeypatch)
    assert dispatcher._ssl_context() is client_context()


@pytest.mark.asyncio
async def test_action_dispatch_reuses_the_pooled_client(monkeypatch, no_rpc):
    built = []
    real = httpx.AsyncClient

    class Counting(real):
        def __init__(self, *a, **kw):
            built.append(1)
            super().__init__(*a, **kw)

    monkeypatch.setattr(dispatcher.httpx, "AsyncClient", Counting)
    port = free_port()
    world = {"servers": {SERVER: {"host": "127.0.0.1", "port": port}}}
    server, task = await serve_uvicorn(_app(), port, **uvicorn_kwargs())
    try:
        first = await async_action_dispatcher(world, _action(), timeout=1, retries=3)
        second = await async_action_dispatcher(world, _action(), timeout=1, retries=3)
    finally:
        await stop_uvicorn(server, task)
        await aclose_all_rpc_clients()
    assert first == ({"ok": True}, ErrorCodes.none)
    assert second == ({"ok": True}, ErrorCodes.none)
    assert len(built) == 1, f"{len(built)} clients built for two dispatches"


@pytest.mark.asyncio
async def test_tls_config_error_propagates_before_any_send(monkeypatch, no_rpc):
    async def _boom(timeout):
        raise TlsConfigError("bad cert")

    monkeypatch.setattr(dispatcher, "get_http_client", _boom)
    world = {"servers": {SERVER: {"host": "127.0.0.1", "port": 1}}}
    with pytest.raises(TlsConfigError):
        await async_action_dispatcher(world, _action(), timeout=1, retries=3)
    with pytest.raises(TlsConfigError):
        await dispatcher.async_private_dispatcher(
            SERVER, "127.0.0.1", 1, "x", timeout=1, retries=3
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("tls_on", [False, True])
async def test_pooled_client_survives_a_peer_restart(
    tls_on, tmp_path, monkeypatch, no_rpc
):
    _tls(tls_on, tmp_path, monkeypatch)
    port = free_port()
    world = {"servers": {SERVER: {"host": "127.0.0.1", "port": port}}}
    try:
        server, task = await serve_uvicorn(_app(), port, **uvicorn_kwargs())
        first = await async_action_dispatcher(world, _action(), timeout=1, retries=3)
        pooled = await get_http_client(dispatcher._connect_budget(1))
        await stop_uvicorn(server, task)
        server, task = await serve_uvicorn(_app(), port, **uvicorn_kwargs())
        second = await async_action_dispatcher(world, _action(), timeout=1, retries=3)
        await stop_uvicorn(server, task)
        assert await get_http_client(dispatcher._connect_budget(1)) is pooled
    finally:
        await aclose_all_rpc_clients()
    assert first == ({"ok": True}, ErrorCodes.none)
    assert second == ({"ok": True}, ErrorCodes.none)


@pytest.mark.asyncio
async def test_yml_finisher_reaches_an_mtls_syncer(tmp_path, monkeypatch):
    _tls(True, tmp_path, monkeypatch)
    seen = []

    async def finish(request):
        seen.append(request.query_params["yml_path"])
        return JSONResponse({})

    app = Starlette(routes=[Route("/finish_yml", finish, methods=["POST"])])
    yml = tmp_path / "x-act.yml"
    yml.write_text("a: 1\n", encoding="utf-8")
    port = free_port()
    server, task = await serve_uvicorn(app, port, **uvicorn_kwargs())
    try:
        ok = await yml_finisher(str(yml), {"host": "127.0.0.1", "port": port}, retry=1)
    finally:
        await stop_uvicorn(server, task)
        await aclose_all_rpc_clients()
    assert ok is True
    assert seen == [str(yml)]
