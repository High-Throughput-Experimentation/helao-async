"""The Reflex frontend's backend relay, TLS on and off (spec section 4)."""

import asyncio
import contextlib
import ssl
import threading
import time

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import JSONResponse, Response

import reflex_launcher as rl
from helao.core.tests.tls_fixtures import free_port, make_pki, tls_env
from helao.helpers import config_loader
from helao.helpers.tls import reset_tls_cache, uvicorn_kwargs
from helao.ui.reflex.xy_component import BUFFER_ROUTE_PREFIX

DEAD_PROXY = "http://127.0.0.1:9"


@contextlib.contextmanager
def _serve(app, **kwargs):
    """Run ``app`` under uvicorn on an ephemeral loopback port; yield the port."""
    port = free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", **kwargs)
    )
    loop = asyncio.new_event_loop()
    thread = threading.Thread(
        target=lambda: loop.run_until_complete(server.serve()), daemon=True
    )
    thread.start()

    def stop():
        # Abort open connections first, as tls_fixtures.stop_uvicorn does: a
        # pooled client holds one, and under TLS a clean close waits ~30 s for
        # the peer's close_notify. Done on the server's own loop; a transport
        # is not thread-safe (aborting from here segfaulted under uvloop).
        for conn in list(server.server_state.connections):
            conn.transport.abort()
        server.should_exit = True

    try:
        for _ in range(200):
            if server.started:
                break
            time.sleep(0.05)
        assert server.started, "test server never started"
        yield port
    finally:
        loop.call_soon_threadsafe(stop)
        thread.join(timeout=10)
        loop.close()


def _stub_backend() -> FastAPI:
    """Stands in for the Reflex backend: one route of each kind the relay carries."""
    app = FastAPI()

    @app.post("/runners/{key}/frame")
    async def frame(key: str, request: Request):
        return JSONResponse(
            {
                "key": key,
                "query": request.url.query,
                "body": (await request.body()).decode("utf-8"),
                "x_probe": request.headers.get("x-probe"),
                "host": request.headers.get("host"),
            },
            headers={"x-backend": "yes"},
        )

    @app.get("/ping")
    async def ping():
        return "pong"

    @app.get(f"{BUFFER_ROUTE_PREFIX}/{{panel_id}}")
    async def buffers(panel_id: str):
        return Response(
            b"FRAME" + panel_id.encode(), media_type="application/octet-stream"
        )

    @app.websocket("/_event/")
    async def event(ws: WebSocket):
        offered = ws.scope.get("subprotocols") or [None]
        await ws.accept(subprotocol=offered[0])
        await ws.send_text(f"origin={ws.headers.get('origin')} query={ws.url.query}")
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                return
            if message.get("text") is not None:
                await ws.send_text("echo:" + message["text"])
            else:
                await ws.send_bytes(message["bytes"])

    return app


def _client_ctx(pki, which="client"):
    """Trust the test CA; present ``which``'s cert (``None`` for no cert)."""
    ctx = ssl.create_default_context(cafile=str(pki["ca"]))
    if which:
        ctx.load_cert_chain(str(pki[f"{which}_cert"]), str(pki[f"{which}_key"]))
    return ctx


@pytest.fixture
def pki(tmp_path, monkeypatch):
    monkeypatch.setattr(config_loader, "CONFIG", None)
    keys = make_pki(tmp_path)
    tls_env(monkeypatch, keys)
    yield keys
    reset_tls_cache()


@pytest.fixture
def tls_off(monkeypatch):
    for var in ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(config_loader, "CONFIG", None)
    reset_tls_cache()
    yield
    reset_tls_cache()


@pytest.fixture
def dead_proxy(monkeypatch):
    """A station's proxy settings, pointing nowhere. The loopback hop must ignore them."""
    for var in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(var, raising=False)
    for var in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(var, DEAD_PROXY)


@pytest.fixture
def bundle(tmp_path):
    root = tmp_path / "bundle_static"
    (root / "runners").mkdir(parents=True)
    (root / "index.html").write_text("<html>static</html>", encoding="utf-8")
    (root / "runners" / "index.html").write_text(
        "<html>runners page</html>", encoding="utf-8"
    )
    return root


