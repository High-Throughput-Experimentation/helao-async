# TLS Phase 3: ZMQ RPC with CURVE Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When TLS is on, encrypt and authenticate the ZMQ RPC fast path with CURVE. Clients enroll their keys over mTLS. With TLS off, RPC behaves exactly as it does today.

**Architecture:** A new module, `helao/core/rpc/curve.py`, holds all CURVE state.
- Server side: the enrolled-key allow-set (LRU, 1024 keys) and one ZAP authenticator per process and event loop.
- Client side: one process-wide client keypair, the `(host, rpc_port) -> server_pub` cache, enrollment over the pooled HTTPS clients, and `rpc_connect`, the only place an RPC client socket connects.

`RPCDispatcher.serve(..., curve=True)` makes a CURVE ROUTER with an in-memory keypair. `HelaoFastAPI` passes `curve=tls_enabled()` and, only in TLS mode, adds `POST /_rpc_enroll`, which is not mirrored into RPC. `RPCClient` and `RPCSyncClient` take `(host, port)` and enroll before they connect. With TLS on, a timeout drops the cached key and the socket, so the next call enrolls again. A failed enrollment is cached for 60 s, and during that window calls to the peer go straight to the HTTPS fallback.

Runners (`MicroOrch`) have no HTTPS server to enroll through. When the runner's station config has `tls:`, the runner binds and advertises `127.0.0.1` with plain RPC. Every client that targets a runner connects with `loopback=True`: plain `tcp://127.0.0.1:<rpc port>`, with no CURVE and no enrollment. A client knows its target is a runner by the existing invariant: a runner's key is never a server key in the config. The launcher refuses such a key, and the Reflex registry reserves the config's keys.

**Tech Stack:** pyzmq 27.3 / libzmq 4.3.5 (`zmq.curve_keypair`, `zmq.auth.asyncio.AsyncioAuthenticator.configure_curve_callback`), FastAPI, httpx (the pooled clients from phase 2), pytest + pytest-asyncio in strict mode.

**Spec:** `docs/superpowers/specs/2026-12-11-tls-encryption-design.md` (sections 2 ZMQ row, 3 "ZMQ RPC with CURVE", 5, 6 ZMQ tests).
**Contract:** `docs/superpowers/specs/2026-12-11-tls-interface-contract.md`. It is binding. This plan consumes `helao.helpers.tls.{tls_enabled, http_url, uvicorn_kwargs, reset_tls_cache}`, `helao.core.tests.tls_fixtures.{make_pki, tls_env}` and `helao.helpers.dispatcher.{get_http_client, get_sync_http_client, aclose_all_rpc_clients, close_all_sync_rpc_clients}`. It redefines none of them.

**Prerequisite:** Phases 1 and 2 are merged on `unstable`, so `helao/helpers/tls.py`, `helao/core/tests/tls_fixtures.py` and the pooled clients exist. Phase 2 also rewrote the HTTP fallbacks in `dispatcher.py` to `http_url` plus the pooled clients. This plan touches only the two RPC-client constructors there, which phase 2 leaves alone.

## Global Constraints

