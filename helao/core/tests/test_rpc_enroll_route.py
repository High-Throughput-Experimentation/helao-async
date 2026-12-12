"""/_rpc_enroll and CURVE RPC end to end over mTLS (spec section 6, ZMQ)."""

import asyncio
import collections

import pytest
import zmq
from fastapi.testclient import TestClient

from helao.core.error import ErrorCodes
from helao.core.rpc import RPCClient, RPCError, curve, derive_rpc_port
from helao.core.tests.test_rpc_curve_enroll import (
    _free_http_port,
    _reset_curve_state,
    _tls_off,
)
from helao.core.tests.tls_fixtures import (
    make_pki,
    serve_uvicorn,
    stop_uvicorn,
    tls_env,
)
from helao.helpers import dispatcher
from helao.helpers.dispatcher import (
    aclose_all_rpc_clients,
    async_private_dispatcher,
    close_all_sync_rpc_clients,
    private_dispatcher,
)
from helao.helpers.server_api import HelaoFastAPI
from helao.helpers.tls import uvicorn_kwargs

HOST = "127.0.0.1"


class _Served:
    """A TLS uvicorn server; ``stop`` aborts open connections and waits."""

    def __init__(self, server, task):
        self.server, self.task = server, task

    async def stop(self):
        await stop_uvicorn(self.server, self.task)


async def _serve_tls(app, port: int, *, as_remote: bool = True) -> _Served:
    """Serve ``app`` over TLS. ``as_remote`` undoes the server's startup
    enrollment of its own process (a fresh client keypair, not yet admitted,
    and no cached server key), so this process's clients enroll over HTTPS
    the way a client in another process does."""
    served = _Served(*await serve_uvicorn(app, port, **uvicorn_kwargs()))
    if as_remote:
        curve._CLIENT_KEYS = zmq.curve_keypair()
        curve.forget_server_key(app.server_cfg["host"], derive_rpc_port(port))
    return served


@pytest.fixture(autouse=True)
def _fresh_curve_state():
    yield
    _reset_curve_state()


def _app(tmp_path, port: int):
    """A bare HelaoFastAPI with one POST route and a per-path hit counter."""
    cfg = {
        "root": str(tmp_path / "root"),
        "servers": {"SRV": {"host": HOST, "port": port, "group": "action"}},
    }
    app = HelaoFastAPI("SRV", helao_cfg=cfg)
    hits: collections.Counter = collections.Counter()

    @app.middleware("http")
    async def count(request, call_next):
        hits[request.url.path] += 1
        return await call_next(request)

    @app.post("/ping")
    async def ping(x: int = 0):
        return {"pong": x}

    return app, hits


def test_no_enroll_route_when_tls_off(tmp_path, monkeypatch):
    _tls_off(monkeypatch)
    app, _ = _app(tmp_path, _free_http_port())
    assert curve.ENROLL_PATH not in {r.path for r in app.routes}


