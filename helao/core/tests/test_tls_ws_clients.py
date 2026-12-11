"""WebSocket clients and URL builders follow the TLS mode (TLS spec section 3)."""

import asyncio

import pytest
from fastapi import FastAPI, WebSocket

from helao.core.models.action import ActionModel
from helao.core.models.machine import MachineModel
from helao.core.tests.tls_fixtures import (
    free_port,
    make_pki,
    serve_uvicorn,
    stop_uvicorn,
    tls_env,
)
from helao.helpers.tls import reset_tls_cache, uvicorn_kwargs
from helao.helpers.ws_utils import WsSubscriber, WsSyncClient, wire_dumps
from helao.ui.reflex.ingest import WsIngest

_TLS_VARS = ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY")


@pytest.fixture(autouse=True)
def _fresh_tls():
    reset_tls_cache()
    yield
    reset_tls_cache()


def _tls(on: bool, tmp_path, monkeypatch) -> None:
    if on:
        tls_env(monkeypatch, make_pki(tmp_path))
    else:
        for var in _TLS_VARS:
            monkeypatch.delenv(var, raising=False)
        reset_tls_cache()


async def _serve(port: int):
    app = FastAPI()

    @app.websocket("/ws_data")
    async def ws_data(ws: WebSocket):
        await ws.accept()
        await ws.send_bytes(wire_dumps({"n": 1}))
        try:
            await ws.receive_text()  # returns/raises once the client leaves
        except Exception:
            pass

    return await serve_uvicorn(
        app, port, timeout_graceful_shutdown=2, **uvicorn_kwargs()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("tls_on", [False, True])
async def test_ws_subscriber_reads_a_frame(tls_on, tmp_path, monkeypatch):
    _tls(tls_on, tmp_path, monkeypatch)
    port = free_port()
    server, task = await _serve(port)
    sub = WsSubscriber("127.0.0.1", port, "ws_data")
    try:
        for _ in range(100):
            if sub.recv_queue:
                break
            await asyncio.sleep(0.05)
        got = list(sub.recv_queue)
    finally:
        sub.subscriber_task.cancel()
        await asyncio.gather(sub.subscriber_task, return_exceptions=True)
        await stop_uvicorn(server, task)
    assert sub.data_url == ("wss" if tls_on else "ws") + f"://127.0.0.1:{port}/ws_data"
    assert got == [{"n": 1}]


@pytest.mark.asyncio
@pytest.mark.parametrize("tls_on", [False, True])
async def test_ws_sync_client_reads_a_frame(tls_on, tmp_path, monkeypatch):
    _tls(tls_on, tmp_path, monkeypatch)
    port = free_port()
    server, task = await _serve(port)
    client = WsSyncClient("127.0.0.1", port, "ws_data")
    try:
        got = await asyncio.to_thread(client.read_messages)
    finally:
        await stop_uvicorn(server, task)
    assert client.data_url.startswith("wss://" if tls_on else "ws://")
    assert got == {"n": 1}


@pytest.mark.parametrize("tls_on", [False, True])
def test_reflex_ingest_url_follows_the_mode(tls_on, tmp_path, monkeypatch):
    _tls(tls_on, tmp_path, monkeypatch)
    url = WsIngest("127.0.0.1", 5001, "ws_live").url
    assert url == ("wss" if tls_on else "ws") + "://127.0.0.1:5001/ws_live"


@pytest.mark.parametrize("tls_on", [False, True])
def test_action_url_follows_the_mode(tls_on, tmp_path, monkeypatch):
    _tls(tls_on, tmp_path, monkeypatch)
    am = ActionModel(
        action_name="run_thing",
        action_server=MachineModel(server_name="DRV", hostname="127.0.0.1", port=8123),
    )
    scheme = "https" if tls_on else "http"
    assert am.url == f"{scheme}://127.0.0.1:8123/DRV/run_thing"
