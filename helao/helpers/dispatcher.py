"""Inter-server RPC/HTTP dispatch primitives.

Provides async and sync helpers for invoking action endpoints and private
admin endpoints on peer HELAO servers. Each helper tries a ZMQ RPC fast
path first and transparently falls back to HTTP if the peer's RPC
dispatcher is unreachable. Module-level caches keep one DEALER and one
REQ client per ``(host, port)`` peer and are torn down via
:func:`aclose_all_rpc_clients` and :func:`close_all_sync_rpc_clients`.
"""

__all__ = [
    "async_action_dispatcher",
    "async_private_dispatcher",
    "private_dispatcher",
    "aclose_all_rpc_clients",
    "close_all_sync_rpc_clients",
    "get_http_client",
    "get_sync_http_client",
]

import asyncio
import collections
import functools
import json
import threading
from uuid import uuid4

import httpx
import zmq

from helao.core.error import ErrorCodes
from helao.core.rpc import (
    RPCClient,
    RPCError,
    RPCHandlerError,
    RPCSyncClient,
    derive_rpc_port,
)
from helao.helpers import helao_logging as logging
from helao.helpers.tls import client_context, http_url, tls_enabled, tls_hint

from .premodels import Action

LOGGER = logging.make_logger(__file__) if logging.LOGGER is None else logging.LOGGER


# Below uvicorn's ``timeout_keep_alive`` (5 s). The pooled client drops an idle
# connection before the server can close it, so a POST is never written onto a
# socket the server is closing ("sent, outcome unknown", which an action
# dispatch never retries).
_KEEPALIVE_EXPIRY = 2.0


def _client_kwargs(timeout: httpx.Timeout) -> dict:
    """Keyword arguments shared by every inter-server httpx client.

    ``trust_env=False``: station servers talk to each other directly. httpx
    otherwise honours ``HTTP_PROXY``/``ALL_PROXY`` from the environment and
    would send a station's own-host calls through a proxy. httpx resolves
    host names with the OS resolver (``getaddrinfo``), so a station whose own
    name is not in DNS still reaches its servers; aiohttp switched to c-ares
    whenever ``aiodns`` was importable and broke exactly that on anec-03
    (2026-11-11).

    ``verify`` is the mTLS client context when TLS is on (lab CA as the only
    trust anchor, this host's certificate loaded), else httpx's default
    context, built once: httpx loads certifi for every new context (~4 ms).

    ``max_connections`` stays unlimited on purpose: actions hold their POSTs
    open, so a cap would hang the call that exceeds it.
    """
    return {
        "timeout": timeout,
        "trust_env": False,
        "verify": _ssl_context(),
        "limits": httpx.Limits(keepalive_expiry=_KEEPALIVE_EXPIRY),
    }


def _ssl_context():
    """``client_context()`` when TLS is on, else httpx's default context."""
    return client_context() or _default_ssl_context()


@functools.cache
def _default_ssl_context():
    return httpx.create_ssl_context()


def _json_body(payload) -> dict:
    """``content``/``headers`` for a JSON POST, encoded as aiohttp encoded it.

    httpx's own ``json=`` uses ``allow_nan=False`` and raises ``ValueError`` on
    a NaN or Inf before sending; the action and experiment payloads can carry
    them, and the servers (Starlette ``json.loads``) accept them.
    """
    return {
        "content": json.dumps(payload).encode(),
        "headers": {"Content-Type": "application/json"},
    }


def _connect_budget(timeout: float) -> httpx.Timeout:
    """Bounded connect, unbounded read/write/pool.

    No total timeout. A blocking action holds its POST open for the whole
    action -- an eche10 xy traverse to the reference position is 688399
    counts at 10000 counts/s, 69 s, against what used to be a 60 s total --
    and when the clock won, the dispatcher re-POSTed a *running* action. The
    server queued the duplicate behind the original and ran it, both records
    landed in the same action directory, and the second overwrote the first.
    Nothing on disk showed it. The connect budget stays bounded so an
    unreachable server still fails fast.
    """
    return httpx.Timeout(None, connect=timeout)


