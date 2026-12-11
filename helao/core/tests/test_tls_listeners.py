"""mTLS on the FastAPI port (TLS spec sections 2 and 6, "Integration").

Every FastAPI server (action, orchestrator, operator) runs under
fast_launcher.make_uvicorn_config, so HTTP, /ws_* and /docs share one mTLS
port. Each faces three clients: no certificate, a certificate from a foreign
CA, and a good certificate.
"""

import asyncio
import ssl

import httpx
import pytest
import websockets
from fastapi import FastAPI, WebSocket

import fast_launcher
from helao.core.tests.tls_fixtures import (
    free_port,
    make_pki,
    serve_uvicorn,
    stop_uvicorn,
    tls_env,
)
from helao.helpers.dispatcher import get_http_client
from helao.helpers.tls import client_context, reset_tls_cache, uvicorn_kwargs

_TLS_VARS = ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY")


@pytest.fixture
def pki(tmp_path, monkeypatch):
    reset_tls_cache()
    p = make_pki(tmp_path)
    tls_env(monkeypatch, p)
    yield p
    reset_tls_cache()


def _bad_contexts(pki) -> dict:
    no_cert = ssl.create_default_context(cafile=str(pki["ca"]))
    foreign = ssl.create_default_context(cafile=str(pki["ca"]))
    foreign.load_cert_chain(
        str(pki["foreign_client_cert"]), str(pki["foreign_client_key"])
    )
    return {"no_cert": no_cert, "foreign_ca": foreign}


def _app(calls: list) -> FastAPI:
    app = FastAPI()

    @app.post("/SIM/noop")
    async def noop():
        calls.append("post")
        return {"ok": True}

    @app.websocket("/ws_status")
    async def ws_status(ws: WebSocket):
        await ws.accept()
        await ws.send_text("hello")
        await ws.close()

    return app


async def _serve(app, port: int):
    cfg = fast_launcher.make_uvicorn_config(app, {"host": "127.0.0.1", "port": port})
    return await serve_uvicorn(
        app,
        port,
        timeout_graceful_shutdown=cfg.timeout_graceful_shutdown,
        **uvicorn_kwargs(),
    )


_stop = stop_uvicorn


def test_uvicorn_config_is_unchanged_with_tls_off(monkeypatch):
    for var in _TLS_VARS:
        monkeypatch.delenv(var, raising=False)
    reset_tls_cache()
    cfg = fast_launcher.make_uvicorn_config(object(), {"host": "127.0.0.1", "port": 1})
    assert cfg.ssl_certfile is None and cfg.ssl_ca_certs is None
    assert (cfg.host, cfg.port, cfg.log_level) == ("127.0.0.1", 1, "warning")
    assert cfg.timeout_graceful_shutdown == 5


def test_uvicorn_config_requires_client_certs_with_tls_on(pki):
    cfg = fast_launcher.make_uvicorn_config(object(), {"host": "127.0.0.1", "port": 1})
    assert cfg.ssl_cert_reqs == ssl.CERT_REQUIRED
    assert cfg.ssl_ca_certs is not None and cfg.ssl_certfile is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["no_cert", "foreign_ca"])
async def test_http_and_docs_refuse_a_client_without_a_good_cert(pki, who):
    calls = []
    port = free_port()
    server, task = await _serve(_app(calls), port)
    try:
        ctx = _bad_contexts(pki)[who]
        async with httpx.AsyncClient(verify=ctx, trust_env=False, timeout=5) as c:
            with pytest.raises(httpx.TransportError):
                await c.post(f"https://127.0.0.1:{port}/SIM/noop")
            with pytest.raises(httpx.TransportError):
                await c.get(f"https://127.0.0.1:{port}/docs")
    finally:
        await _stop(server, task)
    assert calls == [], "a request without a good cert reached the app"


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["no_cert", "foreign_ca"])
async def test_ws_status_refuses_a_client_without_a_good_cert(pki, who):
    port = free_port()
    server, task = await _serve(_app([]), port)
    try:
        with pytest.raises((OSError, websockets.exceptions.WebSocketException)):
            async with websockets.connect(
                f"wss://127.0.0.1:{port}/ws_status",
                ssl=_bad_contexts(pki)[who],
                proxy=None,
                open_timeout=5,
            ) as ws:
                await ws.recv()
    finally:
        await _stop(server, task)


@pytest.mark.asyncio
async def test_http_ws_and_docs_serve_a_good_cert(pki):
    calls = []
    port = free_port()
    server, task = await _serve(_app(calls), port)
    try:
        async with httpx.AsyncClient(
            verify=client_context(), trust_env=False, timeout=5  # type: ignore[arg-type]
        ) as c:
            post = await c.post(f"https://127.0.0.1:{port}/SIM/noop")
            docs = await c.get(f"https://127.0.0.1:{port}/docs")
        async with websockets.connect(
            f"wss://127.0.0.1:{port}/ws_status",
            ssl=client_context(),
            proxy=None,
            open_timeout=5,
        ) as ws:
            greeting = await ws.recv()
    finally:
        await _stop(server, task)
    assert post.json() == {"ok": True}
    assert docs.status_code == 200
    assert greeting == "hello"
    assert calls == ["post"]


@pytest.mark.asyncio
async def test_a_plaintext_client_fails_fast_on_a_tls_port(pki):
    port = free_port()
    server, task = await _serve(_app([]), port)
    loop = asyncio.get_running_loop()
    try:
        started = loop.time()
        async with httpx.AsyncClient(
            trust_env=False, timeout=httpx.Timeout(None, connect=5)
        ) as c:
            with pytest.raises(httpx.TransportError):
                await c.post(f"http://127.0.0.1:{port}/SIM/noop")
        elapsed = loop.time() - started
    finally:
        await _stop(server, task)
    assert elapsed < 5, f"plaintext call took {elapsed:.1f}s to fail"


@pytest.mark.asyncio
async def test_idle_pooled_connection_does_not_stall_shutdown(pki):
    """Known cost: with TLS on, an idle pooled keep-alive conn delays a graceful
    stop by about timeout_graceful_shutdown. It must stay bounded by it."""
    port = free_port()
    grace = fast_launcher.make_uvicorn_config(
        object(), {"host": "127.0.0.1", "port": port}
    ).timeout_graceful_shutdown
    server, task = await _serve(_app([]), port)
    client = await get_http_client(httpx.Timeout(5))
    resp = await client.post(f"https://127.0.0.1:{port}/SIM/noop")
    assert resp.status_code == 200
    loop = asyncio.get_running_loop()
    started = loop.time()
    await stop_uvicorn(server, task, abort=False)
    elapsed = loop.time() - started
    print(f"graceful stop with idle pooled conn: {elapsed:.2f}s")
    assert elapsed < grace + 3
