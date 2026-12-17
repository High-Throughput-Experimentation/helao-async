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
from time import monotonic
from typing import Optional

import httpx
import zmq
from zmq.auth.asyncio import AsyncioAuthenticator
from zmq.utils import z85

from helao.helpers import helao_logging as logging
from helao.helpers.tls import http_url, tls_enabled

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
        # close() frees the inproc endpoint later, on libzmq's reaper thread,
        # so the new bind below could hit EADDRINUSE; unbind frees it now
        if old.zap_socket is not None and not old.zap_socket.closed:
            try:
                old.zap_socket.unbind("inproc://zeromq.zap.01")
            except zmq.ZMQError:
                pass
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


# ---------------------------------------------------------------------------
# Client side
# ---------------------------------------------------------------------------

#: Connect/read budget for one enrollment POST (the RPC probe's 3 s).
ENROLL_TIMEOUT = httpx.Timeout(3.0)
#: After a failed enrollment, calls to that peer skip RPC (straight to the
#: HTTPS fallback, no enrollment round trip) for this many seconds.
ENROLL_RETRY_S = 60.0

_CLIENT_KEYS: Optional[tuple[bytes, bytes]] = None
#: ``(host, rpc_port) -> server_pub`` (Z85), filled by enrollment.
_SERVER_KEYS: dict[tuple[str, int], bytes] = {}
#: Peers whose failure was logged; cleared by their next success.
_ENROLL_LOGGED: set[tuple[str, int]] = set()
#: ``(host, rpc_port) -> monotonic()`` deadline before enrollment is retried.
_ENROLL_BACKOFF: dict[tuple[str, int], float] = {}
#: What a failed enrollment can raise. ssl errors are OSError.
_ENROLL_ERRORS = (httpx.HTTPError, OSError, KeyError, TypeError, ValueError)


class EnrollError(OSError):
    """Enrollment over mTLS failed; the dispatcher falls back to HTTPS."""


def client_keypair() -> tuple[bytes, bytes]:
    """Return this process's ``(public, secret)`` CURVE keys (Z85), made once."""
    global _CLIENT_KEYS
    if _CLIENT_KEYS is None:
        _CLIENT_KEYS = zmq.curve_keypair()
    return _CLIENT_KEYS


def _enroll_url(host: str, port: int) -> str:
    """The enrollment URL on the HTTP port paired with RPC ``port``."""
    from helao.core.rpc.zmq_rpc import RPC_PORT_OFFSET  # zmq_rpc imports us

    return http_url(host, port - RPC_PORT_OFFSET, ENROLL_PATH)


def _enroll_body() -> dict:
    return {"client_pub": client_keypair()[0].decode("ascii")}


def _store(host: str, port: int, resp: httpx.Response) -> bytes:
    """Validate an enrollment reply and cache its server key."""
    resp.raise_for_status()
    key = z85_key(resp.json()["server_pub"])
    _SERVER_KEYS[(host, port)] = key
    _ENROLL_LOGGED.discard((host, port))
    _ENROLL_BACKOFF.pop((host, port), None)
    return key


def _failed(host: str, port: int, exc: BaseException) -> EnrollError:
    """Open the peer's retry window, log the first failure (spec 5), wrap it."""
    _ENROLL_BACKOFF[(host, port)] = monotonic() + ENROLL_RETRY_S
    if (host, port) not in _ENROLL_LOGGED:
        _ENROLL_LOGGED.add((host, port))
        _log().warning(
            f"RPC enrollment with {host}:{port} failed "
            f"({type(exc).__name__}: {exc}); calls use HTTPS until it succeeds"
        )
    return EnrollError(f"RPC enrollment with {host}:{port} failed: {exc}")


def _check_backoff(host: str, port: int) -> None:
    """Fail fast, with no I/O, while the peer's last failure is recent."""
    until = _ENROLL_BACKOFF.get((host, port))
    if until is not None and monotonic() < until:
        raise EnrollError(f"RPC enrollment with {host}:{port} failed recently")


async def ensure_enrolled(host: str, port: int) -> bytes:
    """Return the server key for RPC ``host:port``, enrolling on a cache miss.

    Raises:
        EnrollError: The HTTPS enrollment failed (logged once per peer), or
            failed less than ``ENROLL_RETRY_S`` ago (raised with no I/O).
    """
    key = _SERVER_KEYS.get((host, port))
    if key is not None:
        return key
    _check_backoff(host, port)
    from helao.helpers.dispatcher import get_http_client  # imports helao.core.rpc

    try:
        client = await get_http_client(ENROLL_TIMEOUT)
        resp = await client.post(_enroll_url(host, port), json=_enroll_body())
        return _store(host, port, resp)
    except _ENROLL_ERRORS as exc:
        raise _failed(host, port, exc) from exc


def ensure_enrolled_sync(host: str, port: int) -> bytes:
    """Blocking :func:`ensure_enrolled`, on this thread's pooled sync client.

    Raises:
        EnrollError: The HTTPS enrollment failed (logged once per peer), or
            failed less than ``ENROLL_RETRY_S`` ago (raised with no I/O).
    """
    key = _SERVER_KEYS.get((host, port))
    if key is not None:
        return key
    _check_backoff(host, port)
    from helao.helpers.dispatcher import get_sync_http_client

    try:
        client = get_sync_http_client(ENROLL_TIMEOUT)
        resp = client.post(_enroll_url(host, port), json=_enroll_body())
        return _store(host, port, resp)
    except _ENROLL_ERRORS as exc:
        raise _failed(host, port, exc) from exc


def enroll_self(host: str, port: int, server_pub: bytes) -> None:
    """Enroll this process with its own CURVE dispatcher at ``host:port``.

    A server that dispatches to itself (an orchestrator's own actions) would
    otherwise enroll over its own HTTPS port, which is not serving yet when
    the first self-call comes at startup: that failed, logged a warning and
    sent the next minute of self-calls over HTTPS.
    """
    ALLOWED.add(client_keypair()[0])
    _SERVER_KEYS[(host, port)] = server_pub
    _ENROLL_LOGGED.discard((host, port))
    _ENROLL_BACKOFF.pop((host, port), None)


def forget_server_key(host: str, port: int) -> None:
    """Drop the cached server key so the next connect enrolls again."""
    _SERVER_KEYS.pop((host, port), None)


def rpc_connect(
    sock: zmq.Socket, host: str, port: int, *, loopback: bool = False
) -> None:
    """Connect an RPC client socket to ``host:port`` (the RPC port).

    TLS off: the plain connect, as before (``loopback`` changes nothing).
    TLS on: CURVE with this process's keypair and the enrolled server key, so
    enroll first. ``loopback=True`` marks a runner target: runners have no
    HTTPS server to enroll through, so in TLS mode they serve plain RPC on
    127.0.0.1 only, and the connect goes there, plaintext, never off-host
    whatever ``host`` says.

    Raises:
        EnrollError: TLS is on, ``loopback`` is False, and ``host:port`` is
            not enrolled.
    """
    if tls_enabled():
        if loopback:
            host = "127.0.0.1"
        else:
            server_pub = _SERVER_KEYS.get((host, port))
            if server_pub is None:
                raise EnrollError(f"RPC peer {host}:{port} is not enrolled")
            public, secret = client_keypair()
            sock.curve_serverkey = server_pub
            sock.curve_publickey = public
            sock.curve_secretkey = secret
    sock.connect(f"tcp://{host}:{port}")