# ---------------------------------------------------------------------------
# Module-level RPC client cache shared by every async_private_dispatcher call.
#
# DEALER sockets are persistent and concurrent-safe (id-correlated futures
# inside RPCClient), so one cached client per peer is both cheaper than
# opening an HTTP client per call.
# Process-level cleanup is the OS's job; callers that want graceful shutdown
# (e.g. test harnesses) can invoke ``aclose_all_rpc_clients()``.
# ---------------------------------------------------------------------------

_RPC_CLIENTS: dict[tuple[str, int, bool], RPCClient] = {}
_RPC_CLIENTS_LOCK = asyncio.Lock()

# Sibling cache for the sync (``zmq.REQ``-backed) clients used by
# :func:`private_dispatcher`.  No async lock needed -- sync callers can't
# race on a single-threaded REQ socket the way async tasks can.
_SYNC_RPC_CLIENTS: dict[tuple[str, int], RPCSyncClient] = {}

# Short timeout for the RPC probe.  If the peer's dispatcher is up, replies
# arrive in <10 ms on localhost; if it's down, the DEALER socket happily
# queues messages without erroring, so a low timeout is the only way we
# learn to fall back.  Long-running calls should pass explicit timeout.
_RPC_PROBE_TIMEOUT = 3.0

#: Calls the ZMQ fast path did not carry, so they went over HTTP(S), counted by
#: dispatcher: "async_action", "async_private", "private". Process-wide and
#: never reset: read deltas. The TLS latency gate requires it to stay 0.
HTTP_FALLBACKS: collections.Counter[str] = collections.Counter()


# ---------------------------------------------------------------------------
# Pooled httpx clients (TLS spec section 3). One AsyncClient per (running event
# loop, timeout profile) and one sync Client per (thread, timeout profile), so
# a TCP + TLS handshake is paid once per peer and not once per call. Same code
# path with TLS off. Closed by aclose_all_rpc_clients /
# close_all_sync_rpc_clients. Callers must NOT ``async with`` / ``with`` the
# returned client: that closes the shared pool.
# ---------------------------------------------------------------------------

_HTTP_CLIENTS: dict[asyncio.AbstractEventLoop, dict[tuple, httpx.AsyncClient]] = {}
# ponytail: keyed on thread ident and never pruned; a dead thread's client is
# reused by the next thread that gets its ident (harmless, httpx.Client is
# thread-safe). Prune on thread exit if thread churn ever grows this.
_SYNC_HTTP_CLIENTS: dict[tuple[int, tuple], httpx.Client] = {}
_SYNC_HTTP_LOCK = threading.Lock()
# ponytail: pooled POSTs keep read=None (an action holds its POST open), so a
# peer host that dies without FIN/RST hangs the call until TCP gives up. Fine
# while a group lives on one host; add a read budget if groups span hosts.


def _timeout_key(timeout: httpx.Timeout) -> tuple:
    """``httpx.Timeout`` is unhashable; key on its four budgets."""
    return (timeout.connect, timeout.read, timeout.write, timeout.pool)


async def get_http_client(timeout: httpx.Timeout) -> httpx.AsyncClient:
    """Return the pooled async client for this event loop and ``timeout``.

    A client is bound to the loop that first used it, so each loop gets its
    own. Entries of loops that have since closed are dropped on the next miss.
    """
    loop = asyncio.get_running_loop()
    per_loop = _HTTP_CLIENTS.get(loop)
    if per_loop is None:
        # ponytail: clients of pruned loops are dropped, not closed (their loop
        # is gone, so they cannot be awaited); the GC reclaims the sockets.
        for lp in list(_HTTP_CLIENTS):
            if lp.is_closed():
                _HTTP_CLIENTS.pop(lp, None)
        per_loop = _HTTP_CLIENTS[loop] = {}
    key = _timeout_key(timeout)
    client = per_loop.get(key)
    if client is None or client.is_closed:
        client = per_loop[key] = httpx.AsyncClient(**_client_kwargs(timeout))
    return client


def get_sync_http_client(timeout: httpx.Timeout) -> httpx.Client:
    """Return the pooled sync client for this thread and ``timeout``."""
    key = (threading.get_ident(), _timeout_key(timeout))
    with _SYNC_HTTP_LOCK:
        client = _SYNC_HTTP_CLIENTS.get(key)
        if client is None or client.is_closed:
            client = _SYNC_HTTP_CLIENTS[key] = httpx.Client(**_client_kwargs(timeout))
    return client


