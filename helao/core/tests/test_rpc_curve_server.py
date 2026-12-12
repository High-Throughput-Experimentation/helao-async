"""CURVE server side of the ZMQ RPC layer (spec section 3, TLS phase 3)."""

import asyncio

import pytest
import zmq
import zmq.asyncio

from helao.core.rpc import RPCDispatcher, RPCRequest, curve
from helao.core.rpc.zmq_rpc import _REQ_ENCODER, _RESP_DECODER
from helao.core.tests.tls_fixtures import free_port


def test_allow_set_evicts_least_recently_used():
    allow = curve.AllowSet(cap=3)
    a, b, c, d = (ch * 40 for ch in (b"a", b"b", b"c", b"d"))
    for key in (a, b, c):
        allow.add(key)
    assert allow.callback("*", a)  # a is now the most recently used
    allow.add(d)
    assert not allow.callback("*", b)
    assert all(allow.callback("*", key) for key in (a, c, d))


def test_process_allow_set_holds_1024_keys():
    assert curve.ALLOW_MAX == 1024
    assert curve.ALLOWED.cap == 1024


@pytest.mark.parametrize("bad", ["short", "x" * 39 + '"', "é" * 40, 123, None])
def test_z85_key_rejects_non_keys(bad):
    with pytest.raises(ValueError):
        curve.z85_key(bad)


def test_z85_key_accepts_a_real_key():
    public, _ = zmq.curve_keypair()
    assert curve.z85_key(public.decode("ascii")) == public


async def _ask(port: int, server_pub: bytes, public: bytes, secret: bytes):
    """One echo request from a fresh CURVE DEALER; None when no reply in 1 s."""
    sock = zmq.asyncio.Context.instance().socket(zmq.DEALER)
    sock.setsockopt(zmq.LINGER, 0)
    sock.curve_serverkey = server_pub
    sock.curve_publickey = public
    sock.curve_secretkey = secret
    sock.connect(f"tcp://127.0.0.1:{port}")
    try:
        req = RPCRequest(id=1, method="echo", args={"x": 7})
        await sock.send(_REQ_ENCODER.encode(req))
        if not await sock.poll(1000):
            return None
        frames = await sock.recv_multipart()
        return _RESP_DECODER.decode(frames[-1]).result
    finally:
        sock.close(linger=0)


async def _curve_dispatcher():
    disp = RPCDispatcher("srv")
    disp.register("echo", lambda x=0: x)
    port = free_port()
    await disp.serve("127.0.0.1", port, curve=True)
    return disp, port


@pytest.mark.asyncio
async def test_curve_dispatcher_replies_only_to_enrolled_keys():
    disp, port = await _curve_dispatcher()
    try:
        assert disp._socket is not None
        assert disp._socket.getsockopt(zmq.CURVE_SERVER) == 1
        server_pub = disp.curve_public
        assert server_pub is not None and len(server_pub) == 40
        public, secret = zmq.curve_keypair()
        assert await _ask(port, server_pub, public, secret) is None
        curve.ALLOWED.add(public)
        assert await _ask(port, server_pub, public, secret) == 7
    finally:
        await disp.close()
    assert disp.curve_public is None


@pytest.mark.asyncio
async def test_curve_fails_closed_without_a_zap_handler():
    disp, port = await _curve_dispatcher()
    try:
        assert curve._AUTH is not None
        curve._AUTH.stop()  # no handler bound to inproc://zeromq.zap.01
        public, secret = zmq.curve_keypair()
        assert await _ask(port, disp.curve_public, public, secret) is None
    finally:
        await disp.close()


def test_authenticator_restarts_on_a_new_event_loop():
    async def once():
        disp, port = await _curve_dispatcher()
        try:
            public, secret = zmq.curve_keypair()
            curve.ALLOWED.add(public)
            assert disp.curve_public is not None
            return await _ask(port, disp.curve_public, public, secret)
        finally:
            await disp.close()

    assert asyncio.run(once()) == 7
    assert asyncio.run(once()) == 7  # a new loop needs a new ZAP handler


@pytest.mark.asyncio
async def test_plain_dispatcher_is_unchanged():
    disp = RPCDispatcher("srv")
    await disp.serve("127.0.0.1", free_port())
    try:
        assert disp._socket is not None
        assert disp._socket.getsockopt(zmq.CURVE_SERVER) == 0
        assert disp._socket.getsockopt(zmq.MECHANISM) == zmq.NULL
        assert disp.curve_public is None
    finally:
        await disp.close()
