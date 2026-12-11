# TLS Phase 2: HTTP and WebSocket Servers and Clients Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** With a `tls:` block (or `HELAO_TLS_*`), every FastAPI, Bokeh and plate-aligner listener requires mTLS and every helao HTTP/WS client in scope speaks `https`/`wss` with the lab CA and its own certificate; with no `tls:` block nothing changes.

**Architecture:** Listeners take their TLS settings from phase 1's `helao/helpers/tls.py` (`uvicorn_kwargs()`, `server_context()`); clients build URLs with `http_url`/`ws_url` and pass `client_context()`/`requests_kwargs()`. The dispatcher's per-call httpx clients become pooled clients, one per (event loop, timeout) and per (thread, timeout), in both modes. An AST sweep, modelled on `helao/core/tests/test_palette.py`, fails on any new plaintext URL builder.

**Tech Stack:** Python 3.14, httpx 0.29, uvicorn 0.55, Bokeh 3.10 / Tornado 6.6, websockets 17.4, requests 2.34, pytest + pytest-asyncio 1.5.

**Spec:** `docs/superpowers/specs/2026-12-11-tls-encryption-design.md` (sections 2, 3 "HTTP and WebSocket", "Pooled httpx clients", "Regression guard", 5, 6).

**Contract:** `/home/dan/.claude/jobs/69f3ae96/tmp/tls_contract.md` (binding). Phase 1 provides `helao/helpers/tls.py`, `helao/helpers/helao_ca.py` and `helao/core/tests/tls_fixtures.py` with exactly the contract's names. This plan consumes them and never redefines them.

## Global Constraints

- "If the block is absent, TLS is off and every code path matches today's." With no `tls:` block, the full `run_tests.py` sweep must fail exactly the same set of tests as the baseline (Task 1 and Task 9).
- `helao/helpers/tls.py` is "the only place that reads TLS settings". Consume `tls_settings`, `reset_tls_cache`, `tls_enabled`, `server_context`, `client_context`, `uvicorn_kwargs`, `requests_kwargs`, `http_url`, `ws_url` as the contract defines them. Do not redefine or wrap them under the same names.
- "Clients always verify hostnames." Never pass `verify=False`, `check_hostname=False` or `CERT_NONE`.
- Servers: `uvicorn.Config(..., **uvicorn_kwargs())`; Bokeh `Server(..., http_server_kwargs={"ssl_options": server_context()})`. "`allow_websocket_origin` is unchanged."
- Pooled clients, per contract: `async def get_http_client(timeout: httpx.Timeout) -> httpx.AsyncClient` (per running loop and timeout), `def get_sync_http_client(timeout: httpx.Timeout) -> httpx.Client` (per thread and timeout), both in `helao/helpers/dispatcher.py`, closed by the existing `aclose_all_rpc_clients()` / `close_all_sync_rpc_clients()`. "Callers must NOT use `async with` on the returned client." "Pooling applies in both modes, so there is a single code path."
- `requests` calls in `launch.py` "are rare control calls, so they stay per-call": `**requests_kwargs()` plus `http_url`.
- Out of scope: the Reflex runner feed and Reflex backend/deploy URLs (phase 4) and every `tcp://` ZMQ endpoint (phase 3). The AST guard lists those sites with "removed in phase 3/4".
- "Handshake failures on the server side keep uvicorn's and Tornado's default logging. helao adds no per-connection log line."
- Tests: "binds `127.0.0.1` on ephemeral ports, and builds a throwaway CA in `tmp_path`", always through `tls_fixtures.make_pki(tmp_path)` / `tls_env(monkeypatch, pki)`. Any test that turns TLS on must call `reset_tls_cache()` at teardown, so the cached settings do not leak into the next test of the same process (pytest-xdist runs many files per process).
- This repo is a public remote: never name a private deployment (any `helao/deploy/*` other than `base`, `test`, `hte`) in a tracked file. Private-deployment call sites are converted in their own repos.
- `hte` is a separate git repository at `helao/deploy/hte` (branch `main`). Its changes get their own commit, made with `git -C helao/deploy/hte`.
- This phase adds three names to phase 1's `helao/helpers/tls.py` (user decision): `startup_banner() -> str | None`, `explain_tls_error(exc: BaseException, host: str, port: int) -> str`, and the context manager `tls_hint(host, port)`. It does not change any phase-1 function. `cryptography` is imported lazily inside `startup_banner`.
- Pooled POSTs keep `read=None` (spec: an action holds its POST open). A peer host that dies without FIN/RST hangs the call; groups split across hosts are a non-goal (user decision), and the code says so in a `# ponytail:` comment.
- Every git call uses `git -C <repo>`. Never `git stash`. Commits are made by the main session after user approval; the commit steps below are the exact commands it runs.
- Text file IO uses `encoding="utf-8"`.
- Never read or write `/mnt/wd4`, `/mnt/k`, `/mnt/st2`, `/mnt/i`, `/mnt/j`. The parity sweeps set `HELAO_SOURCES_ROOT` to a tmp path.
- Run tests from the repo root as `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest <file> -q`. Run `black` on the changed files right before every commit.

## Review Focus

1. A pooled keep-alive connection that sits idle for about uvicorn's 5 s keep-alive must not turn an action POST into "sent, outcome unknown" (which the dispatcher never retries). The client must expire idle connections before the server closes them. Test: Task 2 `test_pooled_keepalive_expires_before_uvicorns`.
2. A process that calls `asyncio.run` more than once (`unit_test_dispatcher.py`, scripts, notebooks) must not be handed a client bound to an earlier, closed loop. Test: Task 2 `test_a_new_event_loop_gets_its_own_client`.
3. Bokeh document threads that call `private_dispatcher` at the same time must each get their own sync client, and `close_all_sync_rpc_clients()` must close all of them. Test: Task 2 `test_sync_clients_are_per_thread_and_closed_by_close_all`.
4. An off-host script that has no `HELAO_TLS_*` set and calls `http://` on a TLS station must fail quickly with a transport error, and must not hang. Test: Task 3 `test_a_plaintext_client_fails_fast_on_a_tls_port`.
5. With TLS off, the WebSocket clients must still connect to `ws://`. websockets raises `ValueError` when an SSL context is passed with a `ws://` URI. Test: Task 4 `test_ws_subscriber_reads_a_frame[False]` and `test_ws_sync_client_reads_a_frame[False]`.

---

## File map

| File | Change | Task |
|---|---|---|
| `helao/helpers/dispatcher.py` | pooled clients, TLS client context, `http_url` | 2 |
| `helao/helpers/yml_tools.py` | `yml_finisher` uses the pool and `http_url` | 2 |
| `helao/core/tests/test_dispatcher_pool.py` | new | 2 |
| `fast_launcher.py` | `make_uvicorn_config` with `**uvicorn_kwargs()` | 3 |
| `helao/hexagon/app/ui_host.py` | `bokeh_tls_kwargs()`; plate aligner `Server` uses it | 3 |
| `bokeh_launcher.py` | `Server(**bokeh_tls_kwargs())`; browser URL via `http_url` | 3 |
| `helao/core/tests/test_tls_listeners.py` | new (FastAPI matrix) | 3 |
| `helao/hexagon/tests/test_app_ui_host_tls.py` | new (Bokeh matrix) | 3 |
| `helao/helpers/ws_utils.py` | `ws_url` + `ssl=client_context()` | 4 |
| `helao/ui/bokeh/vis_subscriber.py`, `helao/ui/reflex/ingest.py` | `ws_url` | 4 |
| `helao/core/models/action.py` | `ActionModel.url` via `http_url` | 4 |
| 6 Bokeh `/docs` link builders (parent repo) | `http_url` | 4 |
| `helao/core/tests/test_tls_ws_clients.py` | new | 4 |
| `launch.py` | `requests` calls via `http_url` + `requests_kwargs()`; CONFIG installed when `tls:` is set | 5 |
| `helao/core/tests/test_launch_tls.py` | new | 5 |
| `hte`: `servers/sample/bokeh/sample_vis.py` + 4 `/docs` link builders | `ssl=`, `http_url` | 6 |
| `hte`: `tests/test_sample_vis_tls.py` | new | 6 |
| `helao/helpers/tls.py` | add `startup_banner`, `explain_tls_error`, `tls_hint` | 7 |
| `fast_launcher.py`, `bokeh_launcher.py`, `helao/hexagon/app/ui_host.py` | log `startup_banner()` once at startup | 7 |
| `helao/helpers/dispatcher.py`, `helao/helpers/yml_tools.py`, `helao/helpers/ws_utils.py` | wrap client calls in `tls_hint` | 7 |
| `helao/core/tests/test_tls_diagnostics.py`, `helao/hexagon/tests/test_ui_host_tls_banner.py` | new | 7 |
| `helao/core/tests/test_plaintext_url_guard.py` | new AST guard | 8 |

---

### Task 1: Capture the TLS-off baseline

Run this before any phase-2 change, on top of the merged phase 1. Nothing is committed.

**Files:** none in the repo. Output goes to `/home/dan/.claude/jobs/69f3ae96/tmp/tls-phase2-parity/`.

**Interfaces:**
- Consumes: nothing.
- Produces: `before.files` (failing/timeout files) and `before.tests` (failing test ids) for Task 9.

- [ ] **Step 1: Record nested-repo WIP so a baseline failure is not blamed on phase 2 later**

```bash
D=/home/dan/.claude/jobs/69f3ae96/tmp/tls-phase2-parity
mkdir -p "$D" /tmp/claude-1000/tls-phase2-sources
R=/mnt/STORAGE/repos/helao/helao-async
git -C "$R" status --short > "$D/wip-before.txt"
for r in "$R"/helao/deploy/*/; do [ -d "$r/.git" ] && echo "$r $(git -C "$r" branch --show-current) $(git -C "$r" status --short | wc -l)"; done >> "$D/wip-before.txt"
cat "$D/wip-before.txt"
```

Expected: a short list. If any nested repo has uncommitted files, note it in the report. Do not stash or revert them.

- [ ] **Step 2: Start the sweep (background command 1)**

```bash
D=/home/dan/.claude/jobs/69f3ae96/tmp/tls-phase2-parity
( cd /mnt/STORAGE/repos/helao/helao-async && env -u HELAO_TLS_CA -u HELAO_TLS_CERT -u HELAO_TLS_KEY HELAO_SOURCES_ROOT=/tmp/claude-1000/tls-phase2-sources PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python run_tests.py > "$D/before.log" 2>&1; echo $? > "$D/before.done" )
```

- [ ] **Step 3: Start the watcher (background command 2, a separate command)**

```bash
D=/home/dan/.claude/jobs/69f3ae96/tmp/tls-phase2-parity
for i in $(seq 1 720); do [ -f "$D/before.done" ] && break; sleep 15; done; echo "rc=$(cat "$D/before.done" 2>/dev/null || echo TIMEOUT)"; tail -5 "$D/before.log"
```

Do not detect the end with `pgrep -f`. When the watcher fires, go to Step 4 at once.

- [ ] **Step 4: Extract the failing sets**

```bash
D=/home/dan/.claude/jobs/69f3ae96/tmp/tls-phase2-parity
grep -E '^  (FAIL|TIMEOUT) ' "$D/before.log" | awk '$2 ~ /\.py$/ {print $1, $2}' | sort > "$D/before.files"
grep -E '^ +(FAILED|ERROR) ' "$D/before.log" | awk '{print $1, $2}' | sort > "$D/before.tests"
wc -l "$D/before.files" "$D/before.tests"; cat "$D/before.files"
```

Expected: both files exist. They may be empty. Report their counts.

---

### Task 2: Pooled httpx clients and the TLS client context

**Files:**
- Modify: `helao/helpers/dispatcher.py` (imports :19-37, `_client_kwargs`/`_ssl_context` :41-62, after `_RPC_PROBE_TIMEOUT` :116, `aclose_all_rpc_clients` :165-173, HTTP fallback :251-289, :388-422, `close_all_sync_rpc_clients` :470-478, `private_dispatcher` HTTP :528-554, `check_endpoint` :569-571)
- Modify: `helao/helpers/yml_tools.py:221-241`
- Test: `helao/core/tests/test_dispatcher_pool.py` (new)

