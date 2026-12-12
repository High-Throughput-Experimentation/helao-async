"""ZeroMQ + msgspec RPC layer that runs alongside FastAPI on each HELAO server.

Each ``HelaoFastAPI`` app (``ActionHost`` / ``OrchHost``) binds a ``zmq.ROUTER`` socket on
``http_port + RPC_PORT_OFFSET`` at startup. Every FastAPI POST route on the
app is auto-mirrored into the dispatcher under the route's path (sans leading
slash) so callers can reach the same handler over either HTTP or a ``DEALER``
socket.

The wire format is msgspec.msgpack with fixed ``RPCRequest`` / ``RPCResponse``
envelopes. Dict args are coerced to the handler's declared pydantic model
type via :func:`_coerce_args` so FastAPI-style signatures
(``model: SomeModel = Body(...)``) work unchanged.

With TLS on, host servers serve CURVE and clients enroll over mTLS before
they connect; see :mod:`helao.core.rpc.curve`.
"""

from __future__ import annotations

import asyncio
import inspect
import itertools
import pathlib
from collections.abc import Awaitable, Callable
from typing import Any, Optional

import msgspec
import numpy as np
import zmq
import zmq.asyncio
from pydantic import BaseModel

from helao.core.rpc import curve as rpc_curve
from helao.helpers import helao_logging as logging
from helao.helpers.tls import tls_enabled

LOGGER = logging.make_logger(__file__) if logging.LOGGER is None else logging.LOGGER

#: Added to a server's HTTP port to obtain its RPC port.
RPC_PORT_OFFSET = 10000


def derive_rpc_port(http_port: int) -> int:
    """Return the RPC port paired with ``http_port`` (offset by ``RPC_PORT_OFFSET``)."""
    return http_port + RPC_PORT_OFFSET


# ---------------------------------------------------------------------------
# Wire envelope
# ---------------------------------------------------------------------------


class RPCRequest(msgspec.Struct, omit_defaults=True):
    """Wire envelope for one RPC call: ``id``, ``method`` path, and kwargs dict."""

    id: int
    method: str
    args: dict[str, Any] = {}
    #: Identifies one dispatch across its RPC and HTTP copies (see
    #: ``async_action_dispatcher``). Absent from clients that predate it.
    dispatch_id: Optional[str] = None


class RPCResponse(msgspec.Struct, omit_defaults=True):
    """Wire envelope for an RPC reply, correlated to a request by ``id``."""

    id: int
    ok: bool
    result: Any = None
    error: str = ""
    #: True when a registered method was found and failed on the server (it
    #: may have run). Absent from an unknown-method or decode failure, and from
    #: replies by servers that predate the flag.
    handler_error: bool = False


class RPCError(RuntimeError):
    """Raised on the client side when the server replied with ``ok=False``."""


class RPCHandlerError(RPCError):
    """The server found the method and it failed; re-sending may repeat it."""


def _msgpack_enc_hook(obj: Any) -> Any:
    """Unwrap subclasses of native types and NumPy scalars to plain Python.

    msgspec matches types exactly, so subclasses of float/int/str/dict/list
    (notably ruamel.yaml's ``ScalarFloat`` / ``ScalarInt`` / ``CommentedMap``
    etc.) and NumPy scalar/array values trip the encoder. This hook unwraps
    them to the closest native primitive (or a list for arrays).

    Raises:
        NotImplementedError: For any other unsupported type.
    """
    if isinstance(obj, pathlib.PurePath):
        return str(obj)
    # ndarray.tolist() also recursively unwraps nested numpy scalars.
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, np.generic):
        return obj.item()
    # ruamel.yaml scalar wrappers (and any other builtin subclass).
    # Order matters: bool before int (bool is an int subclass); numpy
    # checks above already ran, so these only catch pure-Python subclasses.
    if isinstance(obj, bool):
        return bool(obj)
    if isinstance(obj, int):
        return int(obj)
    if isinstance(obj, float):
        return float(obj)
    if isinstance(obj, str):
        return str(obj)
    if isinstance(obj, dict):
        return dict(obj)
    if isinstance(obj, (list, tuple, set, frozenset)):
        return list(obj)
    if isinstance(obj, bytes):
        return bytes(obj)
    # Pydantic models (Action/Experiment/SequenceModel/etc.) returned by a
    # handler -- dump to a JSON-safe dict; the encoder recurses through it.
    if isinstance(obj, BaseModel):
        return obj.model_dump(mode="json")
    raise NotImplementedError(
        f"Objects of type {type(obj).__name__} are not msgpack-serializable"
    )