def _query_safe(params: dict) -> dict:
    """Coerce a params dict into query values every HTTP path encodes the same way.

    Map ``bool`` -> ``"true"``/``"false"`` (FastAPI parses these back to
    ``bool``; the action envelope's ``action_params``, which carries the real
    typed value and wins in ``_build_action_from_kwargs``, is unaffected).
    Drop ``None``: httpx would send it as an empty string, which FastAPI
    rejects for a typed param, and the endpoint default / envelope supplies
    it. ``str``/``int``/``float`` pass through. Non-scalar values (list/dict)
    are left as-is: they belong in the action envelope body, not the query
    string. (Originally for aiohttp/yarl, which raised ``TypeError`` on a
    ``bool`` such as ``ANDOR/acquire``'s ``external_trigger``.)
    """
    safe: dict = {}
    for key, val in (params or {}).items():
        if isinstance(val, bool):
            safe[key] = "true" if val else "false"
        elif val is None:
            continue
        else:
            safe[key] = val
    return safe


async def _get_rpc_client(host: str, port: int, loopback: bool = False) -> RPCClient:
    """Return (or lazily create) the cached async RPC client for one peer.

    Args:
        host: Hostname or IP of the peer server.
        port: HTTP port; the matching RPC port is derived via
            :func:`derive_rpc_port`.
        loopback: The peer is a runner (plaintext 127.0.0.1 in TLS mode).

    Returns:
        The shared :class:`RPCClient` for ``(host, port, loopback)``.
    """
    # TLS off: loopback changes nothing, so keep one client per peer.
    key = (host, port, loopback and tls_enabled())
    client = _RPC_CLIENTS.get(key)
    if client is not None:
        return client
    async with _RPC_CLIENTS_LOCK:
        client = _RPC_CLIENTS.get(key)
        if client is None:
            client = RPCClient(
                host,
                derive_rpc_port(port),
                default_timeout=_RPC_PROBE_TIMEOUT,
                loopback=loopback,
            )
            _RPC_CLIENTS[key] = client
    return client


async def aclose_all_rpc_clients() -> None:
    """Close and discard every cached async RPC client and this loop's pooled
    httpx clients. Idempotent. Another loop's httpx clients cannot be awaited
    from here; they are dropped once their loop closes (get_http_client)."""
    clients = list(_RPC_CLIENTS.values())
    _RPC_CLIENTS.clear()
    for client in clients:
        try:
            await client.close()
        except Exception:
            LOGGER.exception("error closing module-cached RPC client")
    http_clients = list(_HTTP_CLIENTS.pop(asyncio.get_running_loop(), {}).values())
    for http_client in http_clients:
        try:
            await http_client.aclose()
        except Exception:
            LOGGER.exception("error closing pooled httpx client")