**Interfaces:**
- Consumes: `helao.helpers.tls.client_context() -> ssl.SSLContext | None`, `http_url(host, port, path) -> str`, `reset_tls_cache()`, `uvicorn_kwargs() -> dict`; `helao.core.tests.tls_fixtures.make_pki(tmp_path) -> dict`, `tls_env(monkeypatch, pki) -> None`.
- Produces (contract): `async def get_http_client(timeout: httpx.Timeout) -> httpx.AsyncClient` and `def get_sync_http_client(timeout: httpx.Timeout) -> httpx.Client`, both exported from `helao.helpers.dispatcher`. `aclose_all_rpc_clients()` closes the current loop's pooled clients. `close_all_sync_rpc_clients()` closes every pooled sync client. Private: `dispatcher._client_kwargs(timeout) -> dict` now carries `"limits"`; `dispatcher._ssl_context()` returns `client_context()` when TLS is on.

- [ ] **Step 1: Write the failing tests**

Create `helao/core/tests/test_dispatcher_pool.py`:

```python
"""Pooled httpx clients in the dispatcher (TLS spec section 3, "Pooled httpx clients").

One AsyncClient per (running loop, timeout profile) and one sync Client per
(thread, timeout profile), in both TLS modes, so a TLS handshake is paid once
per peer and not once per call.
"""

import asyncio
import socket
import threading

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from helao.core.error import ErrorCodes
from helao.core.models.machine import MachineModel
from helao.core.rpc import RPCError
from helao.core.tests.tls_fixtures import make_pki, tls_env
from helao.helpers import dispatcher
from helao.helpers.dispatcher import (
    aclose_all_rpc_clients,
    async_action_dispatcher,
    close_all_sync_rpc_clients,
    get_http_client,
    get_sync_http_client,
)
from helao.helpers.premodels import Action
from helao.helpers.tls import client_context, reset_tls_cache, uvicorn_kwargs
from helao.helpers.yml_tools import yml_finisher

SERVER = "SIM"
ACTION = "noop"
_TLS_VARS = ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY")


@pytest.fixture(autouse=True)
def _fresh_tls_and_pools():
    reset_tls_cache()
    yield
    close_all_sync_rpc_clients()
    reset_tls_cache()


@pytest.fixture
def no_rpc(monkeypatch):
    """Skip the ZMQ fast path so every dispatch takes the pooled HTTP path."""

    class _Client:
        @staticmethod
        async def call(*a, **kw):
            raise RPCError("unregistered")

    async def _get(*a, **kw):
        return _Client()

    monkeypatch.setattr(dispatcher, "_get_rpc_client", _get)


def _tls(on: bool, tmp_path, monkeypatch) -> None:
    if on:
        tls_env(monkeypatch, make_pki(tmp_path))
    else:
        for var in _TLS_VARS:
            monkeypatch.delenv(var, raising=False)
        reset_tls_cache()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _action() -> Action:
    return Action(
        action_name=ACTION,
        action_server=MachineModel(server_name=SERVER, machine_name="testhost"),
        action_params={},
    )


def _app() -> Starlette:
    async def noop(request):
        return JSONResponse({"ok": True})

    return Starlette(routes=[Route(f"/{SERVER}/{ACTION}", noop, methods=["POST"])])


async def _serve(app, port: int):
    server = uvicorn.Server(
        uvicorn.Config(
            app, host="127.0.0.1", port=port, log_level="warning", **uvicorn_kwargs()
        )
    )
    task = asyncio.create_task(server.serve())
    for _ in range(200):
        if server.started:
            break
        await asyncio.sleep(0.05)
    assert server.started
    return server, task


async def _stop(server, task) -> None:
    server.should_exit = True
    await asyncio.wait_for(task, 10)


@pytest.mark.asyncio
async def test_same_loop_and_timeout_share_one_client():
    try:
        a = await get_http_client(httpx.Timeout(None, connect=3))
        b = await get_http_client(httpx.Timeout(None, connect=3))
        c = await get_http_client(httpx.Timeout(None, connect=4))
        assert a is b
        assert c is not a
    finally:
        await aclose_all_rpc_clients()
    assert a.is_closed and c.is_closed
    fresh = await get_http_client(httpx.Timeout(None, connect=3))
    assert fresh is not a
    await aclose_all_rpc_clients()


def test_a_new_event_loop_gets_its_own_client():
    timeout = httpx.Timeout(None, connect=3)

    async def grab():
        return await get_http_client(timeout)

    first = asyncio.run(grab())
    second = asyncio.run(grab())
    assert first is not second
    # The second miss pruned every closed loop's entry; only the last loop's
    # (closed when asyncio.run returned, pruned on the next miss) remains.
    assert len(dispatcher._HTTP_CLIENTS) == 1


def test_sync_clients_are_per_thread_and_closed_by_close_all():
    timeout = httpx.Timeout(5)
    main_a = get_sync_http_client(timeout)
    main_b = get_sync_http_client(httpx.Timeout(5))
    other = []
    worker = threading.Thread(target=lambda: other.append(get_sync_http_client(timeout)))
    worker.start()
    worker.join()
    assert main_a is main_b
    assert other[0] is not main_a
    close_all_sync_rpc_clients()
    assert main_a.is_closed and other[0].is_closed
    assert get_sync_http_client(timeout) is not main_a


def test_pooled_keepalive_expires_before_uvicorns():
    limits = dispatcher._client_kwargs(httpx.Timeout(5))["limits"]
    assert limits.keepalive_expiry < uvicorn.Config(app=None).timeout_keep_alive


def test_ssl_context_is_the_tls_client_context_when_on(tmp_path, monkeypatch):
    _tls(False, tmp_path, monkeypatch)
    off = dispatcher._ssl_context()
    assert off is not None
    _tls(True, tmp_path, monkeypatch)
    assert dispatcher._ssl_context() is client_context()
    assert off is not client_context()


@pytest.mark.asyncio
async def test_action_dispatch_reuses_the_pooled_client(monkeypatch, no_rpc):
    built = []
    real = httpx.AsyncClient

    class Counting(real):
        def __init__(self, *a, **kw):
            built.append(1)
            super().__init__(*a, **kw)

    monkeypatch.setattr(dispatcher.httpx, "AsyncClient", Counting)
    port = _free_port()
    world = {"servers": {SERVER: {"host": "127.0.0.1", "port": port}}}
    server, task = await _serve(_app(), port)
    try:
        first = await async_action_dispatcher(world, _action(), timeout=1, retries=3)
        second = await async_action_dispatcher(world, _action(), timeout=1, retries=3)
    finally:
        await _stop(server, task)
        await aclose_all_rpc_clients()
    assert first == ({"ok": True}, ErrorCodes.none)
    assert second == ({"ok": True}, ErrorCodes.none)
    assert len(built) == 1, f"{len(built)} clients built for two dispatches"


@pytest.mark.asyncio
@pytest.mark.parametrize("tls_on", [False, True])
async def test_pooled_client_survives_a_peer_restart(tls_on, tmp_path, monkeypatch, no_rpc):
    _tls(tls_on, tmp_path, monkeypatch)
    port = _free_port()
    world = {"servers": {SERVER: {"host": "127.0.0.1", "port": port}}}
    try:
        server, task = await _serve(_app(), port)
        first = await async_action_dispatcher(world, _action(), timeout=1, retries=3)
        pooled = await get_http_client(dispatcher._connect_budget(1))
        await _stop(server, task)
        server, task = await _serve(_app(), port)
        second = await async_action_dispatcher(world, _action(), timeout=1, retries=3)
        await _stop(server, task)
        assert await get_http_client(dispatcher._connect_budget(1)) is pooled
    finally:
        await aclose_all_rpc_clients()
    assert first == ({"ok": True}, ErrorCodes.none)
    assert second == ({"ok": True}, ErrorCodes.none)


@pytest.mark.asyncio
async def test_yml_finisher_reaches_an_mtls_syncer(tmp_path, monkeypatch):
    _tls(True, tmp_path, monkeypatch)
    seen = []

    async def finish(request):
        seen.append(request.query_params["yml_path"])
        return JSONResponse({})

    app = Starlette(routes=[Route("/finish_yml", finish, methods=["POST"])])
    yml = tmp_path / "x-act.yml"
    yml.write_text("a: 1\n", encoding="utf-8")
    port = _free_port()
    server, task = await _serve(app, port)
    try:
        ok = await yml_finisher(str(yml), {"host": "127.0.0.1", "port": port}, retry=1)
    finally:
        await _stop(server, task)
        await aclose_all_rpc_clients()
    assert ok is True
    assert seen == [str(yml)]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_dispatcher_pool.py -q`
Expected: collection error `ImportError: cannot import name 'get_http_client' from 'helao.helpers.dispatcher'`.

- [ ] **Step 3: Implement the pool in `helao/helpers/dispatcher.py`**

3a. Replace the `__all__` list and imports (lines 11-37):

```python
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
from helao.helpers.tls import client_context, http_url

from .premodels import Action
```

3b. Replace `_client_kwargs` and `_ssl_context` (current lines 41-62, from `def _client_kwargs(timeout: httpx.Timeout) -> dict:` through `    return httpx.create_ssl_context()`) with:

```python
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
```

3c. Directly after the `_RPC_PROBE_TIMEOUT = 3.0` line, insert:

```python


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
    own. Clients of loops that have since closed are dropped on the next miss.
    """
    loop = asyncio.get_running_loop()
    per_loop = _HTTP_CLIENTS.get(loop)
    if per_loop is None:
        for dead in [lp for lp in _HTTP_CLIENTS if lp.is_closed()]:
            del _HTTP_CLIENTS[dead]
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
```

3d. Replace `aclose_all_rpc_clients` (from `async def aclose_all_rpc_clients() -> None:` through `            LOGGER.exception("error closing module-cached RPC client")`) with:

```python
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
```

3e. In `async_action_dispatcher`, replace this block (from `    url = f"http://{act_addr}:{act_port}/{A.action_server.server_name}/{A.action_name}"` through `                    success = True` that precedes `        except (httpx.ConnectError, httpx.ConnectTimeout):`):

Old:

```python
    url = f"http://{act_addr}:{act_port}/{A.action_server.server_name}/{A.action_name}"
    success = False
    retry_count = 0

    client_timeout = _connect_budget(timeout)  # see _connect_budget
    error_code = ErrorCodes.unspecified
    response = None

    while not success and retry_count < retries:
        try:
            # A fresh client per attempt: its connection closes with it, as
            # aiohttp's force_close connector did.
            async with httpx.AsyncClient(**_client_kwargs(client_timeout)) as session:
                body = _json_body({"action": A.as_dict()})
                body["headers"]["X-Helao-Dispatch-Id"] = dispatch_id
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
```

New:

```python
    url = http_url(
        act_addr, act_port, f"/{A.action_server.server_name}/{A.action_name}"
    )
    success = False
    retry_count = 0

    client_timeout = _connect_budget(timeout)  # see _connect_budget
    error_code = ErrorCodes.unspecified
    response = None

    while not success and retry_count < retries:
        try:
            # Pooled (TLS spec section 3): the TLS handshake is paid once per
            # peer. A connection the peer closed (restart) is dropped by the
            # pool on checkout; an idle one expires first (_KEEPALIVE_EXPIRY).
            session = await get_http_client(client_timeout)
            body = _json_body({"action": A.as_dict()})
            body["headers"]["X-Helao-Dispatch-Id"] = dispatch_id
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
```

3f. In `async_private_dispatcher`, replace (from `    url = f"http://{host}:{port}/{private_action}"` through `                    success = True` that precedes `        except Exception:`):

Old:

```python
    url = f"http://{host}:{port}/{private_action}"
    success = False
    retry_count = 0

    client_timeout = _connect_budget(timeout)  # see _connect_budget
    error_code = ErrorCodes.unspecified
    response = None

    while not success and retry_count < retries:
        try:
            async with httpx.AsyncClient(**_client_kwargs(client_timeout)) as session:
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
                    LOGGER.error(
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
```

New:

```python
    url = http_url(host, port, f"/{private_action}")
    success = False
    retry_count = 0

    client_timeout = _connect_budget(timeout)  # see _connect_budget
    error_code = ErrorCodes.unspecified
    response = None

    while not success and retry_count < retries:
        try:
            session = await get_http_client(client_timeout)  # pooled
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
                LOGGER.error(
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
```

3g. Replace `close_all_sync_rpc_clients` (from `def close_all_sync_rpc_clients() -> None:` through `            LOGGER.exception("error closing module-cached sync RPC client")`) with:

```python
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
```

3h. In `private_dispatcher`, replace (from `    url = f"http://{server_host}:{server_port}/{private_action}"` to the end of the function, `        return response, error_code`):

```python
    url = http_url(server_host, server_port, f"/{private_action}")

    # requests' ``timeout=`` bounded connect and each read; httpx's scalar
    # Timeout does the same (plus write/pool). A connection failure still
    # raises to the caller, as it did before (requests).
    session = get_sync_http_client(httpx.Timeout(timeout))  # pooled per thread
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
```