_REQ_DECODER = msgspec.msgpack.Decoder(RPCRequest)
_REQ_ENCODER = msgspec.msgpack.Encoder(enc_hook=_msgpack_enc_hook)
_RESP_DECODER = msgspec.msgpack.Decoder(RPCResponse)
_RESP_ENCODER = msgspec.msgpack.Encoder(enc_hook=_msgpack_enc_hook)


# ---------------------------------------------------------------------------
# Argument coercion
# ---------------------------------------------------------------------------


def _rehydrate(ann: Any, val: Any) -> Any:
    """Turn a msgpack-decoded value back into what ``ann`` declares.

    FastAPI validates request parameters into their declared types; the RPC
    fast path receives plain msgpack values and has to do the same, or the
    handler sees a ``dict`` where it expects a model and a ``str`` where it
    expects an enum. Each gap below raised inside a handler on every RPC call,
    and each was hidden because the dispatcher then fell back to HTTP, where
    FastAPI did the conversion -- a fast path that always fails is a slow path
    with a traceback:

    * ``Optional[Model]`` -- SAMPLE's ``new_ref_samples(action: Optional[Action])``
      raised ``'dict' object has no attribute 'action_uuid'`` on every PAL call.
    * ``list[Model]`` -- the orchestrator's ``prepend_sequences(sequences:
      list[Sequence])`` got a list of dicts. The legacy route coerced these
      itself with ``model_validate``; the native port did not.
    * ``Enum`` -- MOTOR's ``move_axis(units: Units)`` got ``"mm"`` and raised on
      ``units.value`` on every panel move.

    An enum value that is not a member raises ``ValueError``, deliberately. That
    fails the RPC call, the dispatcher falls back to HTTP, and FastAPI answers
    422 -- so the fast path stops being a way around validation. ``move_axis``'s
    ``units`` is the case that matters: its docstring relies on a 422 to stop a
    misspelt ``"count"`` running as millimetres.

    Only unambiguous shapes are converted: one model or enum, optionally wrapped
    in ``Optional`` and/or ``list``. A union of several models stays raw -- the
    sample unions are the live case, and their endpoints coerce explicitly with
    ``object_to_sample``; guessing here would pick a type for them.
    """
    import enum
    import types
    import typing

    if val is None:
        return None
    origin = typing.get_origin(ann)
    if origin in (typing.Union, types.UnionType):
        members = [a for a in typing.get_args(ann) if a is not type(None)]
        if len(members) != 1:
            return val
        return _rehydrate(members[0], val)
    if origin is list:
        (item,) = typing.get_args(ann) or (Any,)
        if isinstance(val, list):
            return [_rehydrate(item, v) for v in val]
        return val
    if isinstance(ann, type):
        if issubclass(ann, BaseModel) and isinstance(val, dict):
            return ann(**val)
        if issubclass(ann, enum.Enum) and not isinstance(val, ann):
            return ann(val)
    return val