async def async_action_dispatcher(
    world_config_dict: dict,
    A: Action,
    params: dict = {},
    timeout: int = 60,
    retries: int = 5,
) -> tuple:
    """Dispatch an action to its action server, trying RPC then HTTP.

    Resolves the destination from ``world_config_dict['servers'][A.action_server.server_name]``,
    attempts a ZMQ RPC call to ``<server>/<action>``, and on a timeout, a
    transport error or an unregistered route retries over HTTP. A handler that
    ran and raised is *not* retried: it is returned as the same error an HTTP
    5xx gives. Both transports go through :class:`ActionAdmission` on the
    server, which answers a repeated ``action_uuid`` with the original's result
    instead of running it again.

    Args:
        world_config_dict: Loaded HELAO config dict containing the
            ``servers`` mapping.
        A: Action to dispatch; its ``action_server`` and ``action_name``
            select the destination endpoint.
        params: Extra query parameters merged into the RPC kwargs and the
            HTTP query string.
        timeout: **Connect** budget in seconds, not a total. An action's POST
            is held open for the whole action, which is unbounded by design,
            so there is no wall clock on the response; an unreachable server
            still fails inside this budget. Also caps the RPC fast path and
            sets the retry backoff.
        retries: Maximum connect retries. Only a failure that happened
            *before* the request reached the server is retried.

    Returns:
        ``(response, error_code)`` where ``response`` is the decoded JSON
        body (or ``None`` on failure) and ``error_code`` is an
        :class:`ErrorCodes` value.
    """
    actd = world_config_dict["servers"][A.action_server.server_name]
    act_addr = actd["host"]
    act_port = actd["port"]

    # --- ZMQ RPC fast-path ----------------------------------------------
    rpc_method = f"{A.action_server.server_name}/{A.action_name}"
    rpc_args: dict = {}
    rpc_args.update(params or {})
    rpc_args["action"] = A.as_dict()
    # One id per send, on both copies, so the server can tell this send's own
    # HTTP copy from the orchestrator's later resume of the same uuid.
    dispatch_id = str(uuid4())
    try:
        client = await _get_rpc_client(act_addr, act_port)
        # Pass params via `args=` (not `**rpc_args`) so an action param named
        # `timeout` (e.g. ANDOR/acquire) cannot collide with call()'s own
        # `timeout` kwarg ("got multiple values for keyword argument 'timeout'").
        result = await client.call(
            rpc_method,
            timeout=min(timeout, _RPC_PROBE_TIMEOUT),
            args=rpc_args,
            dispatch_id=dispatch_id,
        )
        return result, ErrorCodes.none
    except RPCHandlerError as e:
        # The handler ran and raised. Re-sending would run it twice.
        LOGGER.error(f"RPC {rpc_method} handler failed: {e}")
        return None, ErrorCodes.http
    except (RPCError, asyncio.TimeoutError, zmq.ZMQError, OSError) as e:
        LOGGER.debug(
            f"RPC {rpc_method} fast-path failed "
            f"({type(e).__name__}: {e}); falling back to HTTP"
        )
        HTTP_FALLBACKS["async_action"] += 1

    # --- HTTP fallback (legacy path with action-queuing middleware) ------
    url = http_url(
        act_addr, act_port, f"/{A.action_server.server_name}/{A.action_name}"
    )
    success = False
    retry_count = 0

    client_timeout = _connect_budget(timeout)  # see _connect_budget
    error_code = ErrorCodes.unspecified
    response = None

    # Pooled (TLS spec section 3): the TLS handshake is paid once per peer. A
    # connection the peer closed (restart) is dropped by the pool on checkout; an
    # idle one expires first (_KEEPALIVE_EXPIRY). Fetched before the loop so a
    # TlsConfigError raises before anything is sent, not into the "sent,
    # outcome unknown" arm below.
    session = await get_http_client(client_timeout)
    while not success and retry_count < retries:
        try:
            body = _json_body({"action": A.as_dict()})
            body["headers"]["X-Helao-Dispatch-Id"] = dispatch_id
            with tls_hint(act_addr, act_port):
                resp = await session.post(url, params=_query_safe(params), **body)
            if resp.status_code != 200:
                # Status BEFORE body: an unhandled endpoint exception
                # comes back as text/plain, and decoding it as JSON first
                # loses the server's own error message and misreports a
                # 500 as a transport failure.
                error_code = ErrorCodes.http
                response = None
                detail = resp.text[:500]
                LOGGER.error(
                    f"{A.action_server.server_name}/{A.action_name} POST request "
                    f"returned status {resp.status_code}: '{detail}', error={error_code}"
                )
                success = False
                # Terminal, not retried. The server answered, so it saw
                # the request: a 404 or a 422 fails identically five
                # times, and a 500 may have raised *after* the action
                # session opened. The caller pauses the orch on a
                # non-none error code, which is the right response to
                # both.
                break
            else:
                response = resp.json()
                error_code = ErrorCodes.none
                success = True
        except (httpx.ConnectError, httpx.ConnectTimeout):
            # Connect-phase only: the request never reached the server, so
            # re-sending it cannot duplicate an action.
            retry_count += 1
            retry_wait = retry_count * timeout / 2
            LOGGER.warning(
                f"{A.action_server.server_name}/{A.action_name} could not be reached, sleeping for {retry_wait} seconds before retrying...",
                exc_info=True,
            )
            await asyncio.sleep(retry_wait)
            response = None
        except Exception:
            # Anything else happened with the request already in flight. An
            # action POST is not idempotent -- the action may be running right
            # now -- so this is reported, never re-sent.
            # Not ErrorCodes.http: that means the server answered with a
            # failure (the action is over). Here the outcome is unknown, and
            # the orchestrator must keep waiting for the action's own status.
            error_code = ErrorCodes.unspecified
            LOGGER.error(
                f"{A.action_server.server_name}/{A.action_name} failed after the request was sent; "
                "not retrying, the action may be running",
                exc_info=True,
            )
            response = None
            break
    if not success:
        LOGGER.error(
            f"{A.action_server.server_name}/{A.action_name} async_action_dispatcher could not decide response: '{response}')",
            exc_info=True,
        )

    await asyncio.sleep(0)
    return response, error_code