3i. In `check_endpoint`, replace:

```python
    async with httpx.AsyncClient(**_client_kwargs(timeout)) as session:
        resp = await session.head(url)
        return resp.status_code
```

with:

```python
    session = await get_http_client(timeout)  # pooled
    resp = await session.head(url)
    return resp.status_code
```

- [ ] **Step 4: Convert `yml_finisher` in `helao/helpers/yml_tools.py`**

Replace (from `    req_params = {"yml_path": yml_path}` to the end of `yml_finisher`, `        return False`):

```python
    req_params = {"yml_path": yml_path}
    # Local imports, as before: keep zmq/RPC (dispatcher) out of this module's
    # load, and tls too, since config_loader imports this module and tls reads
    # config_loader.
    from helao.helpers.dispatcher import get_http_client
    from helao.helpers.tls import http_url

    req_url = http_url(dbp_host, dbp_port, "/finish_yml")
    # aiohttp's old defaults (300 s total, 30 s connect).
    timeout = httpx.Timeout(300, connect=30)
    session = await get_http_client(timeout)  # pooled: never ``async with``
    for i in range(retry):
        try:
            resp = await session.post(req_url, params=req_params)
            if resp.status_code == 200:
                LOGGER.info(f"Finished {yml_type}: {yml_path}.")
                return True
            else:
                LOGGER.info(f"Retry [{i}/{retry}] finish {yml_type} {yml_path}.")
                await asyncio.sleep(1)
        except httpx.TimeoutException:
            continue
    LOGGER.info(f"Could not finish {yml_path} after {retry} tries.")
    return False
```

- [ ] **Step 5: Run the new tests and the dispatcher neighbours**

Run:
```bash
PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_dispatcher_pool.py helao/core/tests/test_dispatcher_action_timeout.py helao/hexagon/tests/test_action_admission.py -q
PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python helao/core/tests/unit_test_dispatcher.py
```
Expected: all pass. `unit_test_dispatcher.py` reports success (it runs several `asyncio.run` loops in one process and so exercises Review Focus 2 for real).

- [ ] **Step 6: Mutation check (the keep-alive test must be able to fail)**

Temporarily change `_KEEPALIVE_EXPIRY = 2.0` to `_KEEPALIVE_EXPIRY = 60.0` and run `test_pooled_keepalive_expires_before_uvicorns`. Expected: FAIL. Restore `2.0` and rerun. Expected: PASS.

- [ ] **Step 7: Format and commit**

```bash
.helao-env/.pixi/envs/default/bin/black helao/helpers/dispatcher.py helao/helpers/yml_tools.py helao/core/tests/test_dispatcher_pool.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/helpers/dispatcher.py helao/helpers/yml_tools.py helao/core/tests/test_dispatcher_pool.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(tls): pooled httpx clients with the TLS client context"
```

---

### Task 3: mTLS on the FastAPI, Bokeh and plate-aligner listeners

**Files:**
- Modify: `fast_launcher.py:58-65` (imports), `:139-145` (`uvicorn.Config`)
- Modify: `helao/hexagon/app/ui_host.py:19` (`__all__`), `:47` (new function), `:64-69` (`Server(...)`)
- Modify: `bokeh_launcher.py:75` (import), `:144-164` (`Server(...)`, `launch_browser`)
- Test: `helao/core/tests/test_tls_listeners.py` (new), `helao/hexagon/tests/test_app_ui_host_tls.py` (new)

**Interfaces:**
- Consumes: `tls.uvicorn_kwargs()`, `tls.server_context()`, `tls.tls_enabled()`, `tls.client_context()`, `tls.http_url()`, `tls.reset_tls_cache()`; `tls_fixtures.make_pki`, `tls_env`.
- Produces: `fast_launcher.make_uvicorn_config(app, server_config: dict) -> uvicorn.Config`; `helao.hexagon.app.ui_host.bokeh_tls_kwargs() -> dict` (`{}` with TLS off, else `{"http_server_kwargs": {"ssl_options": <SSLContext>}}`, a fresh dict each call).

- [ ] **Step 1: Write the failing FastAPI listener tests**

Create `helao/core/tests/test_tls_listeners.py`:

```python
"""mTLS on the FastAPI port (TLS spec sections 2 and 6, "Integration").

Every FastAPI server (action, orchestrator, operator) runs under
fast_launcher.make_uvicorn_config, so HTTP, /ws_* and /docs share one mTLS
port. Each faces three clients: no certificate, a certificate from a foreign
CA, and a good certificate.
"""

import asyncio
import socket
import ssl

import httpx
import pytest
import uvicorn
import websockets
from fastapi import FastAPI, WebSocket

import fast_launcher
from helao.core.tests.tls_fixtures import make_pki, tls_env
from helao.helpers.tls import client_context, reset_tls_cache

_TLS_VARS = ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY")


@pytest.fixture
def pki(tmp_path, monkeypatch):
    reset_tls_cache()
    p = make_pki(tmp_path)
    tls_env(monkeypatch, p)
    yield p
    reset_tls_cache()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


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
    server = uvicorn.Server(
        fast_launcher.make_uvicorn_config(app, {"host": "127.0.0.1", "port": port})
    )
    task = asyncio.create_task(server.serve())
    for _ in range(200):
        if server.started:
            break
        await asyncio.sleep(0.05)
    assert server.started
    return server, task


async def _stop(server, task) -> None:
    server.should_exit = True
    await asyncio.wait_for(task, 10)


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
    port = _free_port()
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
    port = _free_port()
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
    port = _free_port()
    server, task = await _serve(_app(calls), port)
    try:
        async with httpx.AsyncClient(
            verify=client_context(), trust_env=False, timeout=5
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
    port = _free_port()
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
```

- [ ] **Step 2: Write the failing Bokeh listener tests**

Create `helao/hexagon/tests/test_app_ui_host_tls.py`:

```python
"""mTLS on Bokeh servers (TLS spec sections 2 and 6).

BokehServerUiHost hosts the plate aligner; bokeh_launcher builds visualizers
with the same bokeh_tls_kwargs(). Three clients: no certificate, a foreign-CA
certificate, a good certificate.
"""

import socket
import ssl

import pytest
from tornado.httpclient import AsyncHTTPClient, HTTPClientError

from helao.core.tests.tls_fixtures import make_pki, tls_env
from helao.helpers.tls import client_context, reset_tls_cache
from helao.hexagon.app.ui_host import BokehServerUiHost, bokeh_tls_kwargs

_TLS_VARS = ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY")


@pytest.fixture
def pki(tmp_path, monkeypatch):
    reset_tls_cache()
    p = make_pki(tmp_path)
    tls_env(monkeypatch, p)
    yield p
    reset_tls_cache()


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _doc(doc):
    from bokeh.models import Div

    doc.add_root(Div(text="tls"))


def _client_ctx(pki, who):
    if who == "good":
        return client_context()
    ctx = ssl.create_default_context(cafile=str(pki["ca"]))
    if who == "foreign_ca":
        ctx.load_cert_chain(
            str(pki["foreign_client_cert"]), str(pki["foreign_client_key"])
        )
    return ctx


def test_bokeh_tls_kwargs_is_empty_with_tls_off(monkeypatch):
    for var in _TLS_VARS:
        monkeypatch.delenv(var, raising=False)
    reset_tls_cache()
    assert bokeh_tls_kwargs() == {}


def test_bokeh_tls_kwargs_is_a_fresh_cert_required_dict(pki):
    a, b = bokeh_tls_kwargs(), bokeh_tls_kwargs()
    # Bokeh's Server mutates http_server_kwargs (setdefault xheaders).
    assert a["http_server_kwargs"] is not b["http_server_kwargs"]
    assert a["http_server_kwargs"]["ssl_options"].verify_mode == ssl.CERT_REQUIRED


@pytest.mark.parametrize("who", ["no_cert", "foreign_ca", "good"])
def test_bokeh_server_requires_mtls(pki, who):
    ctx = _client_ctx(pki, who)
    host = BokehServerUiHost()
    port = _free_port()
    handle = host.start_document_host(
        {"/Aligner": _doc}, host="127.0.0.1", port=port
    )

    def fetch():
        return AsyncHTTPClient().fetch(
            f"https://127.0.0.1:{port}/Aligner", ssl_options=ctx, raise_error=False
        )

    try:
        if who == "good":
            resp = handle.io_loop.run_sync(fetch, timeout=10)  # type: ignore[attr-defined]
            assert resp.code == 200
        else:
            with pytest.raises((OSError, HTTPClientError)):
                handle.io_loop.run_sync(fetch, timeout=10)  # type: ignore[attr-defined]
    finally:
        host.stop(handle)
```

- [ ] **Step 3: Run both files to verify they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_tls_listeners.py helao/hexagon/tests/test_app_ui_host_tls.py -q`
Expected: FAIL with `AttributeError: module 'fast_launcher' has no attribute 'make_uvicorn_config'` and `ImportError: cannot import name 'bokeh_tls_kwargs'`.

- [ ] **Step 4: Implement `make_uvicorn_config` in `fast_launcher.py`**

After `from helao.helpers.parent_death import arm_parent_death_signal` (line 65) add:

```python
from helao.helpers.tls import uvicorn_kwargs


def make_uvicorn_config(app, server_config: dict) -> uvicorn.Config:
    """The uvicorn config every FastAPI server runs under.

    With TLS on, ``uvicorn_kwargs()`` adds the certificate, key, CA and
    ``CERT_REQUIRED``. HTTP, ``/ws_*`` and ``/docs`` share the port, so all
    three require mTLS (TLS spec section 2). With TLS off it adds nothing.
    """
    return uvicorn.Config(
        app,
        host=server_config["host"],
        port=server_config["port"],
        log_level="warning",
        timeout_graceful_shutdown=5,
        **uvicorn_kwargs(),
    )
```

Then replace (lines 139-145):

```python
    config = uvicorn.Config(
        app,
        host=server_config["host"],
        port=server_config["port"],
        log_level="warning",
        timeout_graceful_shutdown=5,
    )
```

with:

```python
    config = make_uvicorn_config(app, server_config)
```

- [ ] **Step 5: Implement `bokeh_tls_kwargs` in `helao/hexagon/app/ui_host.py`**

Change `__all__ = ["BokehServerUiHost", "on_loop_thread"]` to:

```python
__all__ = ["BokehServerUiHost", "bokeh_tls_kwargs", "on_loop_thread"]
```

Insert before `class BokehServerUiHost:`:

```python
def bokeh_tls_kwargs() -> dict:
    """``Server(..., **bokeh_tls_kwargs())``: mTLS on the Bokeh port when TLS is on.

    ``allow_websocket_origin`` is unaffected: the origin check does not depend
    on the scheme. A fresh dict per call, because Bokeh's ``Server`` mutates
    ``http_server_kwargs`` (``setdefault('xheaders', ...)``). Imported lazily,
    like ``bokeh.server`` below.
    """
    from helao.helpers.tls import server_context, tls_enabled

    if not tls_enabled():
        return {}
    return {"http_server_kwargs": {"ssl_options": server_context()}}


```

In `start_document_host`, replace:

```python
        server = Server(
            {path: on_loop_thread(f, loop) for path, f in routes.items()},
            port=port,
            address=host,
            allow_websocket_origin=allow_websocket_origin or [f"{host}:{port}"],
        )
```

with:

```python
        server = Server(
            {path: on_loop_thread(f, loop) for path, f in routes.items()},
            port=port,
            address=host,
            allow_websocket_origin=allow_websocket_origin or [f"{host}:{port}"],
            **bokeh_tls_kwargs(),
        )
```

- [ ] **Step 6: Use it in `bokeh_launcher.py`**

Replace line 75 `from helao.hexagon.app.ui_host import on_loop_thread` with:

```python
from helao.helpers.tls import http_url
from helao.hexagon.app.ui_host import bokeh_tls_kwargs, on_loop_thread
```

Replace:

```python
        port=servPort,
        address=servHost,
        allow_websocket_origin=[f"{servHost}:{servPort}"],
    )
    LOGGER.info(f"started {server_key} {bokehapp}")
    bokehapp.start()
    if launch_browser:
        bokehapp.io_loop.add_callback(bokehapp.show, f"/{servPy}")
