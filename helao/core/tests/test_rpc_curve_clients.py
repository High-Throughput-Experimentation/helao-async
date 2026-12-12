"""RPCClient / RPCSyncClient under CURVE (spec section 3, TLS phase 3)."""

import asyncio
import socket

import pytest
import zmq

from helao.core.rpc import RPCClient, RPCDispatcher, RPCSyncClient, curve
from helao.core.tests.test_rpc_curve_enroll import _reset_curve_state, _tls_off
from helao.core.tests.tls_fixtures import make_pki, tls_env

HOST = "127.0.0.1"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind((HOST, 0))
        return s.getsockname()[1]


@pytest.fixture(autouse=True)
def _fresh_curve_state():
    yield
    _reset_curve_state()


async def _dispatcher(curve_on: bool):
    disp = RPCDispatcher("srv")

    async def slow():
        await asyncio.sleep(0.5)
        return "late"

    disp.register("echo", lambda x=0: x)
    disp.register("slow", slow)
    port = _free_port()
    await disp.serve(HOST, port, curve=curve_on)
    return disp, port


def _fake_enroll(disp, calls: list):
    """Stand-ins for HTTPS enrollment: admit our key, cache the server's."""

    def enroll(host, port):
        calls.append((host, port))
        curve.ALLOWED.add(curve.client_keypair()[0])
        curve._SERVER_KEYS[(host, port)] = disp.curve_public
        return disp.curve_public

    async def aenroll(host, port):
        await asyncio.sleep(0.05)  # let concurrent first calls interleave
        return enroll(host, port)

    return aenroll, enroll


@pytest.mark.asyncio
async def test_concurrent_first_calls_enroll_once(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    disp, port = await _dispatcher(True)
    calls: list = []
    monkeypatch.setattr(curve, "ensure_enrolled", _fake_enroll(disp, calls)[0])
    client = RPCClient(HOST, port, default_timeout=2.0)
    try:
        results = await asyncio.gather(*(client.call("echo", x=i) for i in range(5)))
        assert results == [0, 1, 2, 3, 4]
        assert calls == [(HOST, port)]
        assert client._socket is not None
        assert client._socket.getsockopt(zmq.MECHANISM) == zmq.CURVE
    finally:
        await client.close()
        await disp.close()


@pytest.mark.asyncio
async def test_timeout_drops_key_and_socket_then_reenrolls(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    disp, port = await _dispatcher(True)
    calls: list = []
    monkeypatch.setattr(curve, "ensure_enrolled", _fake_enroll(disp, calls)[0])
    client = RPCClient(HOST, port, default_timeout=2.0)
    try:
        assert await client.call("echo", x=1) == 1
        with pytest.raises(asyncio.TimeoutError):
            await client.call("slow", timeout=0.1)
        assert (HOST, port) not in curve._SERVER_KEYS
        assert client._socket is None
        assert await client.call("echo", x=2) == 2
        assert len(calls) == 2
    finally:
        await client.close()
        await disp.close()


@pytest.mark.asyncio
async def test_sync_client_enrolls_and_reenrolls_after_timeout(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    disp, port = await _dispatcher(True)
    calls: list = []
    monkeypatch.setattr(curve, "ensure_enrolled_sync", _fake_enroll(disp, calls)[1])

    def drive():
        client = RPCSyncClient(HOST, port, default_timeout=2.0)
        try:
            first = client.call("echo", x=1)
            try:
                client.call("slow", timeout=0.1)
                timed_out = False
            except TimeoutError:
                timed_out = True
            forgotten = (HOST, port) not in curve._SERVER_KEYS
            second = client.call("echo", x=2)
            return first, timed_out, forgotten, second
        finally:
            client.close()

    try:
        result = await asyncio.get_running_loop().run_in_executor(None, drive)
        assert result == (1, True, True, 2)
        assert len(calls) == 2
    finally:
        await disp.close()


@pytest.mark.asyncio
async def test_tls_off_client_never_enrolls_and_keeps_socket_on_timeout(monkeypatch):
    _tls_off(monkeypatch)
    disp, port = await _dispatcher(False)

    async def boom(*args):
        raise AssertionError("enrolled with TLS off")

    monkeypatch.setattr(curve, "ensure_enrolled", boom)
    client = RPCClient(HOST, port, default_timeout=2.0)
    try:
        assert await client.call("echo", x=1) == 1
        sock = client._socket
        assert sock is not None
        assert sock.getsockopt(zmq.MECHANISM) == zmq.NULL
        with pytest.raises(asyncio.TimeoutError):
            await client.call("slow", timeout=0.1)
        assert client._socket is sock
    finally:
        await client.close()
        await disp.close()


@pytest.mark.asyncio
async def test_timeout_keeps_old_reader_for_inflight_replies(tmp_path, monkeypatch):
    """F5: a timeout detaches the socket but a concurrent slow call still lands."""
    tls_env(monkeypatch, make_pki(tmp_path))
    disp, port = await _dispatcher(True)
    calls: list = []
    monkeypatch.setattr(curve, "ensure_enrolled", _fake_enroll(disp, calls)[0])
    client = RPCClient(HOST, port, default_timeout=1.5)
    try:
        assert await client.call("echo", x=1) == 1
        old = client._socket
        inflight = asyncio.create_task(client.call("slow", timeout=3.0))
        await asyncio.sleep(0.05)
        with pytest.raises(asyncio.TimeoutError):
            await client.call("slow", timeout=0.1)
        assert client._socket is None
        assert not old.closed  # kept alive for the in-flight call
        assert await inflight == "late"
        await asyncio.sleep(3.0)  # the in-flight call's deadline (3.0 s) passes
        assert old.closed
        assert not client._retired
    finally:
        await client.close()
        await disp.close()


@pytest.mark.asyncio
async def test_retired_socket_lives_until_longest_inflight_deadline(
    tmp_path, monkeypatch
):
    """A long in-flight call (timeout > default_timeout) still gets its reply."""
    tls_env(monkeypatch, make_pki(tmp_path))
    disp, port = await _dispatcher(True)  # "slow" finishes after 0.5 s
    monkeypatch.setattr(curve, "ensure_enrolled", _fake_enroll(disp, [])[0])
    client = RPCClient(HOST, port, default_timeout=0.2)  # < handler time
    try:
        assert await client.call("echo", x=1) == 1
        inflight = asyncio.create_task(client.call("slow", timeout=3.0))
        await asyncio.sleep(0.05)
        with pytest.raises(asyncio.TimeoutError):
            await client.call("slow", timeout=0.1)  # detaches; default 0.2 s
        assert await inflight == "late"
    finally:
        await client.close()
        await disp.close()


def test_tls_off_sync_client_never_enrolls(monkeypatch):
    _tls_off(monkeypatch)

    def boom(*args):
        raise AssertionError("enrolled with TLS off")

    monkeypatch.setattr(curve, "ensure_enrolled_sync", boom)
    client = RPCSyncClient(HOST, _free_port(), default_timeout=0.1)
    try:
        with pytest.raises(TimeoutError):
            client.call("echo")  # nothing listens; plain connect, plain timeout
        assert client._socket is None
    finally:
        client.close()