async def async_private_dispatcher(
    server_key: str,
    host: str,
    port: int,
    private_action: str,
    params_dict: dict = {},
    json_dict: dict = {},
    timeout: int = 60,
    retries: int = 5,
    loopback_rpc: bool = False,
    quiet: bool = False,
) -> tuple:
    """Call a private (non-action) endpoint on a peer server with RPC-then-HTTP fallback.

    The ZMQ RPC fast path is used when the peer's :class:`HelaoFastAPI`
    has an RPC dispatcher bound on ``derive_rpc_port(port)``; otherwise
    or on any RPC error the call is retried over HTTP. ``params_dict``
    and ``json_dict`` are merged into a single kwargs map for the RPC
    handler; the HTTP path sends them as query string and JSON body
    respectively.

    Args:
        server_key: Logging identifier for the destination server.
        host: Hostname or IP of the destination.
        port: HTTP port of the destination (the RPC port is derived from it).
        private_action: Endpoint path (without leading slash).
        params_dict: Query-parameter dict for the HTTP path / kwargs for RPC.
        json_dict: JSON body for the HTTP path / kwargs for RPC.
        timeout: Per-request timeout in seconds.
        retries: Maximum HTTP retry attempts before giving up.
        loopback_rpc: The peer is a runner: in TLS mode its RPC is plaintext
            on 127.0.0.1 and is never enrolled with.
        quiet: Log failures at DEBUG without a traceback, for pollers that
            report state changes themselves. Default logging is unchanged.

    Returns:
        ``(response, error_code)`` mirroring :func:`async_action_dispatcher`.
    """
    _err = LOGGER.debug if quiet else LOGGER.error
    _warn = LOGGER.debug if quiet else LOGGER.warning

    # --- ZMQ RPC fast-path ----------------------------------------------
    # Merge HTTP-style query params + body dict into one kwargs map for the
    # remote handler.  FastAPI normally splits these apart; the RPC
    # dispatcher's _coerce_args matches by parameter name and rehydrates
    # pydantic models, so a simple merge is sufficient.
    rpc_args: dict = {}
    rpc_args.update(params_dict or {})
    rpc_args.update(json_dict or {})
    try:
        client = await _get_rpc_client(host, port, loopback_rpc)
        # `args=` (not `**rpc_args`) so a merged param/body key named `timeout`
        # cannot collide with call()'s own `timeout` kwarg.
        result = await client.call(
            private_action,
            timeout=min(timeout, _RPC_PROBE_TIMEOUT),
            args=rpc_args,
        )
        return result, ErrorCodes.none
    except RPCHandlerError as e:
        # The handler ran and raised. Re-sending would run it twice.
        _err(f"RPC {server_key}/{private_action} handler failed: {e}")
        return None, ErrorCodes.http
    except (RPCError, asyncio.TimeoutError, zmq.ZMQError, OSError) as e:
        LOGGER.debug(
            f"RPC {server_key}/{private_action} fast-path failed "
            f"({type(e).__name__}: {e}); falling back to HTTP"
        )
        HTTP_FALLBACKS["async_private"] += 1

    # --- HTTP fallback (legacy path) ------------------------------------
    url = http_url(host, port, f"/{private_action}")
    success = False
    retry_count = 0

    client_timeout = _connect_budget(timeout)  # see _connect_budget
    error_code = ErrorCodes.unspecified
    response = None

    # Pooled; before the loop so a TlsConfigError raises before any send.
    session = await get_http_client(client_timeout)
    while not success and retry_count < retries:
        try:
            with tls_hint(host, port):
                resp = await session.post(
                    url, params=_query_safe(params_dict), **_json_body(json_dict)
                )
            if resp.status_code != 200:
                # Status BEFORE body. FastAPI returns an unhandled
                # endpoint exception as text/plain, so decoding first
                # failed and the 500 arrived at the generic except arm as
                # if it were transport noise -- logged as a traceback with
                # a 30 s retry sleep, with the server's actual error
                # message thrown away.
                error_code = ErrorCodes.http
                response = None
                detail = resp.text[:500]
                _err(
                    f"{server_key}/{private_action} POST request returned "
                    f"status {resp.status_code}: '{detail}'"
                )
                success = False
                # Counted, like the exception branch below. A non-200 is
                # not transport noise that will pass on its own -- without
                # this the loop condition never changes and the call spins
                # forever on a 404 or a 422.
                retry_count += 1
                if retry_count < retries:
                    await asyncio.sleep(retry_count * timeout / 2)
            else:
                response = resp.json()
                error_code = ErrorCodes.none
                success = True
        except Exception:
            retry_count += 1
            retry_wait = retry_count * timeout / 2
            _warn(
                f"{server_key}/{private_action} POST request encountered an error, sleeping for {retry_wait} seconds before retrying...",
                exc_info=not quiet,
            )
            await asyncio.sleep(retry_wait)
            response = None
    if not success:
        _err(
            f"{server_key}/{private_action} async_private_dispatcher could not decide response: '{response}')",
            exc_info=not quiet,
        )
    await asyncio.sleep(0)
    return response, error_code