```

with:

```python
        port=servPort,
        address=servHost,
        allow_websocket_origin=[f"{servHost}:{servPort}"],
        **bokeh_tls_kwargs(),
    )
    LOGGER.info(f"started {server_key} {bokehapp}")
    bokehapp.start()
    if launch_browser:
        # Bokeh's Server.show hardcodes http://; open the scheme this server
        # actually serves.
        from bokeh.util.browser import view

        bokehapp.io_loop.add_callback(
            partial(view, http_url(servHost, servPort, f"/{servPy}"), new="tab")
        )
```

- [ ] **Step 7: Run the tests and the existing ui_host tests**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_tls_listeners.py helao/hexagon/tests/test_app_ui_host_tls.py helao/hexagon/tests/test_app_ui_host.py helao/hexagon/tests/test_boundaries.py -q`
Expected: all pass.

- [ ] **Step 8: Mutation check**

In `helao/hexagon/app/ui_host.py`, temporarily change `return {"http_server_kwargs": {"ssl_options": server_context()}}` to `return {}`. Run `test_app_ui_host_tls.py`. Expected: the `no_cert`/`foreign_ca` cases FAIL. Restore it and rerun. Expected: PASS.

- [ ] **Step 9: Format and commit**

```bash
.helao-env/.pixi/envs/default/bin/black fast_launcher.py bokeh_launcher.py helao/hexagon/app/ui_host.py helao/core/tests/test_tls_listeners.py helao/hexagon/tests/test_app_ui_host_tls.py
git -C /mnt/STORAGE/repos/helao/helao-async add fast_launcher.py bokeh_launcher.py helao/hexagon/app/ui_host.py helao/core/tests/test_tls_listeners.py helao/hexagon/tests/test_app_ui_host_tls.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(tls): mTLS on FastAPI, Bokeh and plate-aligner listeners"
```

---

### Task 4: WebSocket clients and URL builders (parent repo)

**Files:**
- Modify: `helao/helpers/ws_utils.py:29-34` (imports), `:246-248`, `:263`, `:287-289`, `:307`
- Modify: `helao/ui/bokeh/vis_subscriber.py:51`, `:229`
- Modify: `helao/ui/reflex/ingest.py:36`, `:336`
- Modify: `helao/core/models/action.py:182-184`
- Modify: `/docs` links in `helao/ui/bokeh/motion_control_vis.py:168`, `helao/ui/bokeh/io_control_vis.py:103`, `helao/deploy/base/servers/visualizer/_live_panel.py:89`, `helao/deploy/test/servers/cpsim/bokeh/oersim_vis.py:106`, `helao/deploy/test/servers/wssim/bokeh/wssim_live_vis.py:112`, `helao/deploy/test/servers/gpsim/bokeh/gpsim_live_vis.py:122`
- Test: `helao/core/tests/test_tls_ws_clients.py` (new)

`helao/ui/reflex/group.py:148` (`WsIngest`) and `helao/ui/shared/operator/orch_backend.py:295` (`Wss`) build no URL; they go through `WsIngest`/`WsSubscriber` and are covered by the `ws_utils.py` change.

**Interfaces:**
- Consumes: `tls.ws_url(host, port, path)`, `tls.http_url(host, port, path)`, `tls.client_context()`, `tls.reset_tls_cache()`; fixtures.
- Produces: `WsSubscriber.data_url`, `WsSyncClient.data_url`, `WsIngest.url`, `VisSubscriber.data_url` are `wss://` with TLS on. Both WS clients pass `ssl=client_context()`. `ActionModel.url` is `https://` with TLS on; the orchestrator's `endpoints_available` HEAD probe uses it through the pooled client from Task 2.

- [ ] **Step 1: Write the failing tests**

Create `helao/core/tests/test_tls_ws_clients.py`:

```python
"""WebSocket clients and URL builders follow the TLS mode (TLS spec section 3)."""

import asyncio
import socket

import pytest
import uvicorn
from fastapi import FastAPI, WebSocket

from helao.core.models.action import ActionModel
from helao.core.models.machine import MachineModel
from helao.core.tests.tls_fixtures import make_pki, tls_env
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


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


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

    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            timeout_graceful_shutdown=2,
            **uvicorn_kwargs(),
        )
    )
    task = asyncio.create_task(server.serve())
    for _ in range(200):
        if server.started:
            break
        await asyncio.sleep(0.05)
    assert server.started
    return server, task


async def _stop(server, task) -> None:
    server.should_exit = True
    await asyncio.wait_for(task, 10)


@pytest.mark.asyncio
@pytest.mark.parametrize("tls_on", [False, True])
async def test_ws_subscriber_reads_a_frame(tls_on, tmp_path, monkeypatch):
    _tls(tls_on, tmp_path, monkeypatch)
    port = _free_port()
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
        await _stop(server, task)
    assert sub.data_url == ("wss" if tls_on else "ws") + f"://127.0.0.1:{port}/ws_data"
    assert got == [{"n": 1}]


@pytest.mark.asyncio
@pytest.mark.parametrize("tls_on", [False, True])
async def test_ws_sync_client_reads_a_frame(tls_on, tmp_path, monkeypatch):
    _tls(tls_on, tmp_path, monkeypatch)
    port = _free_port()
    server, task = await _serve(port)
    client = WsSyncClient("127.0.0.1", port, "ws_data")
    try:
        got = await asyncio.to_thread(client.read_messages)
    finally:
        await _stop(server, task)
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
```

- [ ] **Step 2: Run them to verify they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_tls_ws_clients.py -q`
Expected: the `[True]` cases FAIL (URLs still `ws://`/`http://`; the WS reads return nothing). The `[False]` cases PASS. That is today's behaviour, and the TLS-off guard of Review Focus 5.

- [ ] **Step 3: Convert `helao/helpers/ws_utils.py`**

After `from helao.helpers import helao_logging as logging` (line 34) add:

```python
from helao.helpers.tls import client_context, ws_url
```

In `WsSyncClient.__init__` replace:

```python
        """Build the ``ws://`` URL for the target endpoint."""
        self.data_url = f"ws://{host}:{port}/{path}"
```

with:

```python
        """Build the ``ws://`` (``wss://`` with TLS on) URL for the target endpoint."""
        self.data_url = ws_url(host, port, path)
```

In `WsSyncClient.read_messages` replace `                with connect(self.data_url) as conn:` with:

```python
                with connect(self.data_url, ssl=client_context()) as conn:
```

In `WsSubscriber.__init__` replace:

```python
        """Start the background subscriber task targeting ``ws://host:port/path``."""
        self.data_url = f"ws://{host}:{port}/{path}"
```

with:

```python
        """Start the background subscriber task targeting ``ws(s)://host:port/path``."""
        self.data_url = ws_url(host, port, path)
```

In `WsSubscriber.subscriber_loop` replace `                async with websockets.connect(self.data_url) as ws:` with:

```python
                # ssl is None with TLS off: websockets rejects a context on ws://.
                async with websockets.connect(self.data_url, ssl=client_context()) as ws:
```

- [ ] **Step 4: Convert `vis_subscriber.py`, `ingest.py` and `action.py`**

`helao/ui/bokeh/vis_subscriber.py`: after line 51 `from helao.helpers.ws_utils import WsSubscriber as Wss` add `from helao.helpers.tls import ws_url`, and replace

```python
        self.data_url = f"ws://{self.host}:{self.port}/{self.WS_PATH}"
```

with

```python
        self.data_url = ws_url(self.host, self.port, self.WS_PATH)
```

`helao/ui/reflex/ingest.py`: after line 36 `from helao.helpers.ws_utils import WsSubscriber` add `from helao.helpers.tls import ws_url`, and replace

```python
        self.url = f"ws://{host}:{port}/{ws_path}"
```

with

```python
        self.url = ws_url(host, port, ws_path)
```

`helao/core/models/action.py`: replace

```python
    @property
    def url(self) -> str:
        """Return the HTTP endpoint URL on the action server for this action."""
        return f"http://{self.action_server.hostname}:{self.action_server.port}/{self.action_server.server_name}/{self.action_name}"
```

with

```python
    @property
    def url(self) -> str:
        """Return the endpoint URL on the action server (``https`` with TLS on)."""
        # Local import: tls reads config_loader, which this model module must
        # not pull in at import time.
        from helao.helpers.tls import http_url

        return http_url(
            self.action_server.hostname,
            self.action_server.port,
            f"/{self.action_server.server_name}/{self.action_name}",
        )
```

- [ ] **Step 5: Convert the six parent-repo Bokeh `/docs` links**

In each file, add the import line directly below the anchor line, then replace the `docs_url` line. Nothing else changes.

| File | Add below this line | Old line | New line |
|---|---|---|---|
| `helao/ui/bokeh/motion_control_vis.py` | `from helao.helpers import helao_logging as logging` | `        docs_url = f"http://{self.host}:{self.port}/docs#/"` | `        docs_url = http_url(self.host, self.port, "/docs#/")` |
| `helao/ui/bokeh/io_control_vis.py` | `from helao.helpers import helao_logging as logging` | `        docs_url = f"http://{self.host}:{self.port}/docs#/"` | `        docs_url = http_url(self.host, self.port, "/docs#/")` |
| `helao/deploy/base/servers/visualizer/_live_panel.py` | `from helao.ui.shared.palette import PANEL_BG, panel_styles` | `        docs_url = f"http://{self.host}:{self.port}/docs#/"` | `        docs_url = http_url(self.host, self.port, "/docs#/")` |
| `helao/deploy/test/servers/cpsim/bokeh/oersim_vis.py` | `from helao.ui.bokeh.vis_subscriber import ActionVisualizer` | `        docs_url = f"http://{actserv_host}:{actserv_port}/docs#/"` | `        docs_url = http_url(actserv_host, actserv_port, "/docs#/")` |
| `helao/deploy/test/servers/wssim/bokeh/wssim_live_vis.py` | `from helao.ui.bokeh.vis_subscriber import LiveVisualizer` | `        docs_url = f"http://{host}:{port}/docs#/"` | `        docs_url = http_url(host, port, "/docs#/")` |
| `helao/deploy/test/servers/gpsim/bokeh/gpsim_live_vis.py` | `from helao.ui.bokeh.vis_subscriber import LiveVisualizer` | `        docs_url = f"http://{host}:{port}/docs#/"` | `        docs_url = http_url(host, port, "/docs#/")` |

The import line in every file is:

```python
from helao.helpers.tls import http_url
```

- [ ] **Step 6: Run the tests and the affected neighbours**

Run:
```bash
PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_tls_ws_clients.py helao/core/tests/test_reflex_ingest.py helao/hexagon/tests/test_ingestion.py helao/hexagon/tests/test_orch_effects.py helao/core/tests/test_palette.py -q
PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python helao/core/tests/unit_test_action_experiment_sequence.py
PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -c "import helao.ui.bokeh.motion_control_vis, helao.ui.bokeh.io_control_vis, helao.deploy.base.servers.visualizer._live_panel, helao.deploy.test.servers.cpsim.bokeh.oersim_vis, helao.deploy.test.servers.wssim.bokeh.wssim_live_vis, helao.deploy.test.servers.gpsim.bokeh.gpsim_live_vis"
```
Expected: pytest all pass; the unit test reports success (the TLS-off `ActionModel.url` is still `http://127.0.0.1:8123/DRV/run_thing`); the import line prints nothing.

- [ ] **Step 7: Format and commit**

```bash
F="helao/helpers/ws_utils.py helao/ui/bokeh/vis_subscriber.py helao/ui/reflex/ingest.py helao/core/models/action.py helao/ui/bokeh/motion_control_vis.py helao/ui/bokeh/io_control_vis.py helao/deploy/base/servers/visualizer/_live_panel.py helao/deploy/test/servers/cpsim/bokeh/oersim_vis.py helao/deploy/test/servers/wssim/bokeh/wssim_live_vis.py helao/deploy/test/servers/gpsim/bokeh/gpsim_live_vis.py helao/core/tests/test_tls_ws_clients.py"
.helao-env/.pixi/envs/default/bin/black $F
git -C /mnt/STORAGE/repos/helao/helao-async add $F
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(tls): ws/wss clients, ActionModel.url and /docs links via tls helpers"
```

---

### Task 5: `launch.py` control calls

**Files:**
- Modify: `launch.py:66` (import), after `:77` (import), `:1172-1174`, `:1963-1966`, `:1998`, `:2048`, `:2054`, `:2065`, `:2394-2396`, `:2567-2575`, after `:2151` (`config = read_config(confArg)`)
- Test: `helao/core/tests/test_launch_tls.py` (new)

`launch.py:2033` (`/runners_busy` on the Reflex backend, `port + 1`) is phase 4 and stays as it is. The AST guard lists it.