def _coerce_args(fn: Callable, args: dict[str, Any]) -> dict[str, Any]:
    """Bind a flat caller-supplied args dict to ``fn``'s declared parameters.

    Handles three FastAPI-style patterns:

    1. ``Body(embed=True)`` / query params -- keys line up with parameter
       names and pydantic models are rehydrated from dicts.
    2. ``Body()`` with a single ``dict`` or ``BaseModel`` parameter -- the
       caller's full ``args`` is wrapped as that parameter's value.
    3. ``Body({})`` / ``Body([])`` sentinel defaults on still-unfilled
       parameters are replaced with their wrapped empty container so the
       handler sees ``{}`` / ``[]`` instead of a FastAPI ``Body`` instance.

    Args:
        fn: Target handler.
        args: Flat dict of args supplied by the RPC caller.

    Returns:
        kwargs dict suitable for ``fn(**kwargs)``.
    """
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return args

    params = sig.parameters
    remaining = dict(args)
    out: dict[str, Any] = {}

    # Resolve annotations once, for both passes. A module using
    # ``from __future__ import annotations`` (PEP 563) stores them as
    # *strings*, which no isinstance/issubclass check can match. Falls back to
    # the raw annotations on any resolution error (keeps old behaviour intact).
    try:
        hints = inspect.get_annotations(fn, eval_str=True)
    except Exception:
        try:
            import typing

            hints = typing.get_type_hints(fn)
        except Exception:
            hints = {n: p.annotation for n, p in params.items()}

    # Pass 1: name-by-name pickup (covers Body(embed=True) and query params).
    for name, param in params.items():
        if name not in remaining:
            continue
        val = remaining.pop(name)
        out[name] = _rehydrate(hints.get(name, param.annotation), val)

    # Pass 2: leftover args + an unfilled dict/BaseModel param -> wrap.
    # Handles the "body IS the dict" pattern (e.g. update_global_params).
    #
    # ``hints`` (resolved above) makes ``ann is dict`` work for string
    # annotations too.
    if remaining:
        for name, param in params.items():
            if name in out:
                continue
            ann = hints.get(name, param.annotation)
            is_dict = ann is dict
            is_model = (
                isinstance(ann, type) and not is_dict and issubclass(ann, BaseModel)
            )
            if is_dict:
                out[name] = remaining
                remaining = {}
                break
            if is_model:
                out[name] = ann(**remaining)
                remaining = {}
                break
        # Anything still left over is dropped (mirrors FastAPI ignoring
        # unknown body keys).

    # Pass 3: Replace any Body({}) / Body([]) sentinel defaults for
    # still-unfilled params with the empty container they wrap.
    # Without this, fn(**out) falls through to Python's default-arg
    # mechanism and the handler receives a fastapi.params.Body instance
    # in place of an empty dict/list (which the FastAPI request layer
    # would have supplied for an empty HTTP body).
    for name, param in params.items():
        if name in out:
            continue
        default = param.default
        if type(default).__name__ != "Body":
            continue
        wrapped = getattr(default, "default", None)
        if isinstance(wrapped, dict) and not wrapped:
            out[name] = {}
        elif isinstance(wrapped, list) and not wrapped:
            out[name] = []

    return out


# ---------------------------------------------------------------------------
# Server side: RPCDispatcher
# ---------------------------------------------------------------------------