- TLS off (no `tls:` block, no `HELAO_TLS_*` env): no CURVE socket options, no `/_rpc_enroll` route, no authenticator, no enrollment. The plain `tcp://host:port` connect and bind stay as they are. The full `run_tests.py` failing set is identical before and after this phase.
- The CURVE keypairs are created in memory with `zmq.curve_keypair()` and never written to disk.
- The allow-set is capped at 1024 keys and evicts the least recently used.
- `POST /_rpc_enroll`: request `{"client_pub": "<z85>"}`, response `{"server_pub": "<z85>"}`. It is registered only when `tls_enabled()` and is never registered in `rpc_dispatcher`.
- An enrollment failure falls back to HTTPS and is logged once per peer, not once per call. The failure is cached per `(host, rpc_port)` for 60 s (`ENROLL_RETRY_S`). Within that window `ensure_enrolled` raises `EnrollError` without any network I/O, so the call goes straight to the HTTPS fallback.
- Runners with TLS on (decided from the runner's station config, `world_cfg.get("tls")`, not from the env): the `MicroOrch` dispatcher binds `127.0.0.1` with `curve=False`, and `MicroOrch.host` becomes `127.0.0.1`. A runner target is a subscriber key that is not in the config's `servers`, and every client of a runner (action-server status pushes, `runner_registry`) uses `loopback=True`. In TLS mode that connects plaintext to `127.0.0.1`. With TLS off it connects to the given host, exactly as today.
- Phase 2's guard is `helao/core/tests/test_plaintext_url_guard.py`. Its allow-list keeps a per-file count of `tcp://`/`http://`/`ws://` literals, each with a reason. Every change in a file's literal count changes that file's entry.
- The ROUTER keeps its `0.0.0.0` fallback and the existing warning. In TLS mode the fallback socket is CURVE too.
- No per-connection log line on a rejected handshake. ZAP denials stay at `zmq.auth` DEBUG.
- `helao/helpers/log_jsonl.py` and `helao/helpers/log_collector.py` (the loopback log collector) are not touched.
- Tests bind `127.0.0.1` on ephemeral ports and build their CA in `tmp_path` with `make_pki`/`tls_env`.
- Run tests with `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest <file> -q` from the repo root.
- Port semantics: in `curve.py`, `RPCClient` and `RPCSyncClient`, `port` is the **RPC** port (`derive_rpc_port(http_port)`). Enrollment POSTs to the HTTP port `port - RPC_PORT_OFFSET`.
- Subagents: no `git add/commit/push/stash` (the main session commits); use `git -C <repo>` for every git call; never touch `/mnt/wd4`, `/mnt/k`, `/mnt/st2`, `/mnt/i`, `/mnt/j`. An undecided behaviour choice is escalated, not chosen.

## Review Focus

1. Concurrent first calls on one `RPCClient` in TLS mode must enroll once, not once per call. Test: `test_concurrent_first_calls_enroll_once` (Task 3).
2. A malformed `client_pub` gets a 400 and is not admitted. An enrollment that arrives before the ROUTER is bound gets a 503. Test: `test_enroll_rejects_bad_keys_and_an_unbound_dispatcher` (Task 4).
3. An enrollment reply with a malformed `server_pub` raises `EnrollError`, so the call falls back, and caches nothing. It must not reach libzmq as a bad key. Test: `test_enroll_rejects_a_malformed_server_key` (Task 2).
4. With TLS off, an RPC timeout neither drops the socket nor tries to enroll (parity). Test: `test_tls_off_client_never_enrolls_and_keeps_socket_on_timeout` (Task 3).
5. Two CURVE servers in one process each have their own key, and one client process reaches both. Test: `test_two_servers_in_one_process_have_their_own_keys` (Task 4).

## File Structure

| File | Change |
|---|---|
| `helao/core/rpc/curve.py` | **Create.** All CURVE state: Z85 validation, allow-set, ZAP authenticator, client keypair, key cache, enrollment, `rpc_connect`. |
| `helao/core/rpc/zmq_rpc.py` | `RPCDispatcher.serve(curve=)` and `curve_public`. `RPCClient`/`RPCSyncClient` take `(host, port)`, enroll, connect via `rpc_connect`, and drop the key on timeout in TLS mode. |
| `helao/helpers/server_api.py` | `/_rpc_enroll` (TLS only), excluded from RPC mirroring; `serve(..., curve=tls_enabled())`. |
| `helao/helpers/dispatcher.py`, `helao/core/runners/micro_orch.py`, `helao/ui/reflex/runner_registry.py` | Client builders pass `(host, port)` instead of a `tcp://` string. |
| `helao/core/tests/unit_test_dispatcher.py`, `helao/hexagon/tests/test_action_admission.py`, `helao/core/tests/test_micro_orch_group_state.py` | Follow the constructor change. |
| `helao/core/runners/micro_orch.py` (Task 5) | With `tls:` in the config, `host` becomes `127.0.0.1` (bind and advertise), and the dispatcher stays plain. |
| `helao/hexagon/app/action_host.py` (Task 5) | `_is_runner(client_servkey)`; status pushes pass `loopback_rpc=`. |
| `helao/helpers/dispatcher.py` (Task 5) | `async_private_dispatcher(..., loopback_rpc=False)`; the RPC client cache is keyed on `(host, port, loopback)`. |
| `helao/ui/reflex/runner_registry.py` (Task 5) | The runner client uses `loopback=True`. |
| `helao/core/tests/test_rpc_curve_server.py`, `test_rpc_curve_enroll.py`, `test_rpc_curve_clients.py`, `test_rpc_enroll_route.py`, `test_rpc_runner_loopback.py` | **Create.** One test file per task. |
| `helao/core/tests/test_plaintext_url_guard.py` (phase 2) | `curve.py`: count 1. Remove the counts for the three builder files whose `tcp://` literals go away. |

---

### Task 1: CURVE server side (allow-set, ZAP, `serve(curve=True)`)

**Files:**
- Create: `helao/core/rpc/curve.py`
- Modify: `helao/core/rpc/zmq_rpc.py:1-32` (docstring, import), `:298-369` (`RPCDispatcher.__init__`, `serve`, `close`)
- Test: `helao/core/tests/test_rpc_curve_server.py`

**Interfaces:**
- Consumes: nothing from earlier tasks.
- Produces (`helao.core.rpc.curve`):
  - `ENROLL_PATH: str = "/_rpc_enroll"`
  - `ALLOW_MAX: int = 1024`
  - `def z85_key(text: object) -> bytes`, which raises `ValueError` unless `text` is a str of 40 Z85 characters.
  - `class AllowSet`:
    - `__init__(self, cap: int = ALLOW_MAX)`
    - `add(self, key: bytes) -> None`
    - `callback(self, domain: str, key: bytes) -> bool`, the ZAP credentials provider. `key` is Z85 bytes, and a hit refreshes the key's recency.
  - `ALLOWED: AllowSet`, process-wide and shared by every CURVE dispatcher in the process.
  - `def start_authenticator(ctx: zmq.Context) -> None`. Idempotent per running loop. Call it inside a running loop.
- Produces (`helao.core.rpc.zmq_rpc.RPCDispatcher`):
  - `async def serve(self, host: str, port: int, *, curve: bool = False) -> None`
  - `curve_public: Optional[bytes]`: the Z85 public key while serving with `curve=True`, otherwise `None`.

- [ ] **Step 0: Capture the TLS-off baseline sweep (before any change in this plan)**

Run as two separate background commands. The first is the job, the second is the watcher.

```bash
D="$CLAUDE_JOB_DIR/tls3-baseline"; mkdir -p "$D"
( cd /mnt/STORAGE/repos/helao/helao-async && PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python run_tests.py > "$D/run.log" 2>&1; echo $? > "$D/done" )
```

```bash
D="$CLAUDE_JOB_DIR/tls3-baseline"; for i in $(seq 1 720); do [ -f "$D/done" ] && break; sleep 15; done; echo "rc=$(cat "$D/done" 2>/dev/null || echo TIMEOUT)"; awk '$1 ~ /^(FAIL|TIMEOUT)$/ && $2 !~ /^[0-9]+$/ {print $1, $2}' "$D/run.log" | sort -u > "$D/failing.txt"; wc -l < "$D/failing.txt"
```

Expected: `rc=` prints, and `failing.txt` holds the baseline failing set. Task 5 compares against this file.

- [ ] **Step 1: Write the failing tests**

Create `helao/core/tests/test_rpc_curve_server.py`:

```python
"""CURVE server side of the ZMQ RPC layer (spec section 3, TLS phase 3)."""

import asyncio
import socket

import pytest
import zmq
import zmq.asyncio

from helao.core.rpc import RPCDispatcher, RPCRequest, curve
from helao.core.rpc.zmq_rpc import _REQ_ENCODER, _RESP_DECODER


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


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
    port = _free_port()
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
    await disp.serve("127.0.0.1", _free_port())
    try:
        assert disp._socket is not None
        assert disp._socket.getsockopt(zmq.CURVE_SERVER) == 0
        assert disp._socket.getsockopt(zmq.MECHANISM) == zmq.NULL
        assert disp.curve_public is None
    finally:
        await disp.close()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_rpc_curve_server.py -q`
Expected: collection error `ImportError: cannot import name 'curve' from 'helao.core.rpc'`.

- [ ] **Step 3: Create `helao/core/rpc/curve.py` (server side)**

```python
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
    auth.configure_curve_callback("*", credentials_provider=ALLOWED)
    auth.start()
    _AUTH, _AUTH_LOOP = auth, loop
```

- [ ] **Step 4: Wire `curve=` into `RPCDispatcher`**

In `helao/core/rpc/zmq_rpc.py`, replace the module docstring's last paragraph:

```python
The wire format is msgspec.msgpack with fixed ``RPCRequest`` / ``RPCResponse``
envelopes. Dict args are coerced to the handler's declared pydantic model
type via :func:`_coerce_args` so FastAPI-style signatures
(``model: SomeModel = Body(...)``) work unchanged.
"""
```

with:

```python
The wire format is msgspec.msgpack with fixed ``RPCRequest`` / ``RPCResponse``
envelopes. Dict args are coerced to the handler's declared pydantic model
type via :func:`_coerce_args` so FastAPI-style signatures
(``model: SomeModel = Body(...)``) work unchanged.

With TLS on, host servers serve CURVE and clients enroll over mTLS before
they connect; see :mod:`helao.core.rpc.curve`.
"""
```

Replace the import line `from helao.helpers import helao_logging as logging` with:

```python
from helao.core.rpc import curve as rpc_curve
from helao.helpers import helao_logging as logging
```

In `RPCDispatcher.__init__`, after `self._endpoint: Optional[str] = None`, add:

```python
        #: Z85 public key of this dispatcher's CURVE keypair while it serves
        #: with ``curve=True``; ``None`` otherwise. ``/_rpc_enroll`` returns it.
        self.curve_public: Optional[bytes] = None
```

Replace the whole `serve` method with:

```python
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
```

In `close`, after the `if self._socket is not None:` block, add:

```python
        self.curve_public = None
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_rpc_curve_server.py -q`
Expected: all pass (10 tests, counting the parametrized cases).

Regression check: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_micro_orch_stop.py helao/core/tests/test_micro_orch_group_state.py -q`. Expected: PASS.

- [ ] **Step 6: Format and commit**

```bash
black helao/core/rpc/curve.py helao/core/rpc/zmq_rpc.py helao/core/tests/test_rpc_curve_server.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/core/rpc/curve.py helao/core/rpc/zmq_rpc.py helao/core/tests/test_rpc_curve_server.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(rpc): CURVE ROUTER with ZAP allow-set behind serve(curve=True)"
```

---

### Task 2: CURVE client side (keypair, key cache, enrollment, `rpc_connect`)

**Files:**
- Modify: `helao/core/rpc/curve.py` (imports and module tail)
- Modify: `helao/core/tests/test_plaintext_url_guard.py` (allow-list entry for `curve.py`)
- Test: `helao/core/tests/test_rpc_curve_enroll.py`

**Interfaces:**
- Consumes: `ENROLL_PATH` and `z85_key` (Task 1). From the contract: `helao.helpers.tls.tls_enabled() -> bool` and `http_url(host, port, path) -> str`; `helao.helpers.dispatcher.get_http_client(timeout: httpx.Timeout) -> httpx.AsyncClient` (async) and `get_sync_http_client(timeout) -> httpx.Client`. Callers never `async with` these.
- Produces (`helao.core.rpc.curve`):
  - `ENROLL_TIMEOUT: httpx.Timeout = httpx.Timeout(3.0)`
  - `ENROLL_RETRY_S: float = 60.0`: how long a failed enrollment is cached.
  - `monotonic`, imported as `from time import monotonic`. Tests replace `curve.monotonic` to move the clock.
  - `class EnrollError(OSError)`. The dispatcher's existing `except (..., OSError)` falls back on it.
  - `def client_keypair() -> tuple[bytes, bytes]`: `(public, secret)` in Z85, made once per process.
  - `async def ensure_enrolled(host: str, port: int) -> bytes`: on a cache miss, POSTs to `http_url(host, port - RPC_PORT_OFFSET, ENROLL_PATH)`. Raises `EnrollError`, at once and without I/O while the peer's failure window is open.
  - `def ensure_enrolled_sync(host: str, port: int) -> bytes`: the same, on the thread's pooled sync client. It shares the cache and the failure window.
  - `def forget_server_key(host: str, port: int) -> None`
  - `def rpc_connect(sock: zmq.Socket, host: str, port: int) -> None`: TLS off connects plain `tcp://host:port`. TLS on sets the CURVE client options from the cache first, and raises `EnrollError` if `(host, port)` is not cached. Task 5 adds a keyword-only `loopback: bool = False`.
  - Private, read by tests:
    - `_SERVER_KEYS: dict[tuple[str, int], bytes]`
    - `_ENROLL_LOGGED: set[tuple[str, int]]`
    - `_ENROLL_BACKOFF: dict[tuple[str, int], float]` (monotonic deadline)
    - `_CLIENT_KEYS: Optional[tuple[bytes, bytes]]`
    - `LOGGER`
- Produces (test helpers in `helao/core/tests/test_rpc_curve_enroll.py`, imported by Tasks 3 and 4):
  - `_free_http_port() -> int`: an HTTP port whose RPC port is valid and free.
  - `async _serve_tls(app, port: int) -> _Served`, with `await _Served.stop()`.
  - `_tls_off(monkeypatch) -> None`
  - `_reset_curve_state() -> None`: clears `_SERVER_KEYS`, `_ENROLL_LOGGED` and `_ENROLL_BACKOFF`, then calls `reset_tls_cache()`.

- [ ] **Step 1: Write the failing tests**

Create `helao/core/tests/test_rpc_curve_enroll.py`:

```python
"""CURVE enrollment and rpc_connect, client side (spec section 3, TLS phase 3)."""

import asyncio
import socket

import pytest
import uvicorn
import zmq
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from helao.core.rpc import curve, derive_rpc_port
from helao.core.tests.tls_fixtures import make_pki, tls_env
from helao.helpers import config_loader
from helao.helpers.dispatcher import aclose_all_rpc_clients, close_all_sync_rpc_clients
from helao.helpers.tls import reset_tls_cache, uvicorn_kwargs

HOST = "127.0.0.1"


def _free_http_port() -> int:
    """An HTTP port whose RPC port (+10000) is a valid, free port too."""
    while True:
        with socket.socket() as s:
            s.bind((HOST, 0))
            port = s.getsockname()[1]
        if derive_rpc_port(port) > 65535:
            continue
        with socket.socket() as s:
            try:
                s.bind((HOST, derive_rpc_port(port)))
            except OSError:
                continue
        return port


class _Served:
    """A uvicorn server running on this loop."""

    def __init__(self, server, task):
        self.server, self.task = server, task

    async def stop(self):
        self.server.should_exit = True
        await asyncio.wait_for(self.task, 10)


async def _serve_tls(app, port: int) -> _Served:
    """Serve ``app`` with mTLS (``uvicorn_kwargs()``) on 127.0.0.1:port."""
    server = uvicorn.Server(
        uvicorn.Config(
            app, host=HOST, port=port, log_level="warning", **uvicorn_kwargs()
        )
    )
    task = asyncio.create_task(server.serve())
    for _ in range(200):
        if server.started:
            break
        await asyncio.sleep(0.05)
    assert server.started
    return _Served(server, task)


def _tls_off(monkeypatch) -> None:
    for var in ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(config_loader, "CONFIG", None)
    reset_tls_cache()


def _stub_app(reply: dict, seen: list) -> Starlette:
    """An enrollment endpoint that records client keys and answers ``reply``."""

    async def enroll(request):
        seen.append((await request.json())["client_pub"])
        return JSONResponse(reply)

    return Starlette(routes=[Route(curve.ENROLL_PATH, enroll, methods=["POST"])])


def _reset_curve_state() -> None:
    curve._SERVER_KEYS.clear()
    curve._ENROLL_LOGGED.clear()
    curve._ENROLL_BACKOFF.clear()
    reset_tls_cache()


class _Clock:
    """Stands in for ``curve.monotonic`` so the 60 s window can be crossed."""

    def __init__(self):
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture(autouse=True)
def _fresh_curve_state():
    yield
    _reset_curve_state()


@pytest.mark.asyncio
async def test_enroll_sends_client_key_and_caches_server_key(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    server_pub, _ = zmq.curve_keypair()
    seen: list = []
    port = _free_http_port()
    rpc_port = derive_rpc_port(port)
    served = await _serve_tls(_stub_app({"server_pub": server_pub.decode()}, seen), port)
    try:
        assert await curve.ensure_enrolled(HOST, rpc_port) == server_pub
        assert await curve.ensure_enrolled(HOST, rpc_port) == server_pub  # cached
        assert seen == [curve.client_keypair()[0].decode()]
        curve.forget_server_key(HOST, rpc_port)
        await curve.ensure_enrolled(HOST, rpc_port)
        assert len(seen) == 2
    finally:
        await served.stop()
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_sync_enroll_uses_the_same_cache(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    server_pub, _ = zmq.curve_keypair()
    port = _free_http_port()
    rpc_port = derive_rpc_port(port)
    served = await _serve_tls(_stub_app({"server_pub": server_pub.decode()}, []), port)
    try:
        got = await asyncio.get_running_loop().run_in_executor(
            None, curve.ensure_enrolled_sync, HOST, rpc_port
        )
        assert got == server_pub
        assert curve._SERVER_KEYS[(HOST, rpc_port)] == server_pub
    finally:
        close_all_sync_rpc_clients()
        await served.stop()
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_enroll_rejects_a_malformed_server_key(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    port = _free_http_port()
    rpc_port = derive_rpc_port(port)
    served = await _serve_tls(_stub_app({"server_pub": "short"}, []), port)
    try:
        with pytest.raises(curve.EnrollError):
            await curve.ensure_enrolled(HOST, rpc_port)
        assert (HOST, rpc_port) not in curve._SERVER_KEYS
    finally:
        await served.stop()
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_enroll_failure_is_logged_once_per_peer(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    clock = _Clock()
    monkeypatch.setattr(curve, "monotonic", clock)
    warned: list = []
    monkeypatch.setattr(
        curve.LOGGER, "warning", lambda msg, *a, **k: warned.append(msg)
    )
    port = _free_http_port()  # nothing listening yet
    rpc_port = derive_rpc_port(port)
    try:
        for _ in range(2):
            with pytest.raises(curve.EnrollError):
                await curve.ensure_enrolled(HOST, rpc_port)
            clock.t += curve.ENROLL_RETRY_S + 1  # each attempt really POSTs
        assert len(warned) == 1

        server_pub, _ = zmq.curve_keypair()
        app = _stub_app({"server_pub": server_pub.decode()}, [])
        served = await _serve_tls(app, port)
        try:
            await curve.ensure_enrolled(HOST, rpc_port)  # success re-arms the log
        finally:
            await served.stop()
        curve.forget_server_key(HOST, rpc_port)
        with pytest.raises(curve.EnrollError):
            await curve.ensure_enrolled(HOST, rpc_port)
        assert len(warned) == 2
    finally:
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_failed_enrollment_skips_rpc_for_60_s(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    clock = _Clock()
    monkeypatch.setattr(curve, "monotonic", clock)
    posts: list = []

    async def refuse(request):
        posts.append(1)
        return JSONResponse({"detail": "no"}, status_code=500)

    port = _free_http_port()
    rpc_port = derive_rpc_port(port)
    app = Starlette(routes=[Route(curve.ENROLL_PATH, refuse, methods=["POST"])])
    served = await _serve_tls(app, port)
    try:
        assert curve.ENROLL_RETRY_S == 60.0
        for _ in range(3):
            with pytest.raises(curve.EnrollError):
                await curve.ensure_enrolled(HOST, rpc_port)
        assert posts == [1]  # one POST; the other two failed with no I/O
        with pytest.raises(curve.EnrollError):
            await asyncio.get_running_loop().run_in_executor(
                None, curve.ensure_enrolled_sync, HOST, rpc_port
            )
        assert posts == [1]  # the sync path shares the window
        clock.t += 59.0
        with pytest.raises(curve.EnrollError):
            await curve.ensure_enrolled(HOST, rpc_port)
        assert posts == [1]
        clock.t += 2.0  # 61 s after the failure
        with pytest.raises(curve.EnrollError):
            await curve.ensure_enrolled(HOST, rpc_port)
        assert posts == [1, 1]
    finally:
        close_all_sync_rpc_clients()
        await served.stop()
        await aclose_all_rpc_clients()


def test_rpc_connect_is_plain_when_tls_off(monkeypatch):
    _tls_off(monkeypatch)
    sock = zmq.Context.instance().socket(zmq.DEALER)
    try:
        curve.rpc_connect(sock, HOST, 45999)
        assert sock.getsockopt(zmq.MECHANISM) == zmq.NULL
    finally:
        sock.close(linger=0)


def test_rpc_connect_is_curve_when_tls_on(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    sock = zmq.Context.instance().socket(zmq.DEALER)
    try:
        with pytest.raises(curve.EnrollError):
            curve.rpc_connect(sock, HOST, 45999)  # not enrolled
        curve._SERVER_KEYS[(HOST, 45999)] = zmq.curve_keypair()[0]
        curve.rpc_connect(sock, HOST, 45999)
        assert sock.getsockopt(zmq.MECHANISM) == zmq.CURVE
        assert sock.getsockopt(zmq.CURVE_SERVER) == 0
    finally:
        sock.close(linger=0)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_rpc_curve_enroll.py -q`
Expected: FAIL with `AttributeError: module 'helao.core.rpc.curve' has no attribute 'ensure_enrolled'` (and the same for the other names).

- [ ] **Step 3: Add the client side to `curve.py`**

Replace the import block:

```python
import asyncio
from collections import OrderedDict
from typing import Optional

import zmq
from zmq.auth.asyncio import AsyncioAuthenticator
from zmq.utils import z85
```

with:

```python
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

LOGGER = logging.make_logger(__file__) if logging.LOGGER is None else logging.LOGGER
```

Then append this to the end of the file:

```python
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
        LOGGER.warning(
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


def forget_server_key(host: str, port: int) -> None:
    """Drop the cached server key so the next connect enrolls again."""
    _SERVER_KEYS.pop((host, port), None)


def rpc_connect(sock: zmq.Socket, host: str, port: int) -> None:
    """Connect an RPC client socket to ``host:port`` (the RPC port).

    TLS off: the plain connect, as before. TLS on: CURVE with this process's
    keypair and the enrolled server key, so enroll first.

    Raises:
        EnrollError: TLS is on and ``host:port`` is not enrolled.
    """
    if tls_enabled():
        server_pub = _SERVER_KEYS.get((host, port))
        if server_pub is None:
            raise EnrollError(f"RPC peer {host}:{port} is not enrolled")
        public, secret = client_keypair()
        sock.curve_serverkey = server_pub
        sock.curve_publickey = public
        sock.curve_secretkey = secret
    sock.connect(f"tcp://{host}:{port}")
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_rpc_curve_enroll.py helao/core/tests/test_rpc_curve_server.py -q`
Expected: all pass.

- [ ] **Step 5: Allow-list `rpc_connect`'s `tcp://` f-string in the guard**

In `helao/core/tests/test_plaintext_url_guard.py` (phase 2), add an entry for `helao/core/rpc/curve.py` with **count 1**, using the file's existing entry format. Reason: `rpc_connect: the one ZMQ RPC client connect; CURVE-encrypted when TLS is on`. This is the f-string `f"tcp://{host}:{port}"` in `rpc_connect`.

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_plaintext_url_guard.py -q`
Expected: PASS. If it flags anything other than `curve.py`, stop and report it rather than reshaping the guard.

- [ ] **Step 6: Format and commit**

```bash
black helao/core/rpc/curve.py helao/core/tests/test_rpc_curve_enroll.py helao/core/tests/test_plaintext_url_guard.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/core/rpc/curve.py helao/core/tests/test_rpc_curve_enroll.py helao/core/tests/test_plaintext_url_guard.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(rpc): CURVE client keys, mTLS enrollment with a 60 s failure cache, rpc_connect"
```

---

### Task 3: RPC clients enroll, connect through `rpc_connect`, and re-enroll on timeout

**Files:**
- Modify: `helao/core/rpc/zmq_rpc.py:475-600` (`RPCClient`), `:608-700` (`RPCSyncClient`), imports
- Modify: `helao/helpers/dispatcher.py` (`_get_rpc_client` ~160, `_get_sync_rpc_client` ~460)
- Modify: `helao/core/runners/micro_orch.py:342-345`
- Modify: `helao/ui/reflex/runner_registry.py:56-58`
- Modify: `helao/core/tests/unit_test_dispatcher.py:68,99,160`, `helao/hexagon/tests/test_action_admission.py:229-232`, `helao/core/tests/test_micro_orch_group_state.py:113-115`
- Modify: `helao/core/tests/test_plaintext_url_guard.py` (remove stale `tcp://` counts)
- Test: `helao/core/tests/test_rpc_curve_clients.py`

**Interfaces:**
- Consumes: `rpc_curve.ensure_enrolled`, `ensure_enrolled_sync`, `forget_server_key`, `rpc_connect`, `client_keypair`, `ALLOWED`, and `_SERVER_KEYS` (Tasks 1-2); `RPCDispatcher.serve(curve=True)` and `curve_public` (Task 1); `tls_enabled()` (contract). Test helpers `_tls_off` come from `test_rpc_curve_enroll.py`. `zmq_rpc` calls the curve functions through the module (`rpc_curve.ensure_enrolled(...)`), so `monkeypatch.setattr(curve, "ensure_enrolled", ...)` takes effect.
- Produces:
  - `RPCClient(host: str, port: int, default_timeout: float = 5.0)` with attributes `host`, `port`. The `endpoint` attribute is removed.
  - `RPCSyncClient(host: str, port: int, default_timeout: float = 5.0)`, likewise.
  - In both, `port` is the RPC port. With TLS on, a reply timeout calls `forget_server_key(host, port)` and drops the socket. With TLS off, a timeout behaves exactly as today.

- [ ] **Step 1: Write the failing tests**

Create `helao/core/tests/test_rpc_curve_clients.py`:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_rpc_curve_clients.py -q`
Expected: FAIL with `TypeError: RPCClient.__init__() takes from 2 to 3 positional arguments but 4 were given` (and the same for `RPCSyncClient`).

- [ ] **Step 3: Rewrite the two client classes**

In `helao/core/rpc/zmq_rpc.py`, add `from helao.helpers.tls import tls_enabled` below the `from helao.helpers import helao_logging as logging` line.

Replace the whole `class RPCClient:` (from `class RPCClient:` through the end of its `close` method) with:

```python
class RPCClient:
    """Persistent DEALER-socket RPC client with id-correlated concurrent calls.

    Construction is cheap and synchronous; the background reader task starts
    on the first call so it binds to the caller's running event loop. With TLS
    on, the first call enrolls with the peer over mTLS and connects CURVE; a
    reply timeout then drops the server key and the socket, so the next call
    enrolls again (the server may have restarted with a new key).
    """

    def __init__(self, host: str, port: int, default_timeout: float = 5.0) -> None:
        """Configure the peer and per-call default timeout.

        Args:
            host: Host of the target RPC dispatcher.
            port: Its RPC port (``derive_rpc_port(http_port)``).
            default_timeout: Seconds to wait for a reply when ``call`` is
                invoked without an explicit timeout.
        """
        self.host = host
        self.port = port
        self.default_timeout = default_timeout
        self._socket: Optional[zmq.asyncio.Socket] = None
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._reader: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()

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
            if tls_enabled():
                await rpc_curve.ensure_enrolled(self.host, self.port)
            ctx = zmq.asyncio.Context.instance()
            sock = ctx.socket(zmq.DEALER)
            sock.setsockopt(zmq.LINGER, 0)
            try:
                rpc_curve.rpc_connect(sock, self.host, self.port)
            except BaseException:
                sock.close(linger=0)
                raise
            self._socket = sock
            self._reader = asyncio.create_task(
                self._read_loop(), name=f"rpc-client-{self.host}:{self.port}"
            )

    async def _read_loop(self) -> None:
        """Decode incoming replies and resolve the matching pending future."""
        assert self._socket is not None
        while True:
            try:
                frames = await self._socket.recv_multipart()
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
            resp: RPCResponse = await asyncio.wait_for(fut, timeout=wait)
        except asyncio.TimeoutError:
            self._pending.pop(req_id, None)
            if tls_enabled():
                # A restarted server has a new key and an evicted client key
                # is refused; both look like this. Re-enroll next call.
                rpc_curve.forget_server_key(self.host, self.port)
                await self._drop(sock)
            raise
        except BaseException:
            self._pending.pop(req_id, None)
            raise
        if not resp.ok:
            raise (RPCHandlerError if resp.handler_error else RPCError)(resp.error)
        return resp.result

    async def _drop(self, sock: zmq.asyncio.Socket) -> None:
        """Close ``sock`` if it is still the current socket."""
        async with self._lock:
            if self._socket is sock:
                await self.close()

    async def close(self) -> None:
        """Cancel the reader task and close the DEALER socket."""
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
```

Replace the whole `class RPCSyncClient:` (through its `close` method, the end of the file) with:

```python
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
```

- [ ] **Step 4: Move every client builder to `(host, port)`**

`helao/helpers/dispatcher.py`, in `_get_rpc_client`, replace:

```python
            client = RPCClient(
                endpoint=f"tcp://{host}:{derive_rpc_port(port)}",
                default_timeout=_RPC_PROBE_TIMEOUT,
            )
```

with:

```python
            client = RPCClient(
                host, derive_rpc_port(port), default_timeout=_RPC_PROBE_TIMEOUT
            )
```

In `_get_sync_rpc_client`, replace:

```python
        client = RPCSyncClient(
            endpoint=f"tcp://{host}:{derive_rpc_port(port)}",
            default_timeout=_RPC_PROBE_TIMEOUT,
        )
```

with:

```python
        client = RPCSyncClient(
            host, derive_rpc_port(port), default_timeout=_RPC_PROBE_TIMEOUT
        )
```

`helao/core/runners/micro_orch.py`, in `_client_for`, replace:

```python
        client = RPCClient(
            endpoint=f"tcp://{srv['host']}:{derive_rpc_port(srv['port'])}",
            default_timeout=self.default_timeout,
        )
```

with:

```python
        client = RPCClient(
            srv["host"],
            derive_rpc_port(srv["port"]),
            default_timeout=self.default_timeout,
        )
```

`helao/ui/reflex/runner_registry.py`, in `PushIngest.rpc`, replace:

```python
            self._rpc = RPCClient(
                endpoint=f"tcp://{host}:{port}", default_timeout=RPC_TIMEOUT_S
            )
```

with:

```python
            self._rpc = RPCClient(host, port, default_timeout=RPC_TIMEOUT_S)
```

`helao/core/tests/unit_test_dispatcher.py`: delete the line `    endpoint = f"tcp://127.0.0.1:{port}"`. Replace `client = RPCClient(endpoint=endpoint, default_timeout=2.0)` with `client = RPCClient("127.0.0.1", port, default_timeout=2.0)`, and `sync = RPCSyncClient(endpoint=endpoint, default_timeout=5.0)` with `sync = RPCSyncClient("127.0.0.1", port, default_timeout=5.0)`.

`helao/hexagon/tests/test_action_admission.py`, in `_serve_rpc`, replace:

```python
    http_port = _free_http_port()
    endpoint = f"tcp://127.0.0.1:{derive_rpc_port(http_port)}"
    await host.rpc_dispatcher.serve("127.0.0.1", derive_rpc_port(http_port))
    return RPCClient(endpoint, default_timeout=5.0)
```

with:

```python
    http_port = _free_http_port()
    await host.rpc_dispatcher.serve("127.0.0.1", derive_rpc_port(http_port))
    return RPCClient("127.0.0.1", derive_rpc_port(http_port), default_timeout=5.0)
```

`helao/core/tests/test_micro_orch_group_state.py`, replace:

```python
    client = RPCClient(
        endpoint=f"tcp://127.0.0.1:{derive_rpc_port(orch.port)}", default_timeout=2.0
    )
```

with:

```python
    client = RPCClient("127.0.0.1", derive_rpc_port(orch.port), default_timeout=2.0)
```

Confirm that nothing else constructs a client with `endpoint=`: `rg -n 'RPC(Sync)?Client\(' -uu --glob '*.py' helao *.py`. Expected: only `(host, port, ...)` calls.

`helao/core/tests/test_plaintext_url_guard.py`: this step removes one `tcp://` literal from `micro_orch.py`, one from `runner_registry.py` and two from `dispatcher.py`. Lower those files' counts by those amounts, and delete an entry whose count reaches 0. Leave the `http://`/`ws://` counts in the same files alone.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_rpc_curve_clients.py helao/core/tests/test_rpc_curve_server.py helao/core/tests/test_rpc_curve_enroll.py helao/core/tests/test_micro_orch_group_state.py helao/core/tests/test_micro_orch_stop.py helao/core/tests/test_runner_registry.py helao/hexagon/tests/test_action_admission.py helao/core/tests/test_dispatcher_action_timeout.py -q`
Expected: all pass.

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -c "from helao.core.tests.unit_test_dispatcher import dispatcher_unit_test as t; raise SystemExit(0 if t() else 1)"`
Expected: exit 0.

Run the guard: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_plaintext_url_guard.py -q`. Expected: PASS.

- [ ] **Step 6: Format and commit**

```bash
black helao/core/rpc/zmq_rpc.py helao/helpers/dispatcher.py helao/core/runners/micro_orch.py helao/ui/reflex/runner_registry.py helao/core/tests/unit_test_dispatcher.py helao/hexagon/tests/test_action_admission.py helao/core/tests/test_micro_orch_group_state.py helao/core/tests/test_rpc_curve_clients.py helao/core/tests/test_plaintext_url_guard.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/core/rpc/zmq_rpc.py helao/helpers/dispatcher.py helao/core/runners/micro_orch.py helao/ui/reflex/runner_registry.py helao/core/tests/unit_test_dispatcher.py helao/hexagon/tests/test_action_admission.py helao/core/tests/test_micro_orch_group_state.py helao/core/tests/test_rpc_curve_clients.py helao/core/tests/test_plaintext_url_guard.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(rpc): clients take (host, port), enroll and connect via rpc_connect"
```

---

### Task 4: `/_rpc_enroll` on `HelaoFastAPI`, CURVE ROUTER in TLS mode, end-to-end tests

**Files:**
- Modify: `helao/helpers/server_api.py:1-11` (imports), `:83-134` (dispatcher, enroll route, startup)
- Test: `helao/core/tests/test_rpc_enroll_route.py`

**Interfaces:**
- Consumes: `curve.ENROLL_PATH`, `z85_key`, `ALLOWED`, `client_keypair`, `_SERVER_KEYS` (Tasks 1-2); `RPCDispatcher.serve(curve=)` and `curve_public` (Task 1); `RPCClient(host, port, ...)` (Task 3); `tls_enabled()` (contract); `async_private_dispatcher`, `private_dispatcher`, `aclose_all_rpc_clients`, `close_all_sync_rpc_clients` and `_RPC_PROBE_TIMEOUT` from `helao.helpers.dispatcher`; the test helpers `_free_http_port`, `_serve_tls` and `_tls_off` from `test_rpc_curve_enroll.py`.
- Produces: `HelaoFastAPI` with TLS on has `POST /_rpc_enroll` (`include_in_schema=False`). The body is `{"client_pub": str}`. It answers 200 `{"server_pub": str}`, 400 for a bad key, or 503 while the ROUTER is not serving. The route is never in `rpc_dispatcher.methods`. With TLS off the app has no such route. The ROUTER serves `curve=tls_enabled()`, the `0.0.0.0` fallback included.

- [ ] **Step 1: Write the failing tests**

Create `helao/core/tests/test_rpc_enroll_route.py`:

```python
"""/_rpc_enroll and CURVE RPC end to end over mTLS (spec section 6, ZMQ)."""

import asyncio
import collections

import pytest
import zmq
from fastapi.testclient import TestClient

from helao.core.error import ErrorCodes
from helao.core.rpc import RPCClient, RPCError, curve, derive_rpc_port
from helao.core.tests.test_rpc_curve_enroll import (
    _free_http_port,
    _reset_curve_state,
    _serve_tls,
    _tls_off,
)
from helao.core.tests.tls_fixtures import make_pki, tls_env
from helao.helpers import dispatcher
from helao.helpers.dispatcher import (
    aclose_all_rpc_clients,
    async_private_dispatcher,
    close_all_sync_rpc_clients,
    private_dispatcher,
)
from helao.helpers.server_api import HelaoFastAPI

HOST = "127.0.0.1"


@pytest.fixture(autouse=True)
def _fresh_curve_state():
    yield
    _reset_curve_state()


def _app(tmp_path, port: int):
    """A bare HelaoFastAPI with one POST route and a per-path hit counter."""
    cfg = {
        "root": str(tmp_path / "root"),
        "servers": {"SRV": {"host": HOST, "port": port, "group": "action"}},
    }
    app = HelaoFastAPI("SRV", helao_cfg=cfg)
    hits: collections.Counter = collections.Counter()

    @app.middleware("http")
    async def count(request, call_next):
        hits[request.url.path] += 1
        return await call_next(request)

    @app.post("/ping")
    async def ping(x: int = 0):
        return {"pong": x}

    return app, hits


def test_no_enroll_route_when_tls_off(tmp_path, monkeypatch):
    _tls_off(monkeypatch)
    app, _ = _app(tmp_path, _free_http_port())
    assert curve.ENROLL_PATH not in {r.path for r in app.routes}


@pytest.mark.asyncio
async def test_enrolled_client_works_and_enroll_is_not_on_rpc(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    port = _free_http_port()
    app, hits = _app(tmp_path, port)
    assert curve.ENROLL_PATH in {r.path for r in app.routes}
    served = await _serve_tls(app, port)
    client = RPCClient(HOST, derive_rpc_port(port), default_timeout=2.0)
    try:
        assert "ping" in app.rpc_dispatcher.methods
        assert "_rpc_enroll" not in app.rpc_dispatcher.methods
        assert await client.call("ping", x=3) == {"pong": 3}
        assert hits[curve.ENROLL_PATH] == 1 and hits["/ping"] == 0
        with pytest.raises(RPCError, match="unknown method"):
            await client.call(
                "_rpc_enroll", client_pub=curve.client_keypair()[0].decode()
            )
    finally:
        await client.close()
        await served.stop()
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_unenrolled_client_falls_back_to_https_then_reenrolls(
    tmp_path, monkeypatch
):
    tls_env(monkeypatch, make_pki(tmp_path))
    monkeypatch.setattr(dispatcher, "_RPC_PROBE_TIMEOUT", 0.5)
    port = _free_http_port()
    rpc_port = derive_rpc_port(port)
    app, hits = _app(tmp_path, port)
    served = await _serve_tls(app, port)
    try:
        # A client key the server never admitted, with the right server key.
        monkeypatch.setattr(curve, "_CLIENT_KEYS", zmq.curve_keypair())
        assert app.rpc_dispatcher.curve_public is not None
        curve._SERVER_KEYS[(HOST, rpc_port)] = app.rpc_dispatcher.curve_public

        first = await async_private_dispatcher(
            "SRV", HOST, port, "ping", params_dict={"x": 1}
        )
        assert first == ({"pong": 1}, ErrorCodes.none)
        assert hits["/ping"] == 1  # served by the HTTPS fallback
        assert (HOST, rpc_port) not in curve._SERVER_KEYS

        second = await async_private_dispatcher(
            "SRV", HOST, port, "ping", params_dict={"x": 2}
        )
        assert second == ({"pong": 2}, ErrorCodes.none)
        assert hits["/ping"] == 1  # this one went over RPC
        assert hits[curve.ENROLL_PATH] == 1
    finally:
        await served.stop()
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_server_restart_makes_the_client_enroll_again(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    port = _free_http_port()
    app1, _ = _app(tmp_path, port)
    served = await _serve_tls(app1, port)
    client = RPCClient(HOST, derive_rpc_port(port), default_timeout=2.0)
    try:
        assert await client.call("ping", x=1) == {"pong": 1}
        old_key = app1.rpc_dispatcher.curve_public
        await served.stop()

        app2, hits2 = _app(tmp_path, port)
        served = await _serve_tls(app2, port)
        assert app2.rpc_dispatcher.curve_public not in (None, old_key)
        with pytest.raises(asyncio.TimeoutError):
            await client.call("ping", timeout=0.5, x=2)
        assert await client.call("ping", x=3) == {"pong": 3}
        assert hits2[curve.ENROLL_PATH] == 1
    finally:
        await client.close()
        await served.stop()
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_two_servers_in_one_process_have_their_own_keys(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    port_a = _free_http_port()
    port_b = _free_http_port()
    while port_b == port_a:
        port_b = _free_http_port()
    app_a, _ = _app(tmp_path / "a", port_a)
    app_b, _ = _app(tmp_path / "b", port_b)
    served_a = await _serve_tls(app_a, port_a)
    served_b = await _serve_tls(app_b, port_b)
    client_a = RPCClient(HOST, derive_rpc_port(port_a), default_timeout=2.0)
    client_b = RPCClient(HOST, derive_rpc_port(port_b), default_timeout=2.0)
    try:
        assert await client_a.call("ping", x=1) == {"pong": 1}
        assert await client_b.call("ping", x=2) == {"pong": 2}
        assert app_a.rpc_dispatcher.curve_public != app_b.rpc_dispatcher.curve_public
    finally:
        await client_a.close()
        await client_b.close()
        await served_a.stop()
        await served_b.stop()
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_sync_private_dispatcher_goes_over_curve_rpc(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    port = _free_http_port()
    app, hits = _app(tmp_path, port)
    served = await _serve_tls(app, port)
    try:
        result = await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: private_dispatcher("SRV", HOST, port, "ping", params_dict={"x": 2}),
        )
        assert result == ({"pong": 2}, ErrorCodes.none)
        assert hits["/ping"] == 0 and hits[curve.ENROLL_PATH] == 1
    finally:
        close_all_sync_rpc_clients()
        await served.stop()
        await aclose_all_rpc_clients()


def test_enroll_rejects_bad_keys_and_an_unbound_dispatcher(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    app, _ = _app(tmp_path, _free_http_port())
    http = TestClient(app)  # no lifespan: the RPC dispatcher is not serving
    public, _ = zmq.curve_keypair()
    bad = http.post(curve.ENROLL_PATH, json={"client_pub": "short"})
    assert bad.status_code == 400
    unbound = http.post(curve.ENROLL_PATH, json={"client_pub": public.decode()})
    assert unbound.status_code == 503
    assert not curve.ALLOWED.callback("*", public)


@pytest.mark.asyncio
async def test_recent_enroll_failure_sends_the_call_straight_to_https(
    tmp_path, monkeypatch
):
    tls_env(monkeypatch, make_pki(tmp_path))
    port = _free_http_port()
    rpc_port = derive_rpc_port(port)
    app, hits = _app(tmp_path, port)
    served = await _serve_tls(app, port)
    try:
        # As if an enrollment with this peer failed a moment ago.
        curve._ENROLL_BACKOFF[(HOST, rpc_port)] = curve.monotonic() + 60.0
        result = await async_private_dispatcher(
            "SRV", HOST, port, "ping", params_dict={"x": 4}
        )
        assert result == ({"pong": 4}, ErrorCodes.none)
        assert hits["/ping"] == 1  # served over HTTPS
        assert hits[curve.ENROLL_PATH] == 0  # no enrollment round trip
    finally:
        await served.stop()
        await aclose_all_rpc_clients()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_rpc_enroll_route.py -q`
Expected: `test_no_enroll_route_when_tls_off` passes. The others FAIL: `assert '/_rpc_enroll' in {...}` fails, or calls time out because the ROUTER is plain.

- [ ] **Step 3: Implement the route and the CURVE ROUTER in `server_api.py`**

Replace the imports:

```python
import zmq
from fastapi import FastAPI

from helao.core.models.machine import MachineModel
from helao.core.rpc import RPCDispatcher, derive_rpc_port
from helao.helpers import config_loader
from helao.helpers import helao_logging as logging
```

with:

```python
import zmq
from fastapi import Body, FastAPI, HTTPException

from helao.core.models.machine import MachineModel
from helao.core.rpc import RPCDispatcher, derive_rpc_port
from helao.core.rpc.curve import ALLOWED, ENROLL_PATH, z85_key
from helao.helpers import config_loader
from helao.helpers import helao_logging as logging
from helao.helpers.tls import tls_enabled
```

Replace everything from `        self.rpc_dispatcher = RPCDispatcher(server_key=helao_srv)` through the end of `_rpc_shutdown` (`            await self.rpc_dispatcher.close()`) with:

```python
        self.rpc_dispatcher = RPCDispatcher(server_key=helao_srv)

        if tls_enabled():

            @self.post(ENROLL_PATH, include_in_schema=False)
            async def _rpc_enroll(client_pub: str = Body(..., embed=True)) -> dict:
                """Admit ``client_pub`` to RPC; return this server's CURVE key.

                Reached only over mTLS (uvicorn requires a client cert), and
                never mirrored into the RPC dispatcher (see _rpc_startup).
                """
                try:
                    key = z85_key(client_pub)
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                server_pub = self.rpc_dispatcher.curve_public
                if server_pub is None:
                    raise HTTPException(
                        status_code=503, detail="RPC dispatcher is not serving"
                    )
                ALLOWED.add(key)
                return {"server_pub": server_pub.decode("ascii")}

        @self.on_event("startup")
        async def _rpc_startup():
            # Walk registered routes and mirror every POST handler into the
            # dispatcher.  We do this at startup because FastAPI's @post()
            # decorator delegates through self.router (not self.add_api_route),
            # so an override at the app level would not catch them.
            #
            # Action routes (path "/<server_key>/...") are included too; an
            # ActionHost sets ``rpc_dispatcher.admit`` so they go through the
            # same ActionAdmission (queue / repeat-uuid) as the HTTP
            # middleware.  Other routes, e.g. ``update_status``, skip it.
            # ``/_rpc_enroll`` is left out: enrollment must arrive over mTLS.
            from fastapi.routing import APIRoute  # local to avoid import order issues

            for route in self.routes:
                if (
                    isinstance(route, APIRoute)
                    and "POST" in route.methods
                    and route.path != ENROLL_PATH
                ):
                    self.rpc_dispatcher.register(route.path, route.endpoint)

            # Bind the ROUTER to the configured host so the RPC socket only
            # listens on the intended interface.  libzmq's
            # ``bind(tcp://<host>:port)`` resolves the name and binds a single
            # concrete address; when that address is not a currently-assigned
            # local interface (e.g. a config host set to the machine's FQDN whose
            # DNS record points at an IPv6/stale address) the bind fails with
            # ``Address not available`` (WSAEADDRNOTAVAIL on Windows) even though
            # uvicorn tolerates the same host (asyncio binds every resolved
            # addrinfo; ZMQ does not).  Only in that failure case do we fall back
            # to the ``0.0.0.0`` wildcard — which listens on all interfaces — and
            # emit a warning so the wider exposure is visible.  In TLS mode both
            # binds serve CURVE, so unenrolled peers get no reply on either.
            rpc_host = self.server_cfg["host"]
            rpc_port = derive_rpc_port(self.server_cfg["port"])
            curve = tls_enabled()
            try:
                await self.rpc_dispatcher.serve(
                    host=rpc_host, port=rpc_port, curve=curve
                )
            except (zmq.error.ZMQError, OSError) as exc:
                logging.LOGGER.warning(
                    f"RPC dispatcher could not bind to configured host "
                    f"{rpc_host!r} on port {rpc_port} ({exc}); falling back to "
                    f"the 0.0.0.0 wildcard, which listens on ALL local "
                    f"interfaces. Restrict access with a firewall if this host "
                    f"is on an untrusted network."
                )
                await self.rpc_dispatcher.serve(
                    host="0.0.0.0", port=rpc_port, curve=curve
                )

        @self.on_event("shutdown")
        async def _rpc_shutdown():
            await self.rpc_dispatcher.close()
```

Note: `tls_enabled()` reads the env or `config_loader.CONFIG`, not the injected `helao_cfg`. In production they are the same dict. Tests turn TLS on through `tls_env`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_rpc_enroll_route.py helao/core/tests/test_rpc_curve_clients.py helao/core/tests/test_rpc_curve_enroll.py helao/core/tests/test_rpc_curve_server.py helao/hexagon/tests/test_action_admission.py -q`
Expected: all pass.

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -c "from helao.core.tests.unit_test_config_seam import config_seam_unit_test as t; raise SystemExit(0 if t() else 1)"`
Expected: exit 0.

- [ ] **Step 5: Format and commit**

```bash
black helao/helpers/server_api.py helao/core/tests/test_rpc_enroll_route.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/helpers/server_api.py helao/core/tests/test_rpc_enroll_route.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(rpc): /_rpc_enroll over mTLS and CURVE ROUTER in TLS mode"
```

---

### Task 5: Runners under TLS: plaintext RPC on loopback, plus the parity sweep

**Files:**
- Modify: `helao/core/rpc/curve.py` (`rpc_connect`)
- Modify: `helao/core/rpc/zmq_rpc.py` (`RPCClient.__init__`, `_ensure_started`, `call`)
- Modify: `helao/helpers/dispatcher.py` (`_RPC_CLIENTS`, `_get_rpc_client`, `async_private_dispatcher`)
- Modify: `helao/hexagon/app/action_host.py:554-615` (`send_statuspackage`, `send_nbstatuspackage`, new `_is_runner`)
- Modify: `helao/core/runners/micro_orch.py:158-164` (`__init__`, host)
- Modify: `helao/ui/reflex/runner_registry.py` (`PushIngest.rpc`)
- Modify: `helao/core/tests/test_plaintext_url_guard.py` (reason text of the `curve.py` entry)
- Test: `helao/core/tests/test_rpc_runner_loopback.py`

**How a client knows its target is a runner.** Nothing marks runner endpoints today except one invariant: a runner's key is never a server key in the station config. `launch.py` `main()` refuses `--key` values that are in `world_cfg["servers"]`, and `RunnerRegistry.reserve()` answers 409 for them. So:
- An action server treats a status subscriber as a runner when `client_servkey not in self.helao_cfg["servers"]`. Subscribers reach it through `attach_client(client_servkey, client_host, client_port)`, and `MicroOrch.attach_to` sends its own key.
- `PushIngest.rpc` only ever targets runners.
- The orchestrator dispatch paths never target runners and stay unchanged.

**Interfaces:**
- Consumes: Tasks 1-4.
- Produces:
  - `curve.rpc_connect(sock: zmq.Socket, host: str, port: int, *, loopback: bool = False) -> None`. With `loopback=True` and TLS on, it connects plaintext to `tcp://127.0.0.1:<port>` (no CURVE options, never raises `EnrollError`). With TLS off, `loopback` changes nothing.
  - `RPCClient(host: str, port: int, default_timeout: float = 5.0, *, loopback: bool = False)`, with attribute `loopback`. A loopback client never enrolls and never drops its key on a timeout.
  - `dispatcher.async_private_dispatcher(..., loopback_rpc: bool = False)`. The RPC client cache key becomes `(host, port, loopback)`.
  - `ActionHost._is_runner(self, client_servkey: str) -> bool`
  - `MicroOrch.host` is `"127.0.0.1"` when `world_cfg.get("tls")` is truthy. That address is bound and also advertised via `attach_client` and `feed_config()`.

- [ ] **Step 1: Write the failing tests**

Create `helao/core/tests/test_rpc_runner_loopback.py`:

```python
"""Runners under TLS: plaintext RPC on 127.0.0.1 only (TLS phase 3)."""

import pytest
import zmq

from helao.core.error import ErrorCodes
from helao.core.rpc import curve, derive_rpc_port
from helao.core.runners.micro_orch import MicroOrch
from helao.core.tests.test_rpc_curve_enroll import _reset_curve_state, _tls_off
from helao.core.tests.tls_fixtures import make_pki, tls_env
from helao.core.tests.unit_test_micro_orch import _free_port
from helao.helpers.dispatcher import aclose_all_rpc_clients
from helao.hexagon.tests.test_action_middleware import _host
from helao.ui.reflex.runner_registry import PushIngest

#: Only its truthiness matters to MicroOrch; the process TLS comes from tls_env.
TLS_BLOCK = {"ca": "ca.pem", "cert": "host.pem", "key": "host.key"}


@pytest.fixture(autouse=True)
def _fresh_curve_state():
    yield
    _reset_curve_state()


def _orch(root: str, host: str, tls: bool) -> MicroOrch:
    world_cfg: dict = {"root": root, "servers": {}}
    if tls:
        world_cfg["tls"] = dict(TLS_BLOCK)
    orch = MicroOrch(
        server_key="micro",
        host=host,
        port=_free_port(),
        world_cfg=world_cfg,
        default_timeout=3.0,
    )
    orch.group_urls = []  # no /group feed in these tests
    return orch


def _no_enroll(monkeypatch) -> None:
    async def boom(*args):
        raise AssertionError("a runner client tried to enroll")

    monkeypatch.setattr(curve, "ensure_enrolled", boom)


class _FakeSock:
    def __init__(self):
        self.connected: list = []

    def connect(self, endpoint: str) -> None:
        self.connected.append(endpoint)


def test_loopback_connect_keeps_the_host_when_tls_off(monkeypatch):
    _tls_off(monkeypatch)
    sock = _FakeSock()
    curve.rpc_connect(sock, "10.1.2.3", 45999, loopback=True)  # type: ignore[arg-type]
    assert sock.connected == ["tcp://10.1.2.3:45999"]


def test_loopback_connect_is_plain_127_0_0_1_in_tls_mode(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    sock = _FakeSock()
    curve.rpc_connect(sock, "10.1.2.3", 45999, loopback=True)  # type: ignore[arg-type]
    assert sock.connected == ["tcp://127.0.0.1:45999"]
    assert not hasattr(sock, "curve_serverkey")


def test_runner_keeps_its_host_when_tls_off(tmp_path):
    orch = _orch(str(tmp_path), "192.0.2.10", tls=False)
    assert orch.host == "192.0.2.10"


@pytest.mark.asyncio
async def test_runner_rpc_binds_only_loopback_plaintext_in_tls_mode(
    tmp_path, monkeypatch
):
    tls_env(monkeypatch, make_pki(tmp_path))
    orch = _orch(str(tmp_path / "root"), "0.0.0.0", tls=True)
    await orch.start()
    try:
        assert orch.host == "127.0.0.1"
        rpc_port = derive_rpc_port(orch.port)
        assert orch.dispatcher._endpoint == f"tcp://127.0.0.1:{rpc_port}"
        assert orch.dispatcher.curve_public is None
        assert orch.dispatcher._socket is not None
        assert orch.dispatcher._socket.getsockopt(zmq.MECHANISM) == zmq.NULL
        assert orch.feed_config()["host"] == "127.0.0.1"
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_status_push_to_a_runner_works_in_tls_mode(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    _no_enroll(monkeypatch)
    orch = _orch(str(tmp_path / "root"), "0.0.0.0", tls=True)
    await orch.start()
    host = _host()  # an ActionHost whose config has only "SIM"
    try:
        assert host._is_runner("micro") and not host._is_runner("SIM")
        response, error_code = await host.send_statuspackage(
            client_servkey="micro", client_host=orch.host, client_port=orch.port
        )
        assert (response, error_code) == (True, ErrorCodes.none)
        assert "SIM" in orch.server_estop  # _on_update_status ran
    finally:
        await orch.stop()
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_status_push_to_a_runner_tls_off_is_unchanged(tmp_path, monkeypatch):
    _tls_off(monkeypatch)
    _no_enroll(monkeypatch)
    orch = _orch(str(tmp_path / "root"), "127.0.0.1", tls=False)
    await orch.start()
    host = _host()
    try:
        response, error_code = await host.send_statuspackage(
            client_servkey="micro", client_host=orch.host, client_port=orch.port
        )
        assert (response, error_code) == (True, ErrorCodes.none)
    finally:
        await orch.stop()
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_registry_fetch_from_a_runner_works_in_tls_mode(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    _no_enroll(monkeypatch)
    orch = _orch(str(tmp_path / "root"), "0.0.0.0", tls=True)
    await orch.start()
    ingest = PushIngest("inst-1")
    try:
        cfg = orch.feed_config()
        client = ingest.rpc(cfg["host"], cfg["rpc_port"])
        assert client.loopback
        got = await client.call("get_object", kind="action", uuid="not-a-uuid")
        assert got is None
    finally:
        await ingest.aclose()
        await orch.stop()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_rpc_runner_loopback.py -q`
Expected: FAIL. The `rpc_connect` tests raise `TypeError: rpc_connect() got an unexpected keyword argument 'loopback'`, the `AttributeError` for `_is_runner` and `loopback` follows, and `orch.host == "127.0.0.1"` fails. `test_runner_keeps_its_host_when_tls_off` and `test_status_push_to_a_runner_tls_off_is_unchanged` already pass.

- [ ] **Step 3: `rpc_connect(loopback=)` and `RPCClient(loopback=)`**

In `helao/core/rpc/curve.py`, replace the whole `rpc_connect` function with:

```python
def rpc_connect(
    sock: zmq.Socket, host: str, port: int, *, loopback: bool = False
) -> None:
    """Connect an RPC client socket to ``host:port`` (the RPC port).

    TLS off: the plain connect, as before (``loopback`` changes nothing).
    TLS on: CURVE with this process's keypair and the enrolled server key, so
    enroll first. ``loopback=True`` marks a runner target: runners have no
    HTTPS server to enroll through, so in TLS mode they serve plain RPC on
    127.0.0.1 only, and the connect goes there, plaintext, never off-host.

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
```

In `helao/core/rpc/zmq_rpc.py`, `RPCClient`:

Replace

```python
    def __init__(self, host: str, port: int, default_timeout: float = 5.0) -> None:
        """Configure the peer and per-call default timeout.

        Args:
            host: Host of the target RPC dispatcher.
            port: Its RPC port (``derive_rpc_port(http_port)``).
            default_timeout: Seconds to wait for a reply when ``call`` is
                invoked without an explicit timeout.
        """
        self.host = host
        self.port = port
        self.default_timeout = default_timeout
        self._socket: Optional[zmq.asyncio.Socket] = None
```

with

```python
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
```

Replace

```python
            if tls_enabled():
                await rpc_curve.ensure_enrolled(self.host, self.port)
            ctx = zmq.asyncio.Context.instance()
            sock = ctx.socket(zmq.DEALER)
            sock.setsockopt(zmq.LINGER, 0)
            try:
                rpc_curve.rpc_connect(sock, self.host, self.port)
```

with

```python
            if tls_enabled() and not self.loopback:
                await rpc_curve.ensure_enrolled(self.host, self.port)
            ctx = zmq.asyncio.Context.instance()
            sock = ctx.socket(zmq.DEALER)
            sock.setsockopt(zmq.LINGER, 0)
            try:
                rpc_curve.rpc_connect(
                    sock, self.host, self.port, loopback=self.loopback
                )
```

Replace

```python
        except asyncio.TimeoutError:
            self._pending.pop(req_id, None)
            if tls_enabled():
```

with

```python
        except asyncio.TimeoutError:
            self._pending.pop(req_id, None)
            if tls_enabled() and not self.loopback:
```

- [ ] **Step 4: Route runner targets through `loopback`**

`helao/helpers/dispatcher.py`. Replace

```python
_RPC_CLIENTS: dict[tuple[str, int], RPCClient] = {}
```

with

```python
_RPC_CLIENTS: dict[tuple[str, int, bool], RPCClient] = {}
```

Replace the whole `_get_rpc_client` function with:

```python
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
    key = (host, port, loopback)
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
```

In `async_private_dispatcher`, replace the signature tail

```python
    timeout: int = 60,
    retries: int = 5,
) -> tuple:
    """Call a private (non-action) endpoint on a peer server with RPC-then-HTTP fallback.
```

with

```python
    timeout: int = 60,
    retries: int = 5,
    loopback_rpc: bool = False,
) -> tuple:
    """Call a private (non-action) endpoint on a peer server with RPC-then-HTTP fallback.
```

In its docstring, after the line `        retries: Maximum HTTP retry attempts before giving up.`, add:

```python
        loopback_rpc: The peer is a runner: in TLS mode its RPC is plaintext
            on 127.0.0.1 and is never enrolled with.
```

Replace its `        client = await _get_rpc_client(host, port)` with `        client = await _get_rpc_client(host, port, loopback_rpc)`. The action dispatcher calls `_get_rpc_client(act_addr, act_port)` and keeps the default.

`helao/hexagon/app/action_host.py`. In `send_statuspackage` replace

```python
            json_dict=json_dict,
            retries=1,  # every caller retries; nested, 5 x 5 stalled ~25 min
        )
```

with

```python
            json_dict=json_dict,
            retries=1,  # every caller retries; nested, 5 x 5 stalled ~25 min
            loopback_rpc=self._is_runner(client_servkey),
        )
```

In `send_nbstatuspackage` replace

```python
            json_dict=json_dict,
            retries=1,  # send_nonblocking_status retries
        )
```

with

```python
            json_dict=json_dict,
            retries=1,  # send_nonblocking_status retries
            loopback_rpc=self._is_runner(client_servkey),
        )
```

Insert this method directly above `    async def send_statuspackage(`:

```python
    def _is_runner(self, client_servkey: str) -> bool:
        """True when a status subscriber is a runner, not a config server.

        A runner's key is never a server key in the config: the runner
        launcher refuses one and the Reflex registry reserves them. In TLS
        mode a runner serves plaintext RPC on 127.0.0.1 only, so pushes to it
        go there with no CURVE and no enrollment.
        """
        return client_servkey not in (self.helao_cfg.get("servers") or {})

```

`helao/core/runners/micro_orch.py`, in `MicroOrch.__init__`, replace

```python
        self.server_key = server_key
        self.host = host
```

with

```python
        self.server_key = server_key
        # TLS mode: a runner has no HTTPS server to enroll CURVE keys through,
        # so its RPC stays plaintext and bound to loopback (TLS phase 3). The
        # host is also what attach_client and the /group feed advertise.
        self.host = "127.0.0.1" if (world_cfg or {}).get("tls") else host
```

`helao/ui/reflex/runner_registry.py`, in `PushIngest.rpc`, replace

```python
            self._rpc = RPCClient(host, port, default_timeout=RPC_TIMEOUT_S)
```

with

```python
            # Always a runner: plaintext 127.0.0.1 in TLS mode.
            self._rpc = RPCClient(
                host, port, default_timeout=RPC_TIMEOUT_S, loopback=True
            )
```

`helao/core/tests/test_plaintext_url_guard.py`: `curve.py` still has exactly one `tcp://` literal (`f"tcp://{host}:{port}"`), so the count stays 1. Change the entry's reason to `rpc_connect: the one ZMQ RPC client connect; CURVE when TLS is on, except runner targets (loopback=True), which are plaintext to 127.0.0.1`. The runner bind goes through `RPCDispatcher.serve` (`zmq_rpc.py`'s existing count, unchanged), so no other entry moves. If the guard reports a different count for any file, stop and report it.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_rpc_runner_loopback.py helao/core/tests/test_rpc_enroll_route.py helao/core/tests/test_rpc_curve_clients.py helao/core/tests/test_rpc_curve_enroll.py helao/core/tests/test_rpc_curve_server.py helao/core/tests/test_plaintext_url_guard.py helao/core/tests/test_micro_orch_group_state.py helao/core/tests/test_micro_orch_stop.py helao/core/tests/test_runner_registry.py helao/hexagon/tests/test_action_admission.py helao/hexagon/tests/test_action_middleware.py -q`
Expected: all pass.

- [ ] **Step 6: TLS-off parity sweep against the Task 1 baseline**

Run as two separate background commands:

```bash
D="$CLAUDE_JOB_DIR/tls3-after"; mkdir -p "$D"
( cd /mnt/STORAGE/repos/helao/helao-async && PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python run_tests.py > "$D/run.log" 2>&1; echo $? > "$D/done" )
```

```bash
D="$CLAUDE_JOB_DIR/tls3-after"; B="$CLAUDE_JOB_DIR/tls3-baseline"; for i in $(seq 1 720); do [ -f "$D/done" ] && break; sleep 15; done; echo "rc=$(cat "$D/done" 2>/dev/null || echo TIMEOUT)"; awk '$1 ~ /^(FAIL|TIMEOUT)$/ && $2 !~ /^[0-9]+$/ {print $1, $2}' "$D/run.log" | sort -u > "$D/failing.txt"; diff "$B/failing.txt" "$D/failing.txt" && echo PARITY-OK
```

Expected: `PARITY-OK`. Escalate any added or removed line; do not fix it silently. The five new test files must show as `PASS` in `$D/run.log`: `grep -E 'test_rpc_(curve_server|curve_enroll|curve_clients|enroll_route|runner_loopback)' "$D/run.log"`.

- [ ] **Step 7: Format and commit**

```bash
black helao/core/rpc/curve.py helao/core/rpc/zmq_rpc.py helao/helpers/dispatcher.py helao/hexagon/app/action_host.py helao/core/runners/micro_orch.py helao/ui/reflex/runner_registry.py helao/core/tests/test_plaintext_url_guard.py helao/core/tests/test_rpc_runner_loopback.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/core/rpc/curve.py helao/core/rpc/zmq_rpc.py helao/helpers/dispatcher.py helao/hexagon/app/action_host.py helao/core/runners/micro_orch.py helao/ui/reflex/runner_registry.py helao/core/tests/test_plaintext_url_guard.py helao/core/tests/test_rpc_runner_loopback.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(rpc): runners keep plaintext RPC on loopback in TLS mode"
```

---

## Self-review notes

- Spec coverage:
  - Ephemeral server keypair and CURVE ROUTER: Task 1.
  - ZAP callback allow-set with LRU 1024: Task 1.
  - `/_rpc_enroll` registered only with TLS on and excluded from RPC: Task 4.
  - Process-wide client keypair, `(host, port)` cache and enroll on a miss (async and sync): Task 2.
  - `rpc_connect` used by every builder: Tasks 2-3.
  - On a timeout, drop the key; HTTPS serves that call and the next call re-enrolls: Tasks 3-4.
  - Failed enrollment falls back to HTTPS and is logged once: Tasks 2 and 4.
  - `0.0.0.0` fallback kept, with its warning: Task 4.
  - TLS-off parity: Task 3 and Task 5 tests, Task 5 sweep.
  - Section 6 ZMQ tests:
    - unenrolled client gets no reply (Task 1, raw) and the dispatcher falls back to HTTPS (Task 4);
    - enrolled client works (Task 4);
    - restart makes the client re-enroll (Task 4);
    - `/_rpc_enroll` is not reachable over RPC (Task 4);
    - LRU eviction (Task 1);
    - TLS off is unchanged (Tasks 1, 3 and 4).
- Failed-enrollment cache (60 s, no I/O while it is open): Task 2 unit test, Task 4 dispatcher test.
- Runners under TLS (user decision): loopback plaintext on 127.0.0.1, with no CURVE and no enrollment for runner targets: Task 5.
  - The runner binds only on loopback.
  - Status push works, and the TLS-off push is unchanged.
  - The registry fetch works.
  - `rpc_connect` sends `loopback` targets to 127.0.0.1 with TLS on and to the given host with TLS off.
- Residual risk: a status subscriber from another config on this host is treated as a runner (its key is not in this config). Its CURVE ROUTER then ignores the plaintext push, and the push degrades to the HTTPS fallback.
- Keypair scope: the spec says per process; the plan makes one per `RPCDispatcher.serve`. Production runs one dispatcher per server process, so the behaviour is the same, and the restart test can run in a single process.
