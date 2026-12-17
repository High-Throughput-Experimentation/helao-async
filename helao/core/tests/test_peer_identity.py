"""Client-cert CN identity: helpers, and the relay's spoof-proof forwarding."""

import asyncio
import contextlib
import threading
import time

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request

import reflex_launcher as rl
from helao.core.tests.tls_fixtures import free_port
from helao.ui.shared import peer_identity
from helao.ui.shared.peer_identity import (
    CLIENT_CN_HEADER,
    holder_label,
    is_station_console,
    peer_cn_from_cert,
)


def _cert(cn):
    return {"subject": ((("commonName", cn),),)}


def test_peer_cn_from_cert():
    assert peer_cn_from_cert(_cert("hte-eche-10-console")) == "hte-eche-10-console"
    assert peer_cn_from_cert(None) is None
    assert peer_cn_from_cert({}) is None


def test_is_station_console():
    assert is_station_console("hte-eche-10-console", "hte-eche-10")
    assert is_station_console("HTE-ECHE-10-Console", "hte-eche-10")
    assert not is_station_console("hte-eche-10-consolex", "hte-eche-10")
    assert not is_station_console("dan", "hte-eche-10")
    assert not is_station_console(None, "hte-eche-10")


def test_holder_label():
    assert holder_label("hte-eche-10-console", "hte-eche-10", "hub") == "station console"
    from helao.ui.shared.peer_identity import HUB_CN

    assert HUB_CN == "hte-note-01-proxy"
    assert holder_label(HUB_CN, "hte-eche-10", HUB_CN) == "remote (hub)"
    assert holder_label("hub", "hte-eche-10", "hub") == "remote (hub)"
    assert holder_label("dan", "hte-eche-10", "hub") == "remote (dan)"
    assert holder_label("dan", "hte-eche-10", None) == "remote (dan)"
    assert holder_label("HUB", "hte-eche-10", "hub") == "remote (hub)"
    assert holder_label(None, "hte-eche-10", "hub") == "remote"


class _Base:
    def connection_made(self, transport):
        pass

    def connection_lost(self, exc):
        pass


class _Transport:
    def __init__(self, ssl_object, peer):
        self.info = {"ssl_object": ssl_object, "peername": peer}

    def get_extra_info(self, name):
        return self.info[name]


class _Ssl:
    def __init__(self, cert):
        self.cert = cert

    def getpeercert(self):
        return self.cert


def test_track_peer_certs_follows_a_connection():
    proto = peer_identity.track_peer_certs(_Base)()
    key = ("1.2.3.4", 5)
    proto.connection_made(_Transport(_Ssl(_cert("dan")), key))
    assert peer_identity.peer_cn({"client": key}) == "dan"
    proto.connection_lost(None)
    assert key not in peer_identity.PEER_CERTS


def test_track_peer_certs_ignores_plain_connections():
    proto = peer_identity.track_peer_certs(_Base)()
    proto.connection_made(_Transport(None, ("1.2.3.4", 6)))
    assert ("1.2.3.4", 6) not in peer_identity.PEER_CERTS
    proto.connection_lost(None)


def test_old_connection_cannot_delete_a_newer_entry():
    cls = peer_identity.track_peer_certs(_Base)
    old, new, key = cls(), cls(), ("1.2.3.4", 7)
    old.connection_made(_Transport(_Ssl(_cert("a")), key))
    new.connection_made(_Transport(_Ssl(_cert("b")), key))
    old.connection_lost(None)
    try:
        assert peer_identity.peer_cn({"client": key}) == "b"
    finally:
        new.connection_lost(None)


@contextlib.contextmanager
def _serve(app):
    port = free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    )
    loop = asyncio.new_event_loop()
    thread = threading.Thread(
        target=lambda: loop.run_until_complete(server.serve()), daemon=True
    )
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            time.sleep(0.05)
        assert server.started
        yield port
    finally:
        loop.call_soon_threadsafe(setattr, server, "should_exit", True)
        thread.join(timeout=10)
        loop.close()


def _echo_backend():
    app = FastAPI()

    @app.get("/ping")
    async def ping(request: Request):
        return {"cn": request.headers.get(CLIENT_CN_HEADER)}

    return app


async def _relay_get(front, headers, client):
    transport = httpx.ASGITransport(app=front, client=client)
    async with httpx.AsyncClient(transport=transport, base_url="http://x") as c:
        return (await c.get("/ping", headers=headers)).json()["cn"]


@pytest.mark.asyncio
async def test_relay_overwrites_spoofed_cn_header(tmp_path):
    peer_identity.PEER_CERTS[("9.9.9.9", 1)] = _cert("dan")
    try:
        with _serve(_echo_backend()) as port:
            front = rl.frontend_app(str(tmp_path), f"http://127.0.0.1:{port}", True)
            spoof = {CLIENT_CN_HEADER: "hte-eche-10-console"}
            assert await _relay_get(front, spoof, ("9.9.9.9", 1)) == "dan"
            # No cert behind the connection: the spoofed value must not pass through.
            assert await _relay_get(front, spoof, ("8.8.8.8", 2)) is None
    finally:
        peer_identity.PEER_CERTS.pop(("9.9.9.9", 1), None)