class RPCDispatcher:
    """Method registry plus a ROUTER-socket receive loop.

    Created eagerly so routes can register during FastAPI startup, then bound
    lazily through :meth:`serve` once an event loop is running.
    """

    def __init__(self, server_key: str) -> None:
        """Create an unbound dispatcher tagged with ``server_key`` for logging."""
        self.server_key = server_key
        self._methods: dict[str, Callable[..., Awaitable[Any]]] = {}
        self._socket: Optional[zmq.asyncio.Socket] = None
        self._task: Optional[asyncio.Task] = None
        self._endpoint: Optional[str] = None
        #: Z85 public key of this dispatcher's CURVE keypair while it serves
        #: with ``curve=True``; ``None`` otherwise. ``/_rpc_enroll`` returns it.
        self.curve_public: Optional[bytes] = None
        #: Optional ``async admit(method, args, dispatch_id) -> result | None`` run before a
        #: registered handler. A non-None result is replied as the call's
        #: result and the handler is skipped; None lets it run. The host sets
        #: this to share its HTTP middleware's action admission.
        self.admit: Optional[Callable[[str, dict, Optional[str]], Awaitable[Any]]] = (
            None
        )
        #: Optional ``resolve(method, args, result)`` called with the jsonable
        #: result of an admitted handler that returned.
        self.resolve: Optional[Callable[[str, dict, Any], None]] = None
        #: Optional ``forget(method, args)`` called when an admitted handler
        #: raised, so the host can drop what ``admit`` recorded for it.
        self.forget: Optional[Callable[..., None]] = None

    def register(self, name: str, fn: Callable[..., Any]) -> None:
        """Add ``fn`` to the dispatch table under ``name`` (last writer wins).

        Args:
            name: Route name (a leading slash is stripped).
            fn: Sync or async callable to invoke for the method.
        """
        # Strip a leading slash if the caller passed the raw route path.
        name = name.lstrip("/")
        self._methods[name] = fn

    @property
    def methods(self) -> dict[str, Callable[..., Any]]:
        """Read-only view of the registered method table."""
        return self._methods

    async def serve(self, host: str, port: int, *, curve: bool = False) -> None:
        """Bind ``tcp://host:port`` and start the receive loop (idempotent).

        Args:
            host: Interface to bind.
            port: RPC port.
            curve: Serve CURVE with a fresh in-memory keypair, admitting only
                client keys enrolled over mTLS (TLS mode; see
                :mod:`helao.core.rpc.curve`).
        """
        if self._task is not None:
            return  # idempotent
        ctx = zmq.asyncio.Context.instance()
        self._socket = ctx.socket(zmq.ROUTER)
        # Allow reusing the address quickly across restarts.
        self._socket.setsockopt(zmq.LINGER, 0)
        public: Optional[bytes] = None
        if curve:
            # ZAP must be listening before the first handshake.
            rpc_curve.start_authenticator(ctx)
            public, secret = zmq.curve_keypair()
            self._socket.curve_server = True
            self._socket.curve_secretkey = secret
            # Fail closed: with a domain set and enforced, libzmq rejects every
            # client while no ZAP handler is bound (else it admits all).
            self._socket.zap_domain = rpc_curve.ZAP_DOMAIN.encode()
            self._socket.zap_enforce_domain = True
        endpoint = f"tcp://{host}:{port}"
        try:
            self._socket.bind(endpoint)
        except Exception:
            # Leave no half-open socket behind so the caller can retry serve()
            # (e.g. with a fallback host) without leaking the ROUTER socket.
            self._socket.close(linger=0)
            self._socket = None
            raise
        self._endpoint = endpoint
        self.curve_public = public
        self._task = asyncio.create_task(
            self._recv_loop(), name=f"rpc-{self.server_key}"
        )
        LOGGER.info(
            f"RPC dispatcher for {self.server_key!r} listening on {endpoint}"
            + (" (CURVE)" if curve else "")
        )

    async def close(self) -> None:
        """Cancel the receive loop and close the ROUTER socket."""
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        if self._socket is not None:
            self._socket.close(linger=0)
            self._socket = None
        self.curve_public = None

    async def _recv_loop(self) -> None:
        """Receive multipart frames and spawn a ``_handle`` task per request."""
        assert self._socket is not None
        while True:
            try:
                frames = await self._socket.recv_multipart()
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.exception("RPC dispatcher recv error; continuing")
                continue
            # ROUTER+DEALER:  [identity, payload]      (2 frames)
            # ROUTER+REQ:     [identity, b'', payload] (3 frames -- REQ
            #                 auto-prepends an empty delimiter that must
            #                 be echoed back so REQ accepts the reply).
            if len(frames) < 2:
                LOGGER.warning(
                    f"RPC dispatcher dropped malformed frames (n={len(frames)})"
                )
                continue
            identity = frames[0]
            payload = frames[-1]
            envelope = frames[:-1]  # identity + any delimiters
            asyncio.create_task(self._handle(envelope, payload))

    async def _handle(self, envelope: list, payload: bytes) -> None:
        """Decode one request, invoke the registered method, and send the reply."""
        req_id = 0
        handler_error = False
        try:
            req = _REQ_DECODER.decode(payload)
            req_id = req.id
            fn = self._methods.get(req.method.lstrip("/"))
            if fn is None:
                resp = RPCResponse(
                    id=req_id, ok=False, error=f"unknown method {req.method!r}"
                )
            else:
                handler_error = True
                method = req.method.lstrip("/")
                held = None
                if self.admit is not None:
                    held = await self.admit(method, req.args, req.dispatch_id)
                if held is not None:
                    resp = RPCResponse(id=req_id, ok=True, result=_to_jsonable(held))
                else:
                    try:
                        try:
                            coerced = _coerce_args(fn, req.args)
                            inspect.signature(fn).bind(**coerced)
                        except Exception:
                            # Failed before the handler body: HTTP may retry.
                            handler_error = False
                            raise
                        if asyncio.iscoroutinefunction(fn):
                            result = await fn(**coerced)
                        else:
                            result = fn(**coerced)
                        resp = RPCResponse(
                            id=req_id, ok=True, result=_to_jsonable(result)
                        )
                    except BaseException:
                        if self.admit is not None and self.forget is not None:
                            self.forget(method, req.args, release=not handler_error)
                        raise
                    if self.admit is not None and self.resolve is not None:
                        self.resolve(method, req.args, resp.result)
        except Exception as e:  # noqa: BLE001
            LOGGER.exception(f"RPC dispatch error for method (id={req_id})")
            resp = RPCResponse(
                id=req_id,
                ok=False,
                error=f"{type(e).__name__}: {e}",
                handler_error=handler_error,
            )
        try:
            assert self._socket is not None
            await self._socket.send_multipart(envelope + [_RESP_ENCODER.encode(resp)])
        except Exception:
            LOGGER.exception("RPC dispatcher failed to send response")