def test_tls_frontend_relays_http_to_the_backend(pki, bundle, dead_proxy):
    with _serve(_stub_backend()) as backend_port:
        front = rl.frontend_app(str(bundle), f"http://127.0.0.1:{backend_port}", True)
        with _serve(front, **uvicorn_kwargs()) as port:
            base = f"https://127.0.0.1:{port}"
            with httpx.Client(verify=_client_ctx(pki), trust_env=False) as client:
                resp = client.post(
                    f"{base}/runners/R1/frame?a=1&b=2",
                    content=b'{"x":1}',
                    headers={"x-probe": "p", "content-type": "application/json"},
                )
                assert resp.status_code == 200
                assert resp.json() == {
                    "key": "R1",
                    "query": "a=1&b=2",
                    "body": '{"x":1}',
                    "x_probe": "p",
                    # The browser's Host is dropped; httpx names the backend.
                    "host": f"127.0.0.1:{backend_port}",
                }
                assert resp.headers["x-backend"] == "yes"
                assert client.get(f"{base}/ping").json() == "pong"
                buf = client.get(f"{base}{BUFFER_ROUTE_PREFIX}/panel-x")
                assert buf.content == b"FRAMEpanel-x"
                assert buf.headers["content-type"] == "application/octet-stream"
                # The /runners *page* is the static bundle, not the backend.
                page = client.get(f"{base}/runners/")
                assert page.status_code == 200
                assert "runners page" in page.text


@pytest.mark.parametrize("which", [None, "foreign_client"])
def test_tls_frontend_refuses_a_client_without_a_good_cert(pki, bundle, which):
    with _serve(_stub_backend()) as backend_port:
        front = rl.frontend_app(str(bundle), f"http://127.0.0.1:{backend_port}", True)
        with _serve(front, **uvicorn_kwargs()) as port:
            with httpx.Client(verify=_client_ctx(pki, which), trust_env=False) as c:
                with pytest.raises(httpx.TransportError):
                    c.get(f"https://127.0.0.1:{port}/ping")


@pytest.mark.asyncio
async def test_tls_frontend_relays_the_event_websocket(pki, bundle, dead_proxy):
    from websockets.asyncio.client import connect

    with _serve(_stub_backend()) as backend_port:
        front = rl.frontend_app(str(bundle), f"http://127.0.0.1:{backend_port}", True)
        with _serve(front, **uvicorn_kwargs()) as port:
            origin = f"https://127.0.0.1:{port}"
            async with connect(
                f"wss://127.0.0.1:{port}/_event/?EIO=4&transport=websocket",
                ssl=_client_ctx(pki),
                origin=origin,
                subprotocols=["reflex-version"],
                proxy=None,
                max_size=None,
            ) as ws:
                # Without the backend's subprotocol echoed, a browser drops
                # the socket.
                assert ws.subprotocol == "reflex-version"
                # The backend's origin check sees the browser's Origin.
                assert await ws.recv() == (
                    f"origin={origin} query=EIO=4&transport=websocket"
                )
                await ws.send("hello")
                assert await ws.recv() == "echo:hello"
                # Above websockets' 1 MiB default max_size on the relay's leg.
                big = b"\x00" * (2 * 1024 * 1024)
                await ws.send(big)
                assert await ws.recv() == big


@pytest.mark.asyncio
@pytest.mark.parametrize("which", [None, "foreign_client"])
async def test_tls_frontend_refuses_a_websocket_without_a_good_cert(pki, bundle, which):
    from websockets.asyncio.client import connect
    from websockets.exceptions import WebSocketException

    with _serve(_stub_backend()) as backend_port:
        front = rl.frontend_app(str(bundle), f"http://127.0.0.1:{backend_port}", True)
        with _serve(front, **uvicorn_kwargs()) as port:
            with pytest.raises((OSError, WebSocketException)):
                async with connect(
                    f"wss://127.0.0.1:{port}/_event/?EIO=4&transport=websocket",
                    ssl=_client_ctx(pki, which),
                    proxy=None,
                ) as ws:
                    await ws.recv()


def test_tls_off_relays_only_the_chart_buffer(tls_off):
    routes = rl.relay_routes(False)
    assert rl.relayed(routes, f"{BUFFER_ROUTE_PREFIX}/p1", "GET")
    for path, method in (
        ("/_event/", "WEBSOCKET"),
        ("/ping", "GET"),
        ("/runners/R1/frame", "POST"),
        ("/runners/R1", "DELETE"),
        ("/runners_busy", "GET"),
    ):
        assert not rl.relayed(routes, path, method), (path, method)


def test_serve_frontend_in_tls_mode_is_mtls_and_targets_loopback(
    pki, bundle, monkeypatch
):
    seen = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(app=app, **kw))
    rl._serve_frontend(str(bundle), "station5", 5010)
    expected = uvicorn_kwargs()
    assert expected and all(seen[k] == v for k, v in expected.items())
    assert seen["ssl_cert_reqs"] == ssl.CERT_REQUIRED
    assert seen["app"].backend_url == "http://127.0.0.1:5011"
    assert rl.relayed(seen["app"].routes, "/_event/", "WEBSOCKET")