**Interfaces:**
- Consumes: `tls.http_url`, `tls.requests_kwargs() -> dict`, `config_loader.install_global_config(config_dict) -> dict`; fixtures.
- Produces: `launch.wait_for_server_ready(host, port, timeout=30.0, interval=0.5)` and `launch.server_is_idle(group, server_entry)` work against an mTLS station. With `tls:` set, the launcher process publishes its config as `config_loader.CONFIG`, so `tls_settings()` can find the block. With TLS off nothing is installed, exactly as today.

- [ ] **Step 1: Write the failing test**

Create `helao/core/tests/test_launch_tls.py`:

```python
"""launch.py's control calls reach an mTLS station (TLS spec section 3)."""

import asyncio
import socket

import pytest
import uvicorn
from fastapi import FastAPI

import launch
from helao.core.tests.tls_fixtures import make_pki, tls_env
from helao.helpers.tls import reset_tls_cache, uvicorn_kwargs

_TLS_VARS = ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY")


@pytest.fixture(autouse=True)
def _fresh_tls():
    reset_tls_cache()
    yield
    reset_tls_cache()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _app() -> FastAPI:
    app = FastAPI()

    @app.post("/get_status")
    async def get_status():
        return {"endpoints": {}}

    @app.post("/hotreload_busy")
    async def hotreload_busy():
        return {"busy": False}

    return app


async def _serve(app, port: int):
    server = uvicorn.Server(
        uvicorn.Config(
            app, host="127.0.0.1", port=port, log_level="warning", **uvicorn_kwargs()
        )
    )
    task = asyncio.create_task(server.serve())
    for _ in range(200):
        if server.started:
            break
        await asyncio.sleep(0.05)
    assert server.started
    return server, task


@pytest.mark.asyncio
@pytest.mark.parametrize("tls_on", [False, True])
async def test_ready_and_idle_probes_reach_the_station(tls_on, tmp_path, monkeypatch):
    if tls_on:
        tls_env(monkeypatch, make_pki(tmp_path))
    else:
        for var in _TLS_VARS:
            monkeypatch.delenv(var, raising=False)
        reset_tls_cache()
    port = _free_port()
    server, task = await _serve(_app(), port)
    entry = {"host": "127.0.0.1", "port": port, "fast": "sim_server"}
    try:
        ready = await asyncio.to_thread(
            launch.wait_for_server_ready, "127.0.0.1", port, 10.0
        )
        idle = await asyncio.to_thread(launch.server_is_idle, "action", entry)
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10)
    assert ready is True
    assert idle is True
```

- [ ] **Step 2: Run it to verify it fails**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_launch_tls.py -q`
Expected: `[False]` PASS. `[True]` FAIL with `assert False is True`: the plaintext probe never gets an answer, so it loops until the 10 s timeout.

- [ ] **Step 3: Convert `launch.py`**

Replace line 66 `from helao.helpers.config_loader import read_config` with:

```python
from helao.helpers.config_loader import install_global_config, read_config
```

After line 77 `from helao.helpers.time_utils import get_ntp_time` add:

```python
from helao.helpers.tls import http_url, requests_kwargs
```

Replace each call below. Indentation is as in the file.

(a) stale-group shutdown (`:1172`):

```python
                requests.post(
                    f"http://{host}:{port}/shutdown", timeout=SHUTDOWN_POST_TIMEOUT
                )
```
→
```python
                requests.post(
                    http_url(host, port, "/shutdown"),
                    timeout=SHUTDOWN_POST_TIMEOUT,
                    **requests_kwargs(),
                )
```

(b) `/loaded_modules` (`:1963`):

```python
            resp = requests.post(
                f"http://{server_entry['host']}:{server_entry['port']}/loaded_modules",
                timeout=10,
            )
```
→
```python
            resp = requests.post(
                http_url(server_entry["host"], server_entry["port"], "/loaded_modules"),
                timeout=10,
                **requests_kwargs(),
            )
```

(c) `wait_for_server_ready` (`:1998`):

```python
            resp = requests.post(f"http://{host}:{port}/get_status", timeout=5)
```
→
```python
            resp = requests.post(
                http_url(host, port, "/get_status"), timeout=5, **requests_kwargs()
            )
```

(d) `server_is_idle` orchestrator (`:2048`):

```python
            resp = requests.post(f"http://{host}:{port}/global_status", timeout=10)
```
→
```python
            resp = requests.post(
                http_url(host, port, "/global_status"), timeout=10, **requests_kwargs()
            )
```

(e) `server_is_idle` action (`:2054`):

```python
            resp = requests.post(f"http://{host}:{port}/get_status", timeout=10)
```
→
```python
            resp = requests.post(
                http_url(host, port, "/get_status"), timeout=10, **requests_kwargs()
            )
```

(f) `/hotreload_busy` (`:2065`):

```python
            bresp = requests.post(f"http://{host}:{port}/hotreload_busy", timeout=10)
```
→
```python
            bresp = requests.post(
                http_url(host, port, "/hotreload_busy"),
                timeout=10,
                **requests_kwargs(),
            )
```

(g) group shutdown (`:2394`):

```python
        requests.post(
            f"http://{S['host']}:{S['port']}/shutdown", timeout=SHUTDOWN_POST_TIMEOUT
        )
```
→
```python
        requests.post(
            http_url(S["host"], S["port"], "/shutdown"),
            timeout=SHUTDOWN_POST_TIMEOUT,
            **requests_kwargs(),
        )
```

(h) `/attach_client` (`:2567`):

```python
                            requests.post(
                                f"http://{S['host']}:{S['port']}/attach_client",
                                params={
                                    "client_servkey": orchserv,
                                    "client_host": OS["host"],
                                    "client_port": OS["port"],
                                },
                                timeout=10,
                            )
```
→
```python
                            requests.post(
                                http_url(S["host"], S["port"], "/attach_client"),
                                params={
                                    "client_servkey": orchserv,
                                    "client_host": OS["host"],
                                    "client_port": OS["port"],
                                },
                                timeout=10,
                                **requests_kwargs(),
                            )
```

(i) In `main()`, directly after `    config = read_config(confArg)`, add the lines below. First run `rg -n install_global_config launch.py`. If phase 1 already installs the config there, skip this edit.

```python
    # tls.py reads the tls: block from config_loader.CONFIG; the launcher's own
    # control calls (requests_kwargs/http_url) need it. Only with tls: set, so a
    # TLS-off launcher keeps today's state exactly.
    if config.get("tls"):
        install_global_config(config)
```

- [ ] **Step 4: Run the test and the existing launch tests**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_launch_tls.py helao/core/tests/test_launch_group_ready.py helao/core/tests/test_launch_validate_config.py -q`
Expected: all pass.

- [ ] **Step 5: Format and commit**

```bash
.helao-env/.pixi/envs/default/bin/black launch.py helao/core/tests/test_launch_tls.py
git -C /mnt/STORAGE/repos/helao/helao-async add launch.py helao/core/tests/test_launch_tls.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(tls): launcher control calls use http_url and requests_kwargs"
```

---

### Task 6: `hte` repo: `sample_vis` WebSocket and `/docs` links

This work is all in the separate `hte` repository at `helao/deploy/hte`.

**Files:**
- Modify: `helao/deploy/hte/servers/sample/bokeh/sample_vis.py:27` (import), `:175-176` (`docs_url`), `:181` (Div text), `:333` (`websockets.connect`)
- Modify: `/docs` links in `helao/deploy/hte/servers/spec/bokeh/spec_vis.py:146`, `helao/deploy/hte/servers/biologic/bokeh/biologic_vis.py:212`, `helao/deploy/hte/servers/nidaqmx/bokeh/nidaqmx_vis.py:148`, `helao/deploy/hte/servers/gamry/bokeh/gamry_vis.py:183`
- Test: `helao/deploy/hte/tests/test_sample_vis_tls.py` (new)

**Interfaces:**
- Consumes: `tls.client_context()`, `tls.http_url()`, `tls.reset_tls_cache()`; fixtures; `VisSubscriber.data_url` is already `wss://` with TLS on (Task 4).
- Produces: `C_vis.IOloop_data` connects with `ssl=client_context()`.

- [ ] **Step 1: Check the hte branch and WIP**

```bash
git -C /mnt/STORAGE/repos/helao/helao-async/helao/deploy/hte branch --show-current
git -C /mnt/STORAGE/repos/helao/helao-async/helao/deploy/hte status --short
```
Expected: `main`, and no modified tracked files apart from this task's. If the branch is not the one the user named for this work, stop and report.

- [ ] **Step 2: Write the failing test**

Create `helao/deploy/hte/tests/test_sample_vis_tls.py`:

```python
"""The sample visualizer's own websocket carries the TLS client context.

It connects with websockets directly instead of through WsSubscriber
(TLS spec section 3), so it needs the same ssl= argument.
"""

import types

import pytest

from helao.core.tests.tls_fixtures import make_pki, tls_env
from helao.deploy.hte.servers.sample.bokeh import sample_vis
from helao.helpers.tls import client_context, reset_tls_cache

_TLS_VARS = ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY")


@pytest.fixture(autouse=True)
def _fresh_tls():
    reset_tls_cache()
    yield
    reset_tls_cache()


async def _connect_kwargs(monkeypatch) -> dict:
    seen: dict = {}

    def fake_connect(url, **kw):
        seen.update(kw)
        raise OSError("refused")

    monkeypatch.setattr(sample_vis.websockets, "connect", fake_connect)
    fake_self = types.SimpleNamespace(
        data_url="wss://127.0.0.1:1/ws_data", IOloop_data_run=False
    )
    await sample_vis.C_vis.IOloop_data(fake_self)
    return seen


@pytest.mark.asyncio
async def test_tls_on_passes_the_client_context(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    seen = await _connect_kwargs(monkeypatch)
    assert seen["ssl"] is client_context()


@pytest.mark.asyncio
async def test_tls_off_passes_no_context(monkeypatch):
    for var in _TLS_VARS:
        monkeypatch.delenv(var, raising=False)
    reset_tls_cache()
    seen = await _connect_kwargs(monkeypatch)
    assert "ssl" in seen and seen["ssl"] is None
```

