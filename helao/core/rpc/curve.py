"""CURVE keys for the ZMQ RPC layer when TLS is on (spec section 3).

Server side: an :class:`~helao.core.rpc.zmq_rpc.RPCDispatcher` serving with
``curve=True`` makes an in-memory keypair, and one ZAP authenticator per
process admits only the client keys in :data:`ALLOWED`, which the mTLS-only
``POST /_rpc_enroll`` route fills.

Client side: one process-wide keypair, a ``(host, rpc_port) -> server_pub``
cache filled by enrollment over the pooled HTTPS clients, and
:func:`rpc_connect`, the one place an RPC client socket connects.

With TLS off only :func:`rpc_connect`'s plain connect runs.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from typing import Optional

import zmq
from zmq.auth.asyncio import AsyncioAuthenticator
from zmq.utils import z85

from helao.helpers import helao_logging as logging

# Resolved on first use (see _log): importing this module must not log or open a sink.
LOGGER = None


def _log():
    return LOGGER or logging.LOGGER or logging.make_logger(__file__)


#: FastAPI route that trades a client public key for the server's.
ENROLL_PATH = "/_rpc_enroll"
#: Enrolled client keys kept per process; the least recently used goes first.
ALLOW_MAX = 1024

_Z85 = frozenset(z85.Z85CHARS)


def z85_key(text: object) -> bytes:
    """Return ``text`` as a 40-character Z85 CURVE key.

    Raises:
        ValueError: ``text`` is not a str of 40 Z85 characters.
    """
    if not isinstance(text, str):
        raise ValueError("a CURVE key must be a string")
    key = text.encode("ascii")  # UnicodeEncodeError is a ValueError
    if len(key) != 40 or not set(key) <= _Z85:
        raise ValueError("not a 40-character Z85 CURVE key")
    return key


# ---------------------------------------------------------------------------
# Server side
# ---------------------------------------------------------------------------


class AllowSet:
    """Enrolled client keys (Z85 bytes), capped, least recently used evicted.

    Doubles as the ZAP credentials provider: pyzmq calls :meth:`callback`.
    Only the event loop thread touches it (the asyncio authenticator and the
    enrollment route both run there), so it needs no lock.
    """

    def __init__(self, cap: int = ALLOW_MAX) -> None:
        self.cap = cap
        self._keys: OrderedDict[bytes, None] = OrderedDict()

    def add(self, key: bytes) -> None:
        """Admit ``key``; evict the least recently used beyond ``cap``."""
        self._keys[key] = None
        self._keys.move_to_end(key)
        while len(self._keys) > self.cap:
            self._keys.popitem(last=False)

    def callback(self, domain: str, key: bytes) -> bool:
        """ZAP hook: admit ``key`` if enrolled; a hit counts as a use."""
        if key not in self._keys:
            return False
        self._keys.move_to_end(key)
        return True


#: Every CURVE dispatcher in the process shares this (ZAP is per context).
ALLOWED = AllowSet()

#: ZAP domain set on every CURVE server socket (see ``RPCDispatcher.serve``).
ZAP_DOMAIN = "helao"

_AUTH: Optional[AsyncioAuthenticator] = None
_AUTH_LOOP: Optional[asyncio.AbstractEventLoop] = None


def start_authenticator(ctx: zmq.Context) -> None:
    """Run one ZAP authenticator for ``ctx`` on the running loop (idempotent).

    ZAP binds ``inproc://zeromq.zap.01`` once per context, so all CURVE
    dispatchers in the process share it and :data:`ALLOWED`. Its task lives
    on one event loop; a new loop (each pytest-asyncio test) gets a new one,
    after the old one's inproc endpoint is freed.
    """
    global _AUTH, _AUTH_LOOP
    loop = asyncio.get_running_loop()
    if _AUTH is not None and _AUTH_LOOP is loop:
        return
    if _AUTH is not None:
        old, _AUTH = _AUTH, None
        try:
            old.stop()
        except RuntimeError:  # its loop is closed; free the inproc endpoint
            if old.zap_socket is not None:
                old.zap_socket.close()
    auth = AsyncioAuthenticator(ctx)
    auth.configure_curve_callback(ZAP_DOMAIN, credentials_provider=ALLOWED)
    auth.start()
    _AUTH, _AUTH_LOOP = auth, loop
    _log().debug("RPC ZAP authenticator started")