def test_serve_frontend_with_tls_off_is_plain_and_unchanged(
    tls_off, bundle, monkeypatch
):
    seen = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(app=app, **kw))
    rl._serve_frontend(str(bundle), "station5", 5010)
    assert not any(k.startswith("ssl_") for k in seen)
    assert seen["app"].backend_url == "http://station5:5011"
    assert not rl.relayed(seen["app"].routes, "/_event/", "WEBSOCKET")


# --- Fix round 1: path validation and relay hygiene ---------------------------


class _Recording:
    """ASGI wrapper noting every path that reaches the stub backend."""

    def __init__(self, app, seen):
        self.app, self.seen = app, seen

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            self.seen.append(scope["path"])
        await self.app(scope, receive, send)


def _raw_get(port, target):
    """GET with the request target untouched (httpx would resolve ``..``)."""
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.putrequest("GET", target, skip_host=False, skip_accept_encoding=True)
        conn.endheaders()
        resp = conn.getresponse()
        return resp.status, resp.read(), resp.getheaders()
    finally:
        conn.close()


@pytest.mark.parametrize(
    "target",
    [
        "/_upload/../docs",
        "/_upload/..%2Fdocs",
        "/_event/../../openapi.json",
        "/_upload/%2e%2e/runners/K/frame",
        "/ping/../runners/K/frame",
        "/_upload//docs",
        "/_upload/%5c..%5cdocs",
    ],
)
def test_relay_refuses_dot_segment_and_encoded_paths(tls_off, bundle, target):
    seen: list = []
    with _serve(_Recording(_stub_backend(), seen)) as backend_port:
        front = rl.frontend_app(str(bundle), f"http://127.0.0.1:{backend_port}", True)
        with _serve(front) as port:
            status, _, _ = _raw_get(port, target)
    assert status == 404, target
    assert seen == [], f"{target} reached the backend as {seen}"


@pytest.mark.asyncio
async def test_relay_refuses_a_dot_segment_websocket(tls_off, bundle):
    from websockets.asyncio.client import connect
    from websockets.exceptions import WebSocketException

    seen: list = []
    with _serve(_Recording(_stub_backend(), seen)) as backend_port:
        front = rl.frontend_app(str(bundle), f"http://127.0.0.1:{backend_port}", True)
        with _serve(front) as port:
            with pytest.raises((OSError, WebSocketException)):
                async with connect(
                    f"ws://127.0.0.1:{port}/_event/../x", proxy=None
                ) as ws:
                    await ws.recv()
    assert seen == []


def test_relay_still_serves_static_pages(tls_off, bundle):
    (bundle / "assets").mkdir()
    (bundle / "assets" / "app.js").write_text("js", encoding="utf-8")
    with _serve(_stub_backend()) as backend_port:
        front = rl.frontend_app(str(bundle), f"http://127.0.0.1:{backend_port}", True)
        with _serve(front) as port:
            for target, text in (
                ("/runners", "runners page"),
                ("/runners/", "runners page"),
                ("/assets/app.js", "js"),
            ):
                status, body, headers = _raw_get(port, target)
                if target == "/runners":
                    # StaticFiles redirects a directory to its slash form; what
                    # matters is that it is not a backend 404/405.
                    assert status == 307, target
                    assert dict(headers)["location"].endswith("/runners/")
                    continue
                assert status == 200, target
                assert text in body.decode(), target


def test_relay_headers_pass_utf8_and_are_not_duplicated(tls_off, bundle):
    backend = FastAPI()

    @backend.get("/ping")
    async def ping():
        resp = Response("x")
        resp.raw_headers.append((b"x-utf", "é".encode("utf-8")))
        return resp

    with _serve(backend) as backend_port:
        front = rl.frontend_app(str(bundle), f"http://127.0.0.1:{backend_port}", True)
        with _serve(front) as port:
            import http.client

            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.request("GET", "/ping")
            resp = conn.getresponse()
            names = [k.lower() for k, _ in resp.getheaders()]
            assert resp.status == 200
            assert names.count("date") == 1 and names.count("server") == 1
            assert resp.getheader("x-utf").encode("latin-1") == "é".encode("utf-8")
            conn.close()


@pytest.mark.asyncio
async def test_relay_ignores_a_client_that_disconnects_mid_body(monkeypatch):
    from starlette.requests import ClientDisconnect

    from helao.helpers import dispatcher

    async def no_client(*_):
        raise AssertionError("backend called without a body")

    monkeypatch.setattr(dispatcher, "get_http_client", no_client)

    class Req:
        method = "POST"
        headers = {}
        scope: dict = {}

        class url:
            path = "/ping"
            query = ""

        async def body(self):
            raise ClientDisconnect()

    relay = rl.BackendRelay(None, "http://127.0.0.1:1", [])
    resp = await relay._http(Req())
    assert resp.status_code == 499