@pytest.mark.asyncio
async def test_enrolled_client_works_and_enroll_is_not_on_rpc(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    port = _free_http_port()
    app, hits = _app(tmp_path, port)
    assert curve.ENROLL_PATH in {r.path for r in app.routes}
    served = await _serve_tls(app, port)
    client = RPCClient(HOST, derive_rpc_port(port), default_timeout=2.0)
    try:
        assert "ping" in app.rpc_dispatcher.methods
        assert "_rpc_enroll" not in app.rpc_dispatcher.methods
        assert await client.call("ping", x=3) == {"pong": 3}
        assert hits[curve.ENROLL_PATH] == 1 and hits["/ping"] == 0
        with pytest.raises(RPCError, match="unknown method"):
            await client.call(
                "_rpc_enroll", client_pub=curve.client_keypair()[0].decode()
            )
    finally:
        await client.close()
        await served.stop()
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_unenrolled_client_falls_back_to_https_then_reenrolls(
    tmp_path, monkeypatch
):
    tls_env(monkeypatch, make_pki(tmp_path))
    monkeypatch.setattr(dispatcher, "_RPC_PROBE_TIMEOUT", 0.5)
    port = _free_http_port()
    rpc_port = derive_rpc_port(port)
    app, hits = _app(tmp_path, port)
    served = await _serve_tls(app, port)
    try:
        # A client key the server never admitted, with the right server key.
        monkeypatch.setattr(curve, "_CLIENT_KEYS", zmq.curve_keypair())
        assert app.rpc_dispatcher.curve_public is not None
        curve._SERVER_KEYS[(HOST, rpc_port)] = app.rpc_dispatcher.curve_public

        first = await async_private_dispatcher(
            "SRV", HOST, port, "ping", params_dict={"x": 1}
        )
        assert first == ({"pong": 1}, ErrorCodes.none)
        assert hits["/ping"] == 1  # served by the HTTPS fallback
        assert (HOST, rpc_port) not in curve._SERVER_KEYS

        second = await async_private_dispatcher(
            "SRV", HOST, port, "ping", params_dict={"x": 2}
        )
        assert second == ({"pong": 2}, ErrorCodes.none)
        assert hits["/ping"] == 1  # this one went over RPC
        assert hits[curve.ENROLL_PATH] == 1
    finally:
        await served.stop()
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_server_restart_makes_the_client_enroll_again(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    port = _free_http_port()
    app1, _ = _app(tmp_path, port)
    served = await _serve_tls(app1, port)
    client = RPCClient(HOST, derive_rpc_port(port), default_timeout=2.0)
    try:
        assert await client.call("ping", x=1) == {"pong": 1}
        old_key = app1.rpc_dispatcher.curve_public
        await served.stop()

        app2, hits2 = _app(tmp_path, port)
        served = await _serve_tls(app2, port)
        assert app2.rpc_dispatcher.curve_public not in (None, old_key)
        with pytest.raises(asyncio.TimeoutError):
            await client.call("ping", timeout=0.5, x=2)
        assert await client.call("ping", x=3) == {"pong": 3}
        assert hits2[curve.ENROLL_PATH] == 1
    finally:
        await client.close()
        await served.stop()
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_two_servers_in_one_process_have_their_own_keys(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    port_a = _free_http_port()
    port_b = _free_http_port()
    while port_b == port_a:
        port_b = _free_http_port()
    app_a, _ = _app(tmp_path / "a", port_a)
    app_b, _ = _app(tmp_path / "b", port_b)
    served_a = await _serve_tls(app_a, port_a)
    served_b = await _serve_tls(app_b, port_b)
    client_a = RPCClient(HOST, derive_rpc_port(port_a), default_timeout=2.0)
    client_b = RPCClient(HOST, derive_rpc_port(port_b), default_timeout=2.0)
    try:
        assert await client_a.call("ping", x=1) == {"pong": 1}
        assert await client_b.call("ping", x=2) == {"pong": 2}
        assert app_a.rpc_dispatcher.curve_public != app_b.rpc_dispatcher.curve_public
    finally:
        await client_a.close()
        await client_b.close()
        await served_a.stop()
        await served_b.stop()
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_sync_private_dispatcher_goes_over_curve_rpc(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    port = _free_http_port()
    app, hits = _app(tmp_path, port)
    served = await _serve_tls(app, port)
    try:
        result = await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: private_dispatcher("SRV", HOST, port, "ping", params_dict={"x": 2}),
        )
        assert result == ({"pong": 2}, ErrorCodes.none)
        assert hits["/ping"] == 0 and hits[curve.ENROLL_PATH] == 1
    finally:
        close_all_sync_rpc_clients()
        await served.stop()
        await aclose_all_rpc_clients()


def test_enroll_rejects_bad_keys_and_an_unbound_dispatcher(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    app, _ = _app(tmp_path, _free_http_port())
    http = TestClient(app)  # no lifespan: the RPC dispatcher is not serving
    public, _ = zmq.curve_keypair()
    bad = http.post(curve.ENROLL_PATH, json={"client_pub": "short"})
    assert bad.status_code == 400
    unbound = http.post(curve.ENROLL_PATH, json={"client_pub": public.decode()})
    assert unbound.status_code == 503
    assert not curve.ALLOWED.callback("*", public)


@pytest.mark.asyncio
async def test_recent_enroll_failure_sends_the_call_straight_to_https(
    tmp_path, monkeypatch
):
    tls_env(monkeypatch, make_pki(tmp_path))
    port = _free_http_port()
    rpc_port = derive_rpc_port(port)
    app, hits = _app(tmp_path, port)
    served = await _serve_tls(app, port)
    try:
        # As if an enrollment with this peer failed a moment ago.
        curve._ENROLL_BACKOFF[(HOST, rpc_port)] = curve.monotonic() + 60.0
        result = await async_private_dispatcher(
            "SRV", HOST, port, "ping", params_dict={"x": 4}
        )
        assert result == ({"pong": 4}, ErrorCodes.none)
        assert hits["/ping"] == 1  # served over HTTPS
        assert hits[curve.ENROLL_PATH] == 0  # no enrollment round trip
    finally:
        await served.stop()
        await aclose_all_rpc_clients()


def test_enroll_route_is_not_an_endpoint_url(tmp_path, monkeypatch):
    """F9: the TLS-only route never reaches fast_urls / schema generation."""
    from types import SimpleNamespace

    from helao.hexagon.app.endpoint_manager import EndpointManager

    tls_env(monkeypatch, make_pki(tmp_path))
    app, _ = _app(tmp_path, _free_http_port())
    assert curve.ENROLL_PATH in {r.path for r in app.routes}
    urls = EndpointManager(SimpleNamespace(routes=app.routes)).get_endpoint_urls()
    paths = {u["path"] for u in urls}
    assert "/ping" in paths and curve.ENROLL_PATH not in paths


@pytest.mark.asyncio
async def test_a_server_calls_itself_over_curve_without_enrolling(
    tmp_path, monkeypatch
):
    """A server dispatching to itself (an orchestrator's own actions) is
    enrolled with its own dispatcher at startup, so it never enrolls over its
    own HTTPS port, which is not serving yet when the first self-call comes."""
    tls_env(monkeypatch, make_pki(tmp_path))
    port = _free_http_port()
    app, hits = _app(tmp_path, port)
    served = await _serve_tls(app, port, as_remote=False)
    try:
        before = sum(dispatcher.HTTP_FALLBACKS.values())
        result = await async_private_dispatcher(
            "SRV", HOST, port, "ping", params_dict={"x": 6}
        )
        assert result == ({"pong": 6}, ErrorCodes.none)
        assert hits[curve.ENROLL_PATH] == 0 and hits["/ping"] == 0
        assert sum(dispatcher.HTTP_FALLBACKS.values()) == before
    finally:
        await served.stop()
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_wildcard_fallback_bind_still_serves_curve(tmp_path, monkeypatch):
    """A config host that cannot bind falls back to 0.0.0.0, still CURVE."""
    tls_env(monkeypatch, make_pki(tmp_path))
    port = _free_http_port()
    app, _ = _app(tmp_path, port)
    app.server_cfg["host"] = "192.0.2.1"  # TEST-NET-1: not a local address
    served = await _serve_tls(app, port)
    client = RPCClient(HOST, derive_rpc_port(port), default_timeout=2.0)
    try:
        assert app.rpc_dispatcher.curve_public is not None
        assert await client.call("ping", x=5) == {"pong": 5}
    finally:
        await client.close()
        await served.stop()
        await aclose_all_rpc_clients()