- [ ] **Step 3: Run it to verify it fails**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/deploy/hte/tests/test_sample_vis_tls.py -q`
Expected: both FAIL with `KeyError: 'ssl'` / `assert 'ssl' in {}`.

- [ ] **Step 4: Convert `sample_vis.py`**

After line 27 `from helao.helpers.ws_utils import WireDecodeError, wire_loads` add:

```python
from helao.helpers.tls import client_context, http_url
```

Replace:

```python
        # combine all sublayouts into a single one
        self.layout = layout(
```

with:

```python
        docs_url = http_url(self.host, self.port, "/docs#/")
        # combine all sublayouts into a single one
        self.layout = layout(
```

Replace:

```python
                        text=f'<b>Sample Visualizer module for server <a href="http://{self.host}:{self.port}/docs#/" target="_blank">\'{self.serv_key}\'</a></b>',
```

with:

```python
                        text=f'<b>Sample Visualizer module for server <a href="{docs_url}" target="_blank">\'{self.serv_key}\'</a></b>',
```

Replace:

```python
                async with websockets.connect(self.data_url) as ws:
```

with:

```python
                async with websockets.connect(
                    self.data_url, ssl=client_context()
                ) as ws:
```

- [ ] **Step 5: Convert the four hte `/docs` links**

Add `from helao.helpers.tls import http_url` directly below the anchor line, then replace the `docs_url` line.

| File | Add below this line | Old line | New line |
|---|---|---|---|
| `servers/spec/bokeh/spec_vis.py` | `from helao.helpers.dispatcher import private_dispatcher` | `        docs_url = f"http://{self.host}:{self.port}/docs#/"` | `        docs_url = http_url(self.host, self.port, "/docs#/")` |
| `servers/biologic/bokeh/biologic_vis.py` | `from helao.helpers.dispatcher import async_private_dispatcher` | `        docs_url = f"http://{self.host}:{self.port}/docs#/"` | `        docs_url = http_url(self.host, self.port, "/docs#/")` |
| `servers/nidaqmx/bokeh/nidaqmx_vis.py` | `from helao.ui.bokeh.vis_subscriber import ActionVisualizer` | `        docs_url = f"http://{nidaqmxserv_host}:{nidaqmxserv_port}/docs#/"` | `        docs_url = http_url(nidaqmxserv_host, nidaqmxserv_port, "/docs#/")` |
| `servers/gamry/bokeh/gamry_vis.py` | `from helao.helpers.dispatcher import async_private_dispatcher` | `        docs_url = f"http://{self.host}:{self.port}/docs#/"` | `        docs_url = http_url(self.host, self.port, "/docs#/")` |

(Paths are relative to `helao/deploy/hte/`.)

- [ ] **Step 6: Run the test, the hte Bokeh imports and the palette gate**

Run:
```bash
PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/deploy/hte/tests/test_sample_vis_tls.py helao/core/tests/test_palette.py -q
PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -c "import helao.deploy.hte.servers.sample.bokeh.sample_vis, helao.deploy.hte.servers.spec.bokeh.spec_vis, helao.deploy.hte.servers.biologic.bokeh.biologic_vis, helao.deploy.hte.servers.nidaqmx.bokeh.nidaqmx_vis, helao.deploy.hte.servers.gamry.bokeh.gamry_vis"
```
Expected: pytest passes (`test_palette.py` result unchanged from before this task); the imports print nothing.

- [ ] **Step 7: Format and commit in the hte repo**

```bash
H=/mnt/STORAGE/repos/helao/helao-async/helao/deploy/hte
F="servers/sample/bokeh/sample_vis.py servers/spec/bokeh/spec_vis.py servers/biologic/bokeh/biologic_vis.py servers/nidaqmx/bokeh/nidaqmx_vis.py servers/gamry/bokeh/gamry_vis.py tests/test_sample_vis_tls.py"
(cd "$H" && /mnt/STORAGE/repos/helao/helao-async/.helao-env/.pixi/envs/default/bin/black $F)
git -C "$H" add $F
git -C "$H" commit -m "feat(tls): sample_vis websocket and /docs links via tls helpers"
```

Do not push. A push to the hte default branch deploys to note1 through autopull, so pushing is the user's call.

---

### Task 7: TLS diagnostics: startup banner and client-side hint

Spec section 1: "Each server logs once at startup: `TLS: mTLS required (CA <subject>, cert expires <date>)`". Spec section 5: "A client that hits `ssl.SSLCertVerificationError` or a handshake failure re-raises with a hint: which CA it trusted, which host it called, and whether a client cert was loaded." Phase 2 owns both (user decision).

**Files:**
- Modify: `helao/helpers/tls.py` (append three public functions and two private helpers)
- Modify: `fast_launcher.py` (Task 3's tls import; after the ` ---- starting  {server_key} ----` log line)
- Modify: `bokeh_launcher.py` (Task 3's tls import; after the ` ---- starting  {server_key} ----` log line)
- Modify: `helao/hexagon/app/ui_host.py` (`start_document_host`, after `server.start()`)
- Modify: `helao/helpers/dispatcher.py` (imports; the four request calls Task 2 left in `async_action_dispatcher`, `async_private_dispatcher`, `private_dispatcher`, `check_endpoint`)
- Modify: `helao/helpers/yml_tools.py` (`yml_finisher` request call)
- Modify: `helao/helpers/ws_utils.py` (imports, `WsSyncClient`, `WsSubscriber`)
- Test: `helao/core/tests/test_tls_diagnostics.py` (new), `helao/hexagon/tests/test_ui_host_tls_banner.py` (new)

**Interfaces:**
- Consumes: `tls.tls_settings() -> TlsSettings | None` (`.ca`, `.cert`, `.key` are `pathlib.Path`), `tls.client_context()`, `tls.reset_tls_cache()`; `tls_fixtures.make_pki`, `tls_env`; Task 2's pooled clients; Task 4's `ws_url`/`client_context` use in `ws_utils`.
- Produces (in `helao.helpers.tls`):
  - `startup_banner() -> str | None`: `"TLS: mTLS required (CA <CA subject, RFC 4514>, cert expires <YYYY-MM-DD>)"`, or `None` when TLS is off.
  - `explain_tls_error(exc: BaseException, host: str, port: int) -> str`: one line naming the target `host:port`, the original error, the trusted CA path, and whether a client certificate was loaded.
  - `tls_hint(host, port)`: a context manager. An exception with an `ssl.SSLError` anywhere in its `__cause__`/`__context__` chain is re-raised as the **same type**, with `explain_tls_error`'s text as its message and the original as `__cause__`. Every other exception passes through untouched, and nothing is swallowed. Keeping the type means every existing `except` clause, and so the dispatcher's retry and "outcome unknown" logic, behaves exactly as before.

- [ ] **Step 1: Write the failing diagnostics tests**

Create `helao/core/tests/test_tls_diagnostics.py`:

```python
"""TLS diagnostics (spec sections 1 and 5): the startup banner, and the hint a
client error carries after a real handshake failure.

The failing peers are plain asyncio TLS servers capped at TLS 1.2, so a
refused client certificate fails inside the handshake (under TLS 1.3 the
server's alert would only arrive on the first read).
"""

import asyncio
import datetime
import re
import socket
import ssl

import httpx
import pytest
import websockets

from helao.core.rpc import RPCError
from helao.core.tests.tls_fixtures import make_pki, tls_env
from helao.helpers import dispatcher, ws_utils
from helao.helpers.tls import (
    client_context,
    explain_tls_error,
    reset_tls_cache,
    startup_banner,
    tls_hint,
    ws_url,
)

_TLS_VARS = ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY")
# server_from_foreign_ca: the peer's certificate chains to a CA we do not trust.
# client_cert_refused: we trust the peer, but it trusts only another CA, so it
# refuses our client certificate.
CASES = ("server_from_foreign_ca", "client_cert_refused")


@pytest.fixture(autouse=True)
def _fresh():
    reset_tls_cache()
    yield
    dispatcher.close_all_sync_rpc_clients()
    reset_tls_cache()


def _off(monkeypatch) -> None:
    for var in _TLS_VARS:
        monkeypatch.delenv(var, raising=False)
    reset_tls_cache()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def two_pkis(tmp_path, monkeypatch):
    (tmp_path / "ours").mkdir()
    (tmp_path / "theirs").mkdir()
    ours = make_pki(tmp_path / "ours")
    theirs = make_pki(tmp_path / "theirs")
    tls_env(monkeypatch, ours)
    return ours, theirs


def _peer_files(ours, theirs, case):
    if case == "server_from_foreign_ca":
        return theirs["server_cert"], theirs["server_key"], theirs["ca"]
    return ours["server_cert"], ours["server_key"], theirs["ca"]


async def _tls_peer(cert, key, trust_ca, port):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(str(cert), str(key))
    ctx.load_verify_locations(cafile=str(trust_ca))
    ctx.verify_mode = ssl.CERT_REQUIRED

    async def handle(reader, writer):
        writer.close()

    return await asyncio.start_server(handle, "127.0.0.1", port, ssl=ctx)


async def _close(server) -> None:
    server.close()
    await asyncio.wait_for(server.wait_closed(), 5)


def _assert_hint(exc: BaseException, ca, port: int, loaded: bool) -> None:
    msg = str(exc)
    assert f"127.0.0.1:{port}" in msg, msg
    assert str(ca) in msg, msg
    assert ("Client certificate: loaded" in msg) is loaded, msg
    assert exc.__cause__ is not None and type(exc) is type(exc.__cause__)


def test_banner_is_none_with_tls_off(monkeypatch):
    _off(monkeypatch)
    assert startup_banner() is None


def test_banner_names_the_ca_and_the_expiry(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    banner = startup_banner()
    m = re.fullmatch(
        r"TLS: mTLS required \(CA (?P<ca>.+), cert expires (?P<d>\d{4}-\d{2}-\d{2})\)",
        banner or "",
    )
    assert m, banner
    assert "CN=" in m["ca"]
    days = (datetime.date.fromisoformat(m["d"]) - datetime.date.today()).days
    assert 0 < days <= 3660


def test_explain_says_when_no_client_cert_is_loaded(monkeypatch):
    _off(monkeypatch)
    text = explain_tls_error(ssl.SSLError("boom"), "h", 1)
    assert "h:1" in text and "Client certificate: not loaded" in text


def test_tls_hint_passes_other_errors_through_untouched():
    original = ConnectionRefusedError("nope")
    with pytest.raises(ConnectionRefusedError) as ei:
        with tls_hint("127.0.0.1", 1):
            raise original
    assert ei.value is original


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES)
async def test_sync_private_dispatcher_raises_with_the_hint(two_pkis, case, monkeypatch):
    ours, theirs = two_pkis

    class _NoRpc:
        @staticmethod
        def call(*a, **kw):
            raise RPCError("unregistered")

    monkeypatch.setattr(dispatcher, "_get_sync_rpc_client", lambda *a, **kw: _NoRpc())
    port = _free_port()
    peer = await _tls_peer(*_peer_files(ours, theirs, case), port)
    try:
        with pytest.raises(httpx.TransportError) as ei:
            await asyncio.to_thread(
                dispatcher.private_dispatcher,
                "SIM",
                "127.0.0.1",
                port,
                "get_status",
                timeout=5,
            )
    finally:
        await _close(peer)
    _assert_hint(ei.value, ours["ca"], port, loaded=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES)
async def test_pooled_async_client_raises_with_the_hint(two_pkis, case):
    ours, theirs = two_pkis
    port = _free_port()
    peer = await _tls_peer(*_peer_files(ours, theirs, case), port)
    try:
        with pytest.raises(httpx.TransportError) as ei:
            await dispatcher.check_endpoint(f"https://127.0.0.1:{port}/")
    finally:
        await _close(peer)
        await dispatcher.aclose_all_rpc_clients()
    _assert_hint(ei.value, ours["ca"], port, loaded=True)


@pytest.mark.asyncio
async def test_a_tls_off_client_on_an_https_url_says_no_client_cert(tmp_path, monkeypatch):
    ours = make_pki(tmp_path)
    _off(monkeypatch)
    port = _free_port()
    peer = await _tls_peer(ours["server_cert"], ours["server_key"], ours["ca"], port)
    try:
        with pytest.raises(httpx.ConnectError) as ei:
            await dispatcher.check_endpoint(f"https://127.0.0.1:{port}/")
    finally:
        await _close(peer)
        await dispatcher.aclose_all_rpc_clients()
    msg = str(ei.value)
    assert f"127.0.0.1:{port}" in msg and "Client certificate: not loaded" in msg
    assert isinstance(ei.value.__cause__, httpx.ConnectError)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES)
async def test_tls_hint_around_a_websocket_connect(two_pkis, case):
    ours, theirs = two_pkis
    port = _free_port()
    peer = await _tls_peer(*_peer_files(ours, theirs, case), port)
    try:
        with pytest.raises(ssl.SSLError) as ei:
            with tls_hint("127.0.0.1", port):
                async with websockets.connect(
                    ws_url("127.0.0.1", port, "/ws_data"),
                    ssl=client_context(),
                    proxy=None,
                    open_timeout=5,
                ):
                    pass
    finally:
        await _close(peer)
    _assert_hint(ei.value, ours["ca"], port, loaded=True)


@pytest.mark.asyncio
async def test_ws_subscriber_logs_the_hint(two_pkis, monkeypatch):
    ours, theirs = two_pkis
    warnings: list[str] = []
    monkeypatch.setattr(
        ws_utils.LOGGER, "warning", lambda msg, *a, **kw: warnings.append(msg)
    )
    port = _free_port()
    peer = await _tls_peer(theirs["server_cert"], theirs["server_key"], theirs["ca"], port)
    sub = ws_utils.WsSubscriber("127.0.0.1", port, "ws_data")
    try:
        for _ in range(100):
            if warnings:
                break
            await asyncio.sleep(0.05)
    finally:
        sub.subscriber_task.cancel()
        await asyncio.gather(sub.subscriber_task, return_exceptions=True)
        await _close(peer)
    assert warnings, "WsSubscriber logged nothing"
    assert f"127.0.0.1:{port}" in warnings[0] and str(ours["ca"]) in warnings[0]
```

- [ ] **Step 2: Write the failing banner-logging test for the plate-aligner path**

Create `helao/hexagon/tests/test_ui_host_tls_banner.py`:

```python
"""The Bokeh UI host (plate aligner) logs the TLS banner once at startup."""

import socket

from helao.core.tests.tls_fixtures import make_pki, tls_env
from helao.helpers import helao_logging
from helao.helpers.tls import reset_tls_cache
from helao.hexagon.app.ui_host import BokehServerUiHost


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _doc(doc):
    from bokeh.models import Div

    doc.add_root(Div(text="banner"))


def test_aligner_host_logs_the_banner_once(tmp_path, monkeypatch):
    reset_tls_cache()
    tls_env(monkeypatch, make_pki(tmp_path))
    lines: list[str] = []

    class _Logger:
        def info(self, msg, *a, **kw):
            lines.append(msg)

    # conftest.py restores helao_logging.LOGGER after the test.
    monkeypatch.setattr(helao_logging, "LOGGER", _Logger())
    host = BokehServerUiHost()
    handle = host.start_document_host(
        {"/Aligner": _doc}, host="127.0.0.1", port=_free_port()
    )
    host.stop(handle)
    reset_tls_cache()
    assert len([m for m in lines if "TLS: mTLS required" in m]) == 1, lines
```

- [ ] **Step 3: Run both to verify they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_tls_diagnostics.py helao/hexagon/tests/test_ui_host_tls_banner.py -q`
Expected: collection error `ImportError: cannot import name 'explain_tls_error' from 'helao.helpers.tls'` (the banner file fails on its assertion once the import exists).

- [ ] **Step 4: Add the three functions to `helao/helpers/tls.py`**

First, check the module imports: `rg -n "^import (contextlib|ssl)$" helao/helpers/tls.py`. Add whichever of `import contextlib` / `import ssl` is missing to its stdlib import block. Then append at the end of the file:

```python


def startup_banner() -> str | None:
    """The line each server logs once at startup (spec section 1), or None when off.

    ``cryptography`` is imported here, not at module load, as in check_launch.
    """
    settings = tls_settings()
    if settings is None:
        return None
    from cryptography import x509

    ca = x509.load_pem_x509_certificate(settings.ca.read_bytes())
    cert = x509.load_pem_x509_certificate(settings.cert.read_bytes())
    expires = cert.not_valid_after_utc.date().isoformat()
    return (
        f"TLS: mTLS required (CA {ca.subject.rfc4514_string()}, "
        f"cert expires {expires})"
    )


def explain_tls_error(exc: BaseException, host: str, port: int) -> str:
    """One line for an operator: target, original error, trust anchor, client cert."""
    settings = tls_settings()
    if settings is None:
        trusted = "the system default store (helao TLS is off)"
        client = "not loaded (no HELAO_TLS_* and no tls: block)"
    else:
        trusted = str(settings.ca)
        client = f"loaded ({settings.cert})"
    return (
        f"TLS failure talking to {host}:{port}: {type(exc).__name__}: {exc}. "
        f"Trusted CA: {trusted}. Client certificate: {client}."
    )


def _has_ssl_cause(exc: BaseException | None) -> bool:
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, ssl.SSLError):
            return True
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return False


def _same_type(exc: BaseException, message: str) -> BaseException:
    """``exc``'s own type carrying ``message``, so every existing ``except`` matches."""
    try:
        request = exc.request  # type: ignore[attr-defined]  # httpx.RequestError
    except (AttributeError, RuntimeError):  # not httpx / request unset
        request = None
    if request is not None:
        return type(exc)(message, request=request)  # type: ignore[call-arg]
    return type(exc)(message)


@contextlib.contextmanager
def tls_hint(host, port):
    """Re-raise a TLS failure with explain_tls_error's text (spec section 5).

    Only exceptions with an ``ssl.SSLError`` in their cause/context chain are
    touched: they are re-raised as the same type with the hint as the message
    and the original as ``__cause__``. Everything else passes through as is.
    Nothing is swallowed.
    """
    try:
        yield
    except Exception as exc:
        if not _has_ssl_cause(exc):
            raise
        hint = explain_tls_error(exc, host, port)
        try:
            hinted = _same_type(exc, hint)
        except TypeError:  # a constructor that takes no message: keep the original
            exc.add_note(hint)
            raise exc
        raise hinted from exc
```

- [ ] **Step 5: Log the banner once at startup**

`fast_launcher.py`: replace Task 3's `from helao.helpers.tls import uvicorn_kwargs` with

```python
from helao.helpers.tls import startup_banner, uvicorn_kwargs
```

and replace

```python
    LOGGER.info(f" ---- starting  {server_key} ----")
```

with

```python
    LOGGER.info(f" ---- starting  {server_key} ----")
    tls_banner = startup_banner()
    if tls_banner:
        LOGGER.info(tls_banner)
```

`bokeh_launcher.py`: replace Task 3's `from helao.helpers.tls import http_url` with

```python
from helao.helpers.tls import http_url, startup_banner
```

and make the same replacement of its ` ---- starting  {server_key} ----` line:

```python
    LOGGER.info(f" ---- starting  {server_key} ----")
    tls_banner = startup_banner()
    if tls_banner:
        LOGGER.info(tls_banner)
```

`helao/hexagon/app/ui_host.py`: in `start_document_host`, replace

```python
        server.start()
        return server
```

with

```python
        server.start()
        from helao.helpers.tls import startup_banner

        tls_banner = startup_banner()
        if tls_banner:
            from helao.helpers import helao_logging as logging

            logger = (
                logging.LOGGER
                if logging.LOGGER is not None
                else logging.make_logger(__file__)
            )
            logger.info(f"Bokeh UI host {host}:{port}: {tls_banner}")
        return server
```

- [ ] **Step 6: Wrap the client calls**

`helao/helpers/dispatcher.py`: change `from helao.helpers.tls import client_context, http_url` to

```python
from helao.helpers.tls import client_context, http_url, tls_hint
```

In `async_action_dispatcher`, replace

```python
            resp = await session.post(url, params=_query_safe(params), **body)
```

with

```python
            with tls_hint(act_addr, act_port):
                resp = await session.post(url, params=_query_safe(params), **body)
```

In `async_private_dispatcher`, replace

```python
            resp = await session.post(
                url, params=_query_safe(params_dict), **_json_body(json_dict)
            )
```

with

```python
            with tls_hint(host, port):
                resp = await session.post(
                    url, params=_query_safe(params_dict), **_json_body(json_dict)
                )
```

In `private_dispatcher`, replace

```python
    resp = session.post(
        url,
        params=_query_safe(params_dict),
        json=json_dict,
    )
```

with

```python
    with tls_hint(server_host, server_port):
        resp = session.post(
            url,
            params=_query_safe(params_dict),
            json=json_dict,
        )
```

In `check_endpoint`, replace

```python
    session = await get_http_client(timeout)  # pooled
    resp = await session.head(url)
    return resp.status_code
```

with

```python
    session = await get_http_client(timeout)  # pooled
    target = httpx.URL(url)
    with tls_hint(target.host, target.port or (443 if target.scheme == "https" else 80)):
        resp = await session.head(url)
    return resp.status_code
```

`helao/helpers/yml_tools.py`: in `yml_finisher`, change `from helao.helpers.tls import http_url` to `from helao.helpers.tls import http_url, tls_hint`, and replace

```python
            resp = await session.post(req_url, params=req_params)
```

with

```python
            with tls_hint(dbp_host, dbp_port):
                resp = await session.post(req_url, params=req_params)
```

`helao/helpers/ws_utils.py`: change `from helao.helpers.tls import client_context, ws_url` to

```python
from helao.helpers.tls import client_context, tls_hint, ws_url
```

Replace `WsSyncClient.__init__` and `read_messages` (the whole class body, through `        return {}`) with:

```python
    def __init__(self, host, port, path):
        """Build the ``ws://`` (``wss://`` with TLS on) URL for the target endpoint."""
        self.host, self.port = host, port
        self.data_url = ws_url(host, port, path)

    def read_messages(self) -> dict:
        """Connect, receive one message, and return the decoded payload.

        Retries up to five times on connection failure, sleeping two seconds
        between attempts. Returns ``{}`` at once if no message arrives within
        5 s of connecting. A TLS failure is reported with its hint
        (``tls_hint``).

        Returns:
            Decoded message dict, or ``{}`` if all retries fail.
        """
        retry_limit = 5
        for retry_idx in range(retry_limit):
            try:
                with tls_hint(self.host, self.port), connect(
                    self.data_url, ssl=client_context()
                ) as conn:
                    recv_bytes = conn.recv(timeout=5)
                if recv_bytes:
                    try:
                        return wire_loads(recv_bytes)
                    except WireDecodeError as exc:
                        _log_rejected(self.data_url, exc)
                        return {}
            except TimeoutError:
                # connected but the publisher is silent: no packet, not a retry
                return {}
            except Exception as exc:
                print(
                    f"Could not connect ({type(exc).__name__}: {exc}), "
                    f"retrying {retry_idx+1}/{retry_limit}"
                )
                time.sleep(2)
        return {}
```

In `WsSubscriber.__init__`, replace

```python
        self.data_url = ws_url(host, port, path)
        self.recv_queue = collections.deque(maxlen=max_qlen)
```

with

```python
        self.host, self.port = host, port
        self.data_url = ws_url(host, port, path)
        self.recv_queue = collections.deque(maxlen=max_qlen)
```

Replace the `while True:` loop of `WsSubscriber.subscriber_loop` (from `        while True:` through `                backoff = min(backoff * 2, max_backoff)`) with:

```python
        while True:
            try:
                with tls_hint(self.host, self.port):
                    # ssl is None with TLS off: websockets rejects a context on ws://.
                    async with websockets.connect(
                        self.data_url, ssl=client_context()
                    ) as ws:
                        if backoff != 1.0:
                            LOGGER.info(
                                f"WsSubscriber (re)connected to {self.data_url}"
                            )
                        backoff = 1.0  # reset after a successful connect
                        while True:
                            recv_bytes = await ws.recv()
                            try:
                                recv_data_dict = wire_loads(recv_bytes)
                            except WireDecodeError as exc:
                                _log_rejected(self.data_url, exc)
                                continue  # skip the frame, keep the connection
                            self.recv_queue.append(recv_data_dict)
            except Exception as exc:
                LOGGER.warning(
                    f"WsSubscriber lost/failed connection to {self.data_url}; "
                    f"reconnecting in {backoff:.0f}s. ({type(exc).__name__}: {exc})"
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, max_backoff)
```

- [ ] **Step 7: Run the new tests and every test touched by these files**

Run:
```bash
PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_tls_diagnostics.py helao/hexagon/tests/test_ui_host_tls_banner.py helao/core/tests/test_dispatcher_pool.py helao/core/tests/test_tls_listeners.py helao/core/tests/test_tls_ws_clients.py helao/core/tests/test_dispatcher_action_timeout.py helao/hexagon/tests/test_action_admission.py helao/hexagon/tests/test_app_ui_host.py helao/hexagon/tests/test_app_ui_host_tls.py helao/hexagon/tests/test_boundaries.py -q
PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python helao/core/tests/unit_test_dispatcher.py
```
Expected: all pass.

- [ ] **Step 8: Mutation check (the hint tests must be able to fail)**

In `tls_hint`, temporarily replace `raise hinted from exc` with `raise`. Run `test_tls_diagnostics.py`. Expected: the dispatcher, websocket and subscriber hint tests FAIL. Restore the line and rerun. Expected: PASS.

- [ ] **Step 9: Format and commit**

```bash
F="helao/helpers/tls.py fast_launcher.py bokeh_launcher.py helao/hexagon/app/ui_host.py helao/helpers/dispatcher.py helao/helpers/yml_tools.py helao/helpers/ws_utils.py helao/core/tests/test_tls_diagnostics.py helao/hexagon/tests/test_ui_host_tls_banner.py"
.helao-env/.pixi/envs/default/bin/black $F
git -C /mnt/STORAGE/repos/helao/helao-async add $F
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(tls): startup banner and handshake-failure hints on clients"
```

---

### Task 8: AST regression guard

**Files:**
- Test: `helao/core/tests/test_plaintext_url_guard.py` (new)

**Interfaces:**
- Consumes: the converted tree from Tasks 2-7.
- Produces: `sweep_targets() -> list[Path]`, `sweep_plaintext_urls(paths) -> list[tuple[str, int, str]]` (relative path, line, snippet), `ALLOWED: dict[str, tuple[int, str]]`, `EXEMPT_PATHS: dict[str, str]`. Phases 3 and 4 delete their `ALLOWED` entries, or lower the counts, as they convert those sites.

- [ ] **Step 1: Write the guard**

Create `helao/core/tests/test_plaintext_url_guard.py`:

```python
"""Gate: no plaintext ``http://``/``ws://``/``tcp://`` URL is built outside the TLS helpers.

Spec: docs/superpowers/specs/2026-12-11-tls-encryption-design.md section 3,
"Regression guard". Modelled on test_palette.py's whole-tree sweep. Without it
a new call site would stay plaintext in TLS mode and nothing would say so: the
station refuses it at the handshake, which reads as "server down".

A finding is:

1. a ``str`` constant that starts with ``http://``, ``ws://`` or ``tcp://``; or
2. an f-string whose first literal part starts with one of them, or whose
   literal part ends with one right before a ``{...}`` (``href="http://{h}``).

``https://``/``wss://`` never match, and comments are not in the AST. Tests are
not swept: they start their own loopback servers in whichever mode they test.

Swept: top-level ``*.py`` and ``helao/**`` of this repo, plus the ``base``,
``test`` and ``hte`` deployments. Other ``helao/deploy/*`` directories are
separate repositories; their call sites are converted in their own repos.
"""

import ast
import re
from collections import Counter
from pathlib import Path
from typing import Final

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[3]
HTE_ROOT: Final[Path] = REPO_ROOT / "helao" / "deploy" / "hte"
SWEPT_DEPLOYMENTS: Final[tuple[str, ...]] = ("base", "test", "hte")

_STARTS: Final = re.compile(r"^(?:http|ws|tcp)://")
_ENDS: Final = re.compile(r"(?:http|ws|tcp)://$")

# Whole files allowed to build plaintext URLs. Exact paths, not basenames, so a
# file named tls.py elsewhere does not inherit the exemption.
EXEMPT_PATHS: Final[dict[str, str]] = {
    "helao/helpers/tls.py": "the one module that picks http/https and ws/wss",
    "helao/helpers/log_collector.py": "JSONL log collector, bound to 127.0.0.1 (spec section 2: no change)",
}

# path -> (number of findings, reason). A count, not line numbers: lines move
# with every edit, while a new site in an allowed file still changes the count.
ALLOWED: Final[dict[str, tuple[int, str]]] = {
    "helao/helpers/dispatcher.py": (
        2,
        "tcp:// ZMQ RPC endpoints (_get_rpc_client, _get_sync_rpc_client); removed in phase 3",
    ),
    "helao/core/rpc/zmq_rpc.py": (1, "tcp:// ZMQ ROUTER bind; removed in phase 3"),
    "helao/ui/reflex/runner_registry.py": (
        1,
        "tcp:// ZMQ RPC endpoint; removed in phase 3",
    ),
    "helao/core/runners/micro_orch.py": (
        2,
        "tcp:// ZMQ RPC endpoint (removed in phase 3) and the runner feed's "
        "Reflex backend URL (removed in phase 4)",
    ),
    "helao/ui/reflex/_app/rxconfig.py": (
        1,
        "Reflex api_url default; removed in phase 4",
    ),
    "reflex_launcher.py": (
        2,
        "Reflex deploy URL and backend relay target; removed in phase 4",
    ),
    "reflex_bundle.py": (
        1,
        "Reflex backend URL stamped into the bundle; removed in phase 4",
    ),
    "launch.py": (
        1,
        "/runners_busy on the Reflex backend (port + 1); removed in phase 4",
    ),
    "pixi_compose.py": (1, "parses requirement URLs; opens no connection"),
    "run_browser_parity.py": (
        3,
        "browser parity harness against loopback golden configs that run TLS off",
    ),
    "helao/deploy/hte/servers/cam/axiscam_driver.py": (
        1,
        "device link: Axis camera on the instrument network (spec non-goal)",
    ),
    "helao/deploy/hte/servers/pdu/driver.py": (
        1,
        "device link: NetBooter PDU on the instrument network (spec non-goal)",
    ),
    "helao/deploy/hte/servers/xafs/driver.py": (
        1,
        "XAFS sidecar, bound to 127.0.0.1 (spec non-goal: loopback-only)",
    ),
}


def _relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def sweep_targets() -> list[Path]:
    """Every swept source file: top-level ``*.py`` plus ``helao/**`` minus tests,
    hidden directories and deployments outside ``SWEPT_DEPLOYMENTS``."""
    found = set(REPO_ROOT.glob("*.py"))
    for path in REPO_ROOT.glob("helao/**/*.py"):
        parts = path.relative_to(REPO_ROOT).parts
        if any(p == "tests" or p == "__pycache__" or p.startswith(".") for p in parts):
            continue
        if parts[1] == "deploy" and len(parts) > 3 and parts[2] not in SWEPT_DEPLOYMENTS:
            continue
        found.add(path)
    return sorted(found)


def _hits(tree: ast.AST) -> list[tuple[int, str]]:
    fstring_parts: set[int] = set()
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            values = node.values
            fstring_parts.update(id(v) for v in values)
            literal = [
                (i, v.value)
                for i, v in enumerate(values)
                if isinstance(v, ast.Constant) and isinstance(v.value, str)
            ]
            if any(
                (i == 0 and _STARTS.match(s)) or (i + 1 < len(values) and _ENDS.search(s))
                for i, s in literal
            ):
                hits.append((node.lineno, ast.unparse(node)[:80]))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in fstring_parts
            and _STARTS.match(node.value)
        ):
            hits.append((node.lineno, node.value[:80]))
    return hits


def sweep_plaintext_urls(paths) -> list[tuple[str, int, str]]:
    """Return every plaintext-URL site in *paths* as ``(relative path, line, snippet)``."""
    findings: list[tuple[str, int, str]] = []
    for path in map(Path, paths):
        rel = _relative(path)
        if rel in EXEMPT_PATHS or not path.is_file():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        findings.extend((rel, line, text) for line, text in _hits(tree))
    return sorted(findings)


def test_no_unlisted_plaintext_url():
    findings = sweep_plaintext_urls(sweep_targets())
    counts = Counter(rel for rel, _, _ in findings)
    expected = {p: n for p, (n, _) in ALLOWED.items() if (REPO_ROOT / p).is_file()}
    off = {p for p in set(counts) | set(expected) if counts.get(p, 0) != expected.get(p, 0)}
    rendered = "\n".join(f"  {r}:{line}  {t}" for r, line, t in findings if r in off)
    assert not off, (
        "Plaintext URL built outside helao.helpers.tls. Build it with "
        "http_url/ws_url (and pass client_context()/requests_kwargs()), or add "
        "the file to ALLOWED with a reason. Found vs allowed per file: "
        f"{ {p: (counts.get(p, 0), expected.get(p, 0)) for p in sorted(off)} }\n{rendered}"
    )


def test_every_allowed_entry_has_a_reason_and_exists():
    for path, (count, reason) in ALLOWED.items():
        assert count > 0 and reason.strip(), path
        assert (REPO_ROOT / path).is_file() or (
            path.startswith("helao/deploy/hte/") and not HTE_ROOT.is_dir()
        ), f"stale ALLOWED entry: {path}"
    for path, reason in EXEMPT_PATHS.items():
        assert reason.strip(), path


def test_lists_name_no_deployment_outside_the_swept_ones():
    for path in [*ALLOWED, *EXEMPT_PATHS]:
        parts = Path(path).parts
        if parts[:2] == ("helao", "deploy"):
            assert parts[2] in SWEPT_DEPLOYMENTS, path


def test_sweep_reaches_helpers_and_deployments():
    rels = {_relative(p) for p in sweep_targets()}
    assert "helao/helpers/dispatcher.py" in rels
    assert "launch.py" in rels
    assert "helao/deploy/test/servers/gpsim/bokeh/gpsim_live_vis.py" in rels
    if HTE_ROOT.is_dir():
        assert "helao/deploy/hte/servers/sample/bokeh/sample_vis.py" in rels
    for rel in rels:
        parts = rel.split("/")
        assert "tests" not in parts, rel
        if parts[:2] == ["helao", "deploy"] and len(parts) > 3:
            assert parts[2] in SWEPT_DEPLOYMENTS, rel


SAMPLE: Final[str] = '''\
h, p = "x", 1
a = f"http://{h}:{p}/x"
b = "ws://127.0.0.1:9"
c = f'<a href="http://{h}/docs">'
d = "tcp://" + h
e = f"https://{h}"
f = f"{h}://{p}"
g = "the ``ws://`` URL"
i = "wss://x"
# http://comment
'''


def test_sweeper_calibration(tmp_path):
    src = tmp_path / "sample.py"
    src.write_text(SAMPLE, encoding="utf-8")
    assert [line for _, line, _ in sweep_plaintext_urls([src])] == [2, 3, 4, 5]


def test_tls_exemption_is_by_exact_path(tmp_path):
    other = tmp_path / "tls.py"
    other.write_text('u = f"http://{1}"\n', encoding="utf-8")
    assert len(sweep_plaintext_urls([other])) == 1
```

- [ ] **Step 2: Run it**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_plaintext_url_guard.py -q`
Expected: 7 passed. If `test_no_unlisted_plaintext_url` fails, its message lists each file and line. Convert the site if it is in phase-2 scope. Otherwise stop and report it: do not widen `ALLOWED` on your own.

- [ ] **Step 3: Mutation check (the guard must be able to fail)**

```bash
printf 'x = f"http://{1}:2/y"\n' > helao/helpers/_tls_guard_probe.py
PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_plaintext_url_guard.py -q -k unlisted; echo "rc=$?"
rm helao/helpers/_tls_guard_probe.py
PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_plaintext_url_guard.py -q
```
Expected: the first run FAILS, naming `helao/helpers/_tls_guard_probe.py:1`, and prints `rc=1`. After `rm`, 7 passed.

- [ ] **Step 4: Format and commit**

```bash
.helao-env/.pixi/envs/default/bin/black helao/core/tests/test_plaintext_url_guard.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/core/tests/test_plaintext_url_guard.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "test(tls): AST guard against plaintext URL builders"
```

---

### Task 9: TLS-off parity sweep

**Files:** none in the repo. Output goes to `/home/dan/.claude/jobs/69f3ae96/tmp/tls-phase2-parity/`.

**Interfaces:**
- Consumes: `before.files` and `before.tests` from Task 1.
- Produces: `after.files`, `after.tests`, and a `PARITY-OK` verdict.

- [ ] **Step 1: Start the sweep (background command 1)**

```bash
D=/home/dan/.claude/jobs/69f3ae96/tmp/tls-phase2-parity
( cd /mnt/STORAGE/repos/helao/helao-async && env -u HELAO_TLS_CA -u HELAO_TLS_CERT -u HELAO_TLS_KEY HELAO_SOURCES_ROOT=/tmp/claude-1000/tls-phase2-sources PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python run_tests.py > "$D/after.log" 2>&1; echo $? > "$D/after.done" )
```

- [ ] **Step 2: Start the watcher (background command 2, a separate command)**

```bash
D=/home/dan/.claude/jobs/69f3ae96/tmp/tls-phase2-parity
for i in $(seq 1 720); do [ -f "$D/after.done" ] && break; sleep 15; done; echo "rc=$(cat "$D/after.done" 2>/dev/null || echo TIMEOUT)"; tail -5 "$D/after.log"
```

- [ ] **Step 3: Compare the failing sets**

```bash
D=/home/dan/.claude/jobs/69f3ae96/tmp/tls-phase2-parity
grep -E '^  (FAIL|TIMEOUT) ' "$D/after.log" | awk '$2 ~ /\.py$/ {print $1, $2}' | sort > "$D/after.files"
grep -E '^ +(FAILED|ERROR) ' "$D/after.log" | awk '{print $1, $2}' | sort > "$D/after.tests"
diff "$D/before.files" "$D/after.files" && diff "$D/before.tests" "$D/after.tests" && echo PARITY-OK
grep -E 'test_(dispatcher_pool|tls_listeners|app_ui_host_tls|tls_ws_clients|launch_tls|sample_vis_tls|tls_diagnostics|ui_host_tls_banner|plaintext_url_guard)\.py' "$D/after.log"
```

Expected: `PARITY-OK`, and each of the nine new files listed with `PASS`. If a diff appears, first compare against the nested-repo WIP recorded in `wip-before.txt` and against `git -C <nested repo> status --short`. Then report the differing lines. Do not commit anything else until they are explained.

---

## Self-review notes

- Spec coverage: section 2 listeners (Task 3); section 3 httpx/websockets/requests/`ActionModel.url`/`/docs` links (Tasks 2, 4, 5, 6); "Pooled httpx clients", including the peer-restart test (Task 2); "Regression guard" (Task 8); section 1 startup line and section 5 client hint (Task 7); section 6 integration matrix for the FastAPI host (HTTP POST, `/ws_status`, `/docs`) and Bokeh (Task 3); TLS-off parity (Tasks 1 and 9). The runner feed, Reflex URLs and `tcp://` are out of scope by phase boundary and are listed in `ALLOWED`.
- Section 1's per-server startup line and section 5's client hint are owned by this phase (user decision) and live in Task 7.
- Private-deployment call sites are converted in their own repos.