def _get_sync_rpc_client(host: str, port: int) -> RPCSyncClient:
    """Return (or lazily create) the cached sync RPC client for one peer.

    Args:
        host: Hostname or IP of the peer server.
        port: HTTP port; the matching RPC port is derived via
            :func:`derive_rpc_port`.

    Returns:
        The shared :class:`RPCSyncClient` for ``(host, port)``.
    """
    key = (host, port)
    client = _SYNC_RPC_CLIENTS.get(key)
    if client is None:
        client = RPCSyncClient(
            host, derive_rpc_port(port), default_timeout=_RPC_PROBE_TIMEOUT
        )
        _SYNC_RPC_CLIENTS[key] = client
    return client


def close_all_sync_rpc_clients() -> None:
    """Close and discard every cached sync RPC client and every pooled sync
    httpx client (all threads). Idempotent."""
    clients = list(_SYNC_RPC_CLIENTS.values())
    _SYNC_RPC_CLIENTS.clear()
    for client in clients:
        try:
            client.close()
        except Exception:
            LOGGER.exception("error closing module-cached sync RPC client")
    with _SYNC_HTTP_LOCK:
        http_clients = list(_SYNC_HTTP_CLIENTS.values())
        _SYNC_HTTP_CLIENTS.clear()
    for http_client in http_clients:
        try:
            http_client.close()
        except Exception:
            LOGGER.exception("error closing pooled sync httpx client")