def _to_jsonable(value: Any) -> Any:
    """Convert a handler return value to msgpack-friendly primitives.

    Pydantic models are dumped via ``model_dump(mode="json")``; objects with
    an ``as_dict`` method are converted through it; anything else passes
    through unchanged for the encoder hook to handle.
    """
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if hasattr(value, "as_dict") and callable(value.as_dict):
        try:
            return value.as_dict()
        except Exception:
            pass
    return value


# ---------------------------------------------------------------------------
# Client side: RPCClient
# ---------------------------------------------------------------------------


class RPCClient:
    """Persistent DEALER-socket RPC client with id-correlated concurrent calls.

    Construction is cheap and synchronous; the background reader task starts
    on the first call so it binds to the caller's running event loop. With TLS
    on, the first call enrolls with the peer over mTLS and connects CURVE; a
    reply timeout then drops the server key and the socket, so the next call
    enrolls again (the server may have restarted with a new key).
    """

    def __init__(
        self,
        host: str,
        port: int,
        default_timeout: float = 5.0,
        *,
        loopback: bool = False,
    ) -> None:
        """Configure the peer and per-call default timeout.

        Args:
            host: Host of the target RPC dispatcher.
            port: Its RPC port (``derive_rpc_port(http_port)``).
            default_timeout: Seconds to wait for a reply when ``call`` is
                invoked without an explicit timeout.
            loopback: The target is a runner. In TLS mode, connect plaintext
                to 127.0.0.1 and never enroll (see ``curve.rpc_connect``).
        """
        self.host = host
        self.port = port
        self.default_timeout = default_timeout
        self.loopback = loopback
        self._socket: Optional[zmq.asyncio.Socket] = None
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._reader: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()
        # Detached (reader, socket) pairs awaiting their delayed close.
        self._retired: dict[asyncio.TimerHandle, tuple[asyncio.Task, Any]] = {}
        # Latest reply deadline (loop time) among calls sent on each socket.
        self._deadline: dict[Any, float] = {}

    async def _ensure_started(self) -> None:
        """Lazily connect the DEALER socket and spawn the reader task.

        Raises:
            EnrollError: TLS is on and enrollment failed (an ``OSError``).
        """
        if self._socket is not None:
            return
        async with self._lock:
            if self._socket is not None:
                return
            if tls_enabled() and not self.loopback:
                await rpc_curve.ensure_enrolled(self.host, self.port)
            ctx = zmq.asyncio.Context.instance()
            sock = ctx.socket(zmq.DEALER)
            sock.setsockopt(zmq.LINGER, 0)
            try:
                rpc_curve.rpc_connect(
                    sock, self.host, self.port, loopback=self.loopback
                )
            except BaseException:
                sock.close(linger=0)
                raise
            self._socket = sock
            self._reader = asyncio.create_task(
                self._read_loop(sock), name=f"rpc-client-{self.host}:{self.port}"
            )

    async def _read_loop(self, sock: zmq.asyncio.Socket) -> None:
        """Decode incoming replies and resolve the matching pending future."""
        while True:
            try:
                frames = await sock.recv_multipart()
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.exception(f"RPC client recv error on {self.host}:{self.port}")
                continue
            payload = frames[-1]
            try:
                resp = _RESP_DECODER.decode(payload)
            except Exception:
                LOGGER.exception("RPC client failed to decode response")
                continue
            fut = self._pending.pop(resp.id, None)
            if fut is not None and not fut.done():
                fut.set_result(resp)

    async def call(
        self,
        method: str,
        timeout: Optional[float] = None,
        args: Optional[dict[str, Any]] = None,
        dispatch_id: Optional[str] = None,
        **kwargs: Any,
    ) -> Any:
        """Invoke ``method`` on the remote dispatcher and return its result.

        Args:
            method: Remote method name.
            timeout: Override for the per-call wait, in seconds.
            dispatch_id: Sent on the envelope, not in the handler's kwargs.
            args: Payload dict forwarded to the remote method. Use this rather
                than ``**kwargs`` when a forwarded parameter name could shadow
                one of this method's own parameters (``method``/``timeout``/
                ``args``) -- e.g. an action whose params include a key literally
                named ``timeout``. Keys here are collision-proof; ``**kwargs``
                are merged on top for convenience.
            **kwargs: Forwarded to the remote method (merged over ``args``).

        Returns:
            The server's ``result`` payload.

        Raises:
            RPCError: If the server returned ``ok=False``.
            asyncio.TimeoutError: If no response arrives within ``timeout``.
            EnrollError: TLS is on and enrollment failed.
        """
        await self._ensure_started()
        sock = self._socket
        assert sock is not None

        req_id = next(self._ids)
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        try:
            payload = dict(args or {})
            payload.update(kwargs)
            req = RPCRequest(
                id=req_id, method=method, args=payload, dispatch_id=dispatch_id
            )
            await sock.send(_REQ_ENCODER.encode(req))
            wait = timeout if timeout is not None else self.default_timeout
            self._deadline[sock] = max(
                self._deadline.get(sock, 0.0), asyncio.get_running_loop().time() + wait
            )
            resp: RPCResponse = await asyncio.wait_for(fut, timeout=wait)
        except asyncio.TimeoutError:
            self._pending.pop(req_id, None)
            if tls_enabled() and not self.loopback:
                # A restarted server has a new key and an evicted client key
                # is refused; both look like this. Re-enroll next call.
                rpc_curve.forget_server_key(self.host, self.port)
                self._detach(sock)
            raise
        except BaseException:
            self._pending.pop(req_id, None)
            raise
        if not resp.ok:
            raise (RPCHandlerError if resp.handler_error else RPCError)(resp.error)
        return resp.result

    def _detach(self, sock: zmq.asyncio.Socket) -> None:
        """Stop using ``sock`` for new calls; close it once its last call's deadline passes.

        Concurrent in-flight calls on the old socket keep their reader until
        then, so their replies are not lost (and not re-sent, which would run
        a non-idempotent handler twice).
        """
        if self._socket is not sock:
            return
        reader = self._reader
        self._socket = None
        self._reader = None
        loop = asyncio.get_running_loop()

        def finish() -> None:
            self._retired.pop(handle, None)
            if reader is not None:
                reader.cancel()
            self._deadline.pop(sock, None)
            sock.close(linger=0)

        delay = max(0.0, self._deadline.get(sock, 0.0) - loop.time())
        handle = loop.call_later(delay, finish)
        self._retired[handle] = (reader, sock)  # type: ignore[assignment]

    async def close(self) -> None:
        """Cancel the reader task and close the DEALER socket."""
        for handle, (reader, sock) in list(self._retired.items()):
            handle.cancel()
            if reader is not None:
                reader.cancel()
            sock.close(linger=0)
        self._retired.clear()
        self._deadline.clear()
        if self._reader is not None:
            self._reader.cancel()
            try:
                await self._reader
            except (asyncio.CancelledError, Exception):
                pass
            self._reader = None
        if self._socket is not None:
            self._socket.close(linger=0)
            self._socket = None