@pytest.mark.asyncio
async def test_websocket_closes_the_backend_when_accept_fails(monkeypatch):
    import websockets.asyncio.client as ws_client

    closed = []

    class Backend:
        subprotocol = None

        async def close(self):
            closed.append(True)

    async def fake_connect(*_, **__):
        return Backend()

    monkeypatch.setattr(ws_client, "connect", fake_connect)

    class Browser:
        scope = {}
        headers = {}

        class url:
            path = "/_event/"
            query = ""

        async def accept(self, **_):
            raise RuntimeError("browser gone")

        async def close(self, **_):
            pass

    relay = rl.BackendRelay(None, "http://127.0.0.1:1", [])
    with pytest.raises(RuntimeError):
        await relay._websocket(Browser())
    assert closed == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("tls", [False, True])
async def test_relay_passes_a_lifespan_scope_to_the_wrapped_app(tls):
    seen = []

    async def app(scope, receive, send):
        seen.append(scope["type"])

    relay = rl.BackendRelay(app, "http://127.0.0.1:1", rl.relay_routes(tls))
    await relay({"type": "lifespan"}, None, None)
    assert seen == ["lifespan"]


def test_tls_off_head_on_the_chart_buffer_matches_get(tls_off, bundle):
    """HEAD reaches the real buffer route and answers as GET does, minus the body."""
    import numpy as np

    from helao.ui.reflex.xy_component import BufferStore, make_buffer_router

    store = BufferStore()
    store.put("p1", 7, [memoryview(np.arange(4, dtype=np.float64).tobytes())])
    backend = FastAPI()
    backend.include_router(make_buffer_router(store))
    with _serve(backend) as backend_port:
        front = rl.frontend_app(str(bundle), f"http://127.0.0.1:{backend_port}", False)
        with _serve(front) as port:
            base = f"http://127.0.0.1:{port}{BUFFER_ROUTE_PREFIX}"
            with httpx.Client(trust_env=False) as client:
                for panel, version, status in (("p1", 7, 200), ("p1", 6, 404)):
                    url = f"{base}/{panel}?v={version}"
                    got = client.get(url)
                    head = client.head(url)
                    assert got.status_code == status
                    assert head.status_code == status
                    assert head.content == b""
                assert (
                    client.head(f"{base}/p1?v=7").headers["content-type"]
                    == "application/octet-stream"
                )
    routes = rl.relay_routes(False)
    assert not rl.relayed(routes, "/runners_busy", "HEAD")


def _cn_backend() -> FastAPI:
    """Backend that reports the x-helao-client-cn header it received."""
    app = FastAPI()

    @app.get("/ping")
    async def ping(request: Request):
        return {"cn": request.headers.get("x-helao-client-cn")}

    @app.websocket("/_event/")
    async def event(ws: WebSocket):
        await ws.accept()
        await ws.send_text(str(ws.headers.get("x-helao-client-cn")))
        await ws.close()

    return app


def test_tls_frontend_forwards_the_cert_cn_not_a_forged_xff(pki, bundle):
    from helao.ui.shared import peer_identity

    # A cert planted where a forged X-Forwarded-For would point the lookup.
    peer_identity.PEER_CERTS[("9.9.9.9", 0)] = {
        "subject": ((("commonName", "victim"),),)
    }
    try:
        with _serve(_cn_backend()) as backend_port:
            front = rl.frontend_app(
                str(bundle), f"http://127.0.0.1:{backend_port}", True
            )
            kwargs = {**uvicorn_kwargs(), **rl._peer_cert_kwargs()}
            with _serve(front, **kwargs) as port:
                with httpx.Client(verify=_client_ctx(pki), trust_env=False) as c:
                    resp = c.get(
                        f"https://127.0.0.1:{port}/ping",
                        headers={
                            "x-forwarded-for": "9.9.9.9",
                            "x-helao-client-cn": "spoof",
                        },
                    )
        assert resp.json() == {"cn": "client"}
    finally:
        peer_identity.PEER_CERTS.pop(("9.9.9.9", 0), None)


@pytest.mark.asyncio
async def test_tls_frontend_websocket_handshake_carries_the_real_cn(pki, bundle):
    from websockets.asyncio.client import connect

    with _serve(_cn_backend()) as backend_port:
        front = rl.frontend_app(str(bundle), f"http://127.0.0.1:{backend_port}", True)
        kwargs = {**uvicorn_kwargs(), **rl._peer_cert_kwargs()}
        with _serve(front, **kwargs) as port:
            async with connect(
                f"wss://127.0.0.1:{port}/_event/?EIO=4&transport=websocket",
                ssl=_client_ctx(pki),
                proxy=None,
                additional_headers={"x-helao-client-cn": "spoof"},
            ) as ws:
                assert await ws.recv() == "client"