def private_dispatcher(
    server_key: str,
    server_host: str,
    server_port: int,
    private_action: str,
    params_dict: dict = {},
    json_dict: dict = {},
    timeout: int = 180,
) -> tuple:
    """Synchronous variant of :func:`async_private_dispatcher`.

    Tries a synchronous ZMQ REQ-socket RPC call first and falls back to
    blocking :mod:`httpx` HTTP if the RPC call fails.

    Args:
        server_key: Logging identifier for the destination server.
        server_host: Hostname or IP of the destination.
        server_port: HTTP port of the destination.
        private_action: Endpoint path (without leading slash).
        params_dict: Query-parameter dict.
        json_dict: JSON body dict.
        timeout: Request timeout in seconds.

    Returns:
        ``(response, error_code)``. ``response`` is the decoded JSON body
        (or ``None`` if decoding failed); ``error_code`` is an
        :class:`ErrorCodes` value.
    """
    # --- ZMQ RPC fast-path ----------------------------------------------
    rpc_args: dict = {}
    rpc_args.update(params_dict or {})
    rpc_args.update(json_dict or {})
    try:
        client = _get_sync_rpc_client(server_host, server_port)
        # `args=` (not `**rpc_args`) so a merged param/body key named `timeout`
        # cannot collide with call()'s own `timeout` kwarg.
        result = client.call(
            private_action,
            timeout=min(timeout, _RPC_PROBE_TIMEOUT),
            args=rpc_args,
        )
        return result, ErrorCodes.none
    except RPCHandlerError as e:
        # The handler ran and raised. Re-sending would run it twice.
        LOGGER.error(f"RPC {server_key}/{private_action} handler failed: {e}")
        return None, ErrorCodes.http
    except (RPCError, TimeoutError, zmq.ZMQError, OSError) as e:
        LOGGER.debug(
            f"RPC {server_key}/{private_action} sync fast-path failed "
            f"({type(e).__name__}: {e}); falling back to HTTP"
        )
        HTTP_FALLBACKS["private"] += 1

    # --- HTTP fallback (legacy path) ------------------------------------
    url = http_url(server_host, server_port, f"/{private_action}")

    # requests' ``timeout=`` bounded connect and each read; httpx's scalar
    # Timeout does the same (plus write/pool). A connection failure still
    # raises to the caller, as it did before (requests).
    session = get_sync_http_client(httpx.Timeout(timeout))  # pooled per thread
    with tls_hint(server_host, server_port):
        resp = session.post(
            url,
            params=_query_safe(params_dict),
            json=json_dict,
        )
    error_code = ErrorCodes.http
    try:
        response = resp.json()
        if resp.status_code == 200:
            error_code = ErrorCodes.none
        else:
            LOGGER.error(
                f"{server_key}/{private_action} POST request returned status {resp.status_code}: '{response}')"
            )
    except Exception:
        LOGGER.error(
            f"{server_key}/{private_action} async_private_dispatcher could not decide response: '{resp}')",
            exc_info=True,
        )
        response = None
    return response, error_code


async def check_endpoint(url: str) -> int:
    """Send a HEAD request to ``url`` and return its HTTP status code.

    Args:
        url: Absolute URL of the endpoint to probe.

    Returns:
        The HTTP status code returned by the server.
    """
    # aiohttp's defaults (300 s total, 30 s connect). httpx's own 5 s default
    # would fail a dispatch whenever a busy server answered slowly.
    timeout = httpx.Timeout(300, connect=30)
    session = await get_http_client(timeout)  # pooled
    target = httpx.URL(url)
    with tls_hint(
        target.host, target.port or (443 if target.scheme == "https" else 80)
    ):
        resp = await session.head(url)
    return resp.status_code


async def endpoints_available(req_list: list) -> tuple:
    """Probe a list of endpoint URLs and report which are unreachable.

    Each URL is HEAD-requested via :func:`check_endpoint`; the HTTP status
    is classified into ``success``, ``client error``, ``server error``,
    ``no success``, ``could not connect``, or ``timeout``.

    Args:
        req_list: Endpoint URLs to probe.

    Returns:
        ``(all_available, unavailable)``. ``all_available`` is ``True`` when
        every URL returned a 2xx status. ``unavailable`` is a list of
        ``(url, [state])`` pairs for the URLs that failed; empty when all
        succeeded.
    """
    responses = []
    states = []
    for req in req_list:
        isavail = False
        try:
            status = await check_endpoint(req)
            cent = status // 100
            if cent == 2:
                isavail = True
                states.append("success")
            elif cent == 4:
                states.append("client error")
            elif cent == 5:
                states.append("server error")
            else:
                states.append("no success")
        except (httpx.ConnectError, httpx.ConnectTimeout):
            states.append("could not connect")
        except httpx.TimeoutException:
            states.append("timeout")
        except httpx.TransportError:
            # Dropped mid-request (e.g. RemoteProtocolError), which aiohttp
            # reported as a connection error too.
            states.append("could not connect")
        responses.append(isavail)
    if not all(responses):
        badinds = [i for i, v in enumerate(responses) if not v]
        unavailable = [(req_list[i], [states[i]]) for i in badinds]
        LOGGER.info(
            f"Cannot dispatch actions because the following endpoints are unavailable: {unavailable}"
        )
        return False, unavailable
    else:
        return True, []