# ---------------------------------------------------------------------------
# Synchronous client (used by operator scripts and Bokeh visualizers that
# don't have an asyncio loop available).
# ---------------------------------------------------------------------------


class RPCSyncClient:
    """Blocking RPC client over a ``zmq.REQ`` socket (one call in flight).

    Used by operator scripts and Bokeh visualizers that have no asyncio loop.
    A REQ socket enters an invalid state after a poll timeout, so the client
    recreates the socket lazily before the next call. The socket is only
    created on the first :meth:`call`. With TLS on, creating it enrolls first,
    and a timeout also drops the server key so the next call re-enrolls.
    """

    def __init__(self, host: str, port: int, default_timeout: float = 5.0) -> None:
        """Configure the peer and default per-call timeout.

        Args:
            host: Host of the target RPC dispatcher.
            port: Its RPC port (``derive_rpc_port(http_port)``).
            default_timeout: Seconds to wait for a reply when ``call`` is
                invoked without an explicit timeout.
        """
        self.host = host
        self.port = port
        self.default_timeout = default_timeout
        self._socket: Optional["zmq.Socket"] = None
        self._ids = itertools.count(1)

    def _ensure_socket(self) -> "zmq.Socket":
        """Return the cached REQ socket, creating and connecting it if needed.

        Raises:
            EnrollError: TLS is on and enrollment failed (an ``OSError``).
        """
        if self._socket is not None:
            return self._socket
        if tls_enabled():
            rpc_curve.ensure_enrolled_sync(self.host, self.port)
        ctx = zmq.Context.instance()
        sock = ctx.socket(zmq.REQ)
        sock.setsockopt(zmq.LINGER, 0)
        try:
            rpc_curve.rpc_connect(sock, self.host, self.port)
        except BaseException:
            sock.close(linger=0)
            raise
        self._socket = sock
        return sock

    def _reset_socket(self) -> None:
        """Close and discard the cached REQ socket so the next call recreates it."""
        if self._socket is not None:
            try:
                self._socket.close(linger=0)
            except Exception:
                pass
            self._socket = None

    def call(
        self,
        method: str,
        timeout: Optional[float] = None,
        args: Optional[dict[str, Any]] = None,
        **kwargs: Any,
    ) -> Any:
        """Send a single request and block for the reply.

        Args:
            method: Remote method name.
            timeout: Override for the per-call wait, in seconds.
            args: Payload dict forwarded to the remote method. Use this rather
                than ``**kwargs`` when a forwarded parameter name could shadow
                one of this method's own parameters (``method``/``timeout``/
                ``args``) -- e.g. an action whose params include a key literally
                named ``timeout``. Keys here are collision-proof; ``**kwargs``
                are merged on top for convenience.
            **kwargs: Forwarded to the remote method (merged over ``args``).

        Returns:
            The server's ``result`` payload.

        Raises:
            RPCError: If the server returned ``ok=False``.
            TimeoutError: If no reply arrives within ``timeout``.
            EnrollError: TLS is on and enrollment failed.
        """
        sock = self._ensure_socket()
        payload = dict(args or {})
        payload.update(kwargs)
        req = RPCRequest(id=next(self._ids), method=method, args=payload)
        try:
            sock.send(_REQ_ENCODER.encode(req))
        except zmq.ZMQError:
            self._reset_socket()
            raise
        wait_ms = int((timeout if timeout is not None else self.default_timeout) * 1000)
        if not (sock.poll(wait_ms) & zmq.POLLIN):
            # REQ socket is now in an inconsistent state; recreate next time.
            self._reset_socket()
            if tls_enabled():
                rpc_curve.forget_server_key(self.host, self.port)
            raise TimeoutError(f"sync RPC call {method!r} timed out")
        payload = sock.recv()
        resp = _RESP_DECODER.decode(payload)
        if not resp.ok:
            raise (RPCHandlerError if resp.handler_error else RPCError)(resp.error)
        return resp.result

    def close(self) -> None:
        """Close the cached REQ socket if any."""
        self._reset_socket()
