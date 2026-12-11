# TLS phase 5: goldentls end to end, latency gate, docs — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prove the opt-in TLS mode end to end on a launched group: no LAN port answers without a lab certificate, a sequence still runs, browsers work with client certificates, and dispatch latency stays within budget. Then document the mode for operators.

**Architecture:** A `goldentls` config in the `test` deployment, and one helper module (`tls_group.py`) that writes a launchable copy of it (absolute TLS paths, chosen host), launches it by full path through `launch.py`, waits for readiness, probes ports and stops it with SIGTERM. An opt-in pytest, a latency-gate script and a Playwright script all use the helper. The gate needs a fallback counter in `dispatcher.py`; this phase adds it. The docs are `docs/tls.md`, a `CLAUDE.md` section and a `tls` row in `docs/config-schema.md`.

**Tech Stack:** Python 3.14, pytest, httpx, pyzmq, msgspec, ruamel (`yml_load`/`yml_dumps`), Playwright Python >= 1.46 (scratch venv only).

**Spec:** `docs/superpowers/specs/2026-12-11-tls-encryption-design.md`: section 6 ("End to end", "Latency gate") and section 7 ("Docs and rollout").

**Contract:** `docs/superpowers/specs/2026-12-11-tls-interface-contract.md`. This plan consumes these names and does not redefine them: `helao.helpers.tls.{tls_settings, reset_tls_cache, server_context, client_context, http_url}`, `helao.helpers.helao_ca.{init_ca, issue_server, issue_client}`, `helao.core.tests.tls_fixtures.{make_pki, tls_env}`, `helao.helpers.dispatcher.{aclose_all_rpc_clients, close_all_sync_rpc_clients}`, and the `tls:` config block (`ca`, `cert`, `key`; relative paths resolve against `root`). Phases 1 to 4 must be merged before this plan runs.

## Global Constraints

- With no `tls:` block and no `HELAO_TLS_*` env vars, behaviour is unchanged. The one code change outside tests (Task 1) is a counter that does nothing else.
- Latency budget, verbatim from the spec: "TLS-on p50 is at most 0.5 ms above TLS-off, and TLS-on p99 is at most 2 ms above TLS-off." "The ZMQ path must carry every dispatch, so the HTTPS-fallback count must be 0."
- Port probe, verbatim from the spec: "every port the config implies (`port`, `port + 1`, `port + 1000`, `port + 10000`, `log_port`), probed on the LAN address. Each port must refuse plaintext and refuse a TLS client with no cert, or not be bound on the LAN address."
- Never name private deployments in any file. Only `base`, `test` and `hte` may appear.
- Every text read or write passes `encoding="utf-8"`.
- No test or script writes under `/mnt/wd4`, `/mnt/k`, `/mnt/st2`, `/mnt/i` or `/mnt/j`. Every root is under the system temp dir.
- `launch.py` strips `HELAO_TLS_*` from every child it spawns (phase 1 code). Servers take TLS only from the config's `tls:` block; `HELAO_TLS_*` is for off-host and non-launcher clients. No script here relies on a launched group inheriting `HELAO_TLS_*`.
- In TLS mode, runners serve their RPC on `127.0.0.1` in plaintext, without CURVE (phase 3 code). A runner's RPC port must therefore be unbound on the LAN address.
- Launch only through `launch.py`, with `python` meaning the helao env's interpreter. Never use `pixi run` or `conda run`. Stop a group with SIGTERM to the launcher, which runs the same teardown as CTRL-x (`helao/helpers/CLAUDE.md`).
- Run tests with: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest <file> -q`, from the repo root.
- Format with `black` as the last step before each commit. Subagents never run `git add`, `commit`, `push` or `stash`; the main session commits after the user approves. Use `git -C /mnt/STORAGE/repos/helao/helao-async` for every git call.

## Review Focus

1. **A config copy outside `helao/deploy` cannot find its server modules.** The launcher derives the deployment from the config's location, so the copy would fail to launch with `FileNotFoundError`, and that failure would look like a TLS problem. Expected: the copy resolves every `fast:`/`bokeh:` module. Pinned by `test_config_copy_resolves_out_of_tree` (Task 2).
2. **On Debian-style hosts the hostname resolves to 127.0.1.1,** which makes every "LAN" probe a loopback probe and so vacuous. Expected: `lan_address()` returns the default route's address. Pinned by `test_lan_address_skips_debian_loopback_alias` (Task 2).
3. **A probe that reports "unbound" passes a group that never bound the LAN address.** Expected: every declared port and every FastAPI RPC port is bound and refuses. Pinned by the `unbound` assertion in `test_no_lan_port_answers_without_a_lab_certificate` (Task 3), plus `test_plaintext_server_is_reported` (Task 2), which shows the probe can fail at all.
4. **A TLS listener that does not require a client certificate** (CERT_NONE or CERT_OPTIONAL) encrypts traffic but authenticates nobody. Expected: the probe flags it. Pinned by `test_tls_without_client_cert_requirement_is_reported` (Task 2).
5. **A latency gate that passes while dispatches go over HTTP(S),** so it times the wrong path. A fallback site added in phase 3 (failed enrollment) that does not count would also hide this. Expected: any fallback, in either mode, fails the gate, and every fallback site in `dispatcher.py` counts. Pinned by `test_fallback_in_either_mode_fails` (Task 4) and `test_every_fallback_site_counts` (Task 1).

---

## File map

| File | Responsibility |
|---|---|
| `helao/helpers/dispatcher.py` (modify) | `HTTP_FALLBACKS` counter, incremented at every RPC-to-HTTP fallback |
| `helao/core/tests/test_dispatch_fallback_counter.py` (create) | Counter unit tests |
| `helao/deploy/test/configs/goldentls.yml` (create) | The end-to-end config |
| `helao/deploy/test/tests/tls_group.py` (create) | Write copy, launch, wait, probe, stop. Not collected by pytest |
| `helao/deploy/test/tests/test_tls_probe.py` (create) | Unit tests of `tls_group` (always run) |
| `helao/deploy/test/tests/test_goldentls_e2e.py` (create) | Opt-in end-to-end test (`HELAO_TLS_E2E=1`) |
| `helao/deploy/test/tests/tls_latency_gate.py` (create) | Latency gate script |
| `helao/deploy/test/tests/test_tls_latency_gate.py` (create) | Unit tests of the gate's verdict |
| `helao/deploy/test/tests/browser_check_tls.py` (create) | Playwright check, scratch venv |
| `docs/tls.md` (create) | Operator guide |
| `CLAUDE.md` (modify) | "TLS (opt-in)" section |
| `docs/config-schema.md` (modify) | `tls` row in "Optional" top-level keys, note under "Ports" |

---

### Task 1: Count RPC-to-HTTP fallbacks in the dispatcher

**Files:**
- Modify: `helao/helpers/dispatcher.py`. Add the counter after `_RPC_PROBE_TIMEOUT = 3.0` (line 115 before phases 2 and 3), and an increment in every fallback `except` (lines 244, 381 and 521 before phases 2 and 3; find them by the text `falling back to HTTP`).
- Test: `helao/core/tests/test_dispatch_fallback_counter.py`

**Interfaces:**
- Consumes: `async_private_dispatcher(server_key, host, port, private_action, params_dict={}, json_dict={}, timeout=60, retries=5) -> tuple`, `private_dispatcher(server_key, server_host, server_port, private_action, params_dict={}, json_dict={}, timeout=180) -> tuple`, `aclose_all_rpc_clients()`, `close_all_sync_rpc_clients()`, `tls.reset_tls_cache()`.
- Produces: `helao.helpers.dispatcher.HTTP_FALLBACKS: collections.Counter[str]`, keyed `"async_action"`, `"async_private"` and `"private"`. It is process-wide and never reset, so readers take deltas or sums. Task 4 reads `sum(HTTP_FALLBACKS.values())`.

- [ ] **Step 1: Write the failing tests**

Create `helao/core/tests/test_dispatch_fallback_counter.py`:

```python
"""The dispatcher counts every call the ZMQ fast path failed to carry.

The TLS latency gate (spec 2026-12-11, section 6) must know that ZMQ carried
every dispatch. Before this counter, a fallback left only a DEBUG log line.
"""

import asyncio
import contextlib
import inspect
import re
import socket

import pytest

from helao.helpers import dispatcher, tls

TLS_ENV = ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY")


@pytest.fixture(autouse=True)
def tls_off(monkeypatch):
    """These tests are about the counter, not TLS: run with TLS off."""
    for var in TLS_ENV:
        monkeypatch.delenv(var, raising=False)
    tls.reset_tls_cache()
    yield
    tls.reset_tls_cache()


def _free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _closed_port() -> int:
    """A port with nothing on it and nothing on its RPC port (+10000) either."""
    for port in range(23000, 23200):
        if _free(port) and _free(port + 10000):
            return port
    pytest.skip("no closed port pair in 23000-23200")


def test_async_private_fallback_is_counted():
    port = _closed_port()
    before = dispatcher.HTTP_FALLBACKS["async_private"]

    async def call():
        try:
            return await dispatcher.async_private_dispatcher(
                "NOBODY", "127.0.0.1", port, "get_status", timeout=1, retries=1
            )
        finally:
            await dispatcher.aclose_all_rpc_clients()

    with contextlib.suppress(Exception):  # the HTTP leg fails too; not under test
        asyncio.run(call())
    assert dispatcher.HTTP_FALLBACKS["async_private"] == before + 1


def test_sync_private_fallback_is_counted():
    port = _closed_port()
    before = dispatcher.HTTP_FALLBACKS["private"]
    try:
        with contextlib.suppress(Exception):  # the sync HTTP leg raises on refusal
            dispatcher.private_dispatcher(
                "NOBODY", "127.0.0.1", port, "get_status", timeout=1
            )
    finally:
        dispatcher.close_all_sync_rpc_clients()
    assert dispatcher.HTTP_FALLBACKS["private"] == before + 1


def test_every_fallback_site_counts():
    """A fallback path added later (e.g. failed CURVE enrollment) must count too."""
    source = inspect.getsource(dispatcher)
    sites = len(re.findall(r"falling back to HTTP", source))
    counted = len(re.findall(r"HTTP_FALLBACKS\[\"[a-z_]+\"\] \+= 1", source))
    assert sites >= 3
    assert counted == sites, f"{sites} fallback log sites, {counted} counted"
```

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_dispatch_fallback_counter.py -q`
Expected: 3 failed, each with `AttributeError: module 'helao.helpers.dispatcher' has no attribute 'HTTP_FALLBACKS'`.

- [ ] **Step 3: Add the counter**

In `helao/helpers/dispatcher.py`, add `import collections` to the stdlib imports if it is not already there. Directly below `_RPC_PROBE_TIMEOUT = 3.0`, add:

```python
#: Calls the ZMQ fast path did not carry, so they went over HTTP(S), counted by
#: dispatcher: "async_action", "async_private", "private". Process-wide and
#: never reset: read deltas. The TLS latency gate requires it to stay 0.
HTTP_FALLBACKS: collections.Counter[str] = collections.Counter()
```

Then, in each `except` block that logs `... falling back to HTTP` (the `LOGGER.debug(...)` call), add one line directly after that call:

- in `async_action_dispatcher`: `HTTP_FALLBACKS["async_action"] += 1`
- in `async_private_dispatcher`: `HTTP_FALLBACKS["async_private"] += 1`
- in `private_dispatcher`: `HTTP_FALLBACKS["private"] += 1`

For example, the `async_private_dispatcher` block becomes:

```python
    except (RPCError, asyncio.TimeoutError, zmq.ZMQError, OSError) as e:
        LOGGER.debug(
            f"RPC {server_key}/{private_action} fast-path failed "
            f"({type(e).__name__}: {e}); falling back to HTTP"
        )
        HTTP_FALLBACKS["async_private"] += 1
```

Phase 3 may have added other blocks that log `falling back to HTTP`, such as a failed enrollment. Each of them also gets the increment for the dispatcher it sits in. Do not change any other line in these blocks.

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_dispatch_fallback_counter.py -q`
Expected: `3 passed`.

Mutation check: remove the `HTTP_FALLBACKS["private"] += 1` line and rerun. `test_sync_private_fallback_is_counted` and `test_every_fallback_site_counts` must both fail. Restore the line.

- [ ] **Step 5: Format and commit**

```bash
PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m black helao/helpers/dispatcher.py helao/core/tests/test_dispatch_fallback_counter.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/helpers/dispatcher.py helao/core/tests/test_dispatch_fallback_counter.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(dispatcher): count RPC-to-HTTP fallbacks for the TLS latency gate

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: goldentls config and the group helper

**Files:**
- Create: `helao/deploy/test/configs/goldentls.yml`
- Create: `helao/deploy/test/tests/tls_group.py`
- Test: `helao/deploy/test/tests/test_tls_probe.py`
- Check (unchanged): `helao/core/tests/test_plaintext_url_guard.py` (see Step 6)

**Interfaces:**
- Consumes: `helao_ca.init_ca(dir)`, `helao_ca.issue_server(dir, name, sans) -> (cert, key)`, `helao_ca.issue_client(dir, name) -> (cert, key)`, `tls.client_context() -> ssl.SSLContext | None`, `tls.server_context()`, `tls.http_url(host, port, path)`, `tls_fixtures.make_pki(tmp_path) -> dict`, `tls_fixtures.tls_env(monkeypatch, pki)`, `config_loader.read_validated_config(str) -> (dict, HelaoConfig)`, `launcher_bootstrap.resolve_app_deployment(server_config, module, config_path, logger) -> str`, `launcher_bootstrap.app_module_path(deployment, module) -> str`, `yml_tools.yml_load`, `yml_tools.yml_dumps`, `zmq_rpc.RPCRequest`.
- Produces (module `helao.deploy.test.tests.tls_group`):
  - `REPO: Path`, `GOLDENTLS: Path`, `TLS_ENV: tuple[str, str, str]`
  - `lan_address() -> str`
  - `make_station_pki(pki_dir: Path, hosts: list[str]) -> dict`, with keys `dir, ca, cert, key, client_cert, client_key, foreign_ca, foreign_cert, foreign_key`
  - `write_config(dest: Path, *, root: Path, host: str, pki: dict | None, servers: tuple[str, ...] | None = None) -> Path`. When `pki` is given, it reads `pki["ca"]`, `pki["cert"]` and `pki["key"]`.
  - `implied_ports(cfg: dict) -> list[int]`
  - `child_env(extra_env: dict | None = None) -> dict`
  - `launch_group(config_path: Path, log_path: Path, extra_env: dict | None = None) -> subprocess.Popen`
  - `start_runner(config_path: Path, module: str, params: dict, log_path: Path) -> subprocess.Popen`
  - `listening_addresses(pid: int) -> list[tuple[str, int]]`
  - `wait_ready(cfg: dict, proc: subprocess.Popen, log_path: Path, timeout_s: float = 900.0) -> None`
  - `stop_group(proc: subprocess.Popen, timeout_s: float = 120.0) -> None`
  - `probe_port(host: str, port: int, ca: Path, foreign_cert: Path, foreign_key: Path) -> str`, which returns `"unbound"`, `"refused"` or `"answered: <what>"`

- [ ] **Step 1: Write the config**

Create `helao/deploy/test/configs/goldentls.yml`:

```yaml
# helao/deploy/test/configs/goldentls.yml
# Opt-in TLS end to end (docs/superpowers/specs/2026-12-11-tls-encryption-design.md):
# sim action server, orchestrator, Bokeh live visualizer and Reflex UI, all
# behind mutual TLS. Ports sit 100 above goldenreflex's, so both can run.
#
# The tls: paths are relative, so they resolve against root:. To launch by
# hand, create the PKI first (docs/tls.md):
#   python -m helao.helpers.helao_ca init /tmp/helao-goldentls/pki
#   python -m helao.helpers.helao_ca server /tmp/helao-goldentls/pki station --san "$(hostname)"
#   python -m helao.helpers.helao_ca client /tmp/helao-goldentls/pki operator
#   bash ./helao.sh goldentls
#
# test_goldentls_e2e.py and tls_latency_gate.py launch a copy written to a
# temp dir (absolute tls: paths, their own host and root). A config outside
# helao/deploy cannot auto-detect its deployment, hence the deployment: keys;
# the libraries are named by path for the same reason.
dummy: true
simulation: true
show_debug: true
run_unit_tests: false
experiment_libraries:
  - helao/deploy/test/experiments/simulatews_exp.py
sequence_libraries:
  - helao/deploy/test/sequences/TEST_seq.py
run_type: simulation
root: /tmp/helao-goldentls
log_port: 8190
tls:
  ca: pki/ca.pem
  cert: pki/station.pem
  key: pki/station.key
servers:
  ORCH:
    host: 127.0.0.1
    port: 8101
    group: orchestrator
    fast: async_orch2
    deployment: base
    params: {}
  SIM:
    host: 127.0.0.1
    port: 8102
    group: action
    fast: ws_simulator
    deployment: test
    # One name, two stacks: servers/wssim/bokeh/ and servers/wssim/reflex/
    # both hold wssim_live_vis.
    live_vis: wssim_live_vis
    params: {}
  LIVE:
    host: 127.0.0.1
    port: 5102
    group: visualizer
    bokeh: live_visualizer
    deployment: base
    params:
      doc_name: Websocket Live Visualizer
  UI:
    host: 127.0.0.1
    port: 5110
    group: visualizer
    reflex: helao_ui
    params:
      pages:
        - live
```

- [ ] **Step 2: Write the failing tests**

Create `helao/deploy/test/tests/test_tls_probe.py`:

```python
"""tls_group: the probe tells a locked port from an open one, and the config
copy it writes launches from outside the tree.

These run in every sweep. They start only in-process listeners on 127.0.0.1
and never launch a group; test_goldentls_e2e.py does that, opt-in.
"""

import http.server
import ipaddress
import logging
import socket
import ssl
import threading

import pytest
import zmq

from helao.core.tests.tls_fixtures import make_pki, tls_env
from helao.deploy.test.tests import tls_group
from helao.helpers import tls
from helao.helpers.config_loader import read_validated_config
from helao.helpers.launcher_bootstrap import app_module_path, resolve_app_deployment


class _Ok(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


def _serve(ctx=None):
    """A threaded HTTP server on 127.0.0.1, TLS-wrapped when ``ctx`` is given."""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Ok)
    if ctx is not None:
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture
def pki(tmp_path, monkeypatch):
    p = make_pki(tmp_path)
    tls_env(monkeypatch, p)
    yield p
    tls.reset_tls_cache()


def _probe(port, pki):
    return tls_group.probe_port(
        "127.0.0.1",
        port,
        pki["ca"],
        pki["foreign_client_cert"],
        pki["foreign_client_key"],
    )


def test_mtls_server_is_refused(pki):
    srv = _serve(tls.server_context())
    try:
        assert _probe(srv.server_address[1], pki) == "refused"
    finally:
        srv.shutdown()


def test_plaintext_server_is_reported(pki):
    srv = _serve()
    try:
        result = _probe(srv.server_address[1], pki)
    finally:
        srv.shutdown()
    assert result.startswith("answered"), result
    assert "plaintext HTTP" in result


def test_tls_without_client_cert_requirement_is_reported(pki):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)  # verify_mode CERT_NONE
    ctx.load_cert_chain(str(pki["server_cert"]), str(pki["server_key"]))
    srv = _serve(ctx)
    try:
        result = _probe(srv.server_address[1], pki)
    finally:
        srv.shutdown()
    assert "TLS without client cert" in result, result
    assert "plaintext HTTP" not in result


def test_plain_zmq_rpc_is_reported(pki):
    router = zmq.Context.instance().socket(zmq.ROUTER)
    router.setsockopt(zmq.LINGER, 0)
    port = router.bind_to_random_port("tcp://127.0.0.1")

    def answer():
        if router.poll(15000):
            ident, empty, _ = router.recv_multipart()
            router.send_multipart([ident, empty, b"x"])

    worker = threading.Thread(target=answer, daemon=True)
    worker.start()
    try:
        result = _probe(port, pki)
    finally:
        worker.join(20)
        router.close(linger=0)
    assert "plain ZMQ RPC" in result, result


def test_unbound_port_is_unbound(pki):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert _probe(port, pki) == "unbound"


def test_config_copy_resolves_out_of_tree(tmp_path, pki):
    station = {"ca": pki["ca"], "cert": pki["server_cert"], "key": pki["server_key"]}
    path = tls_group.write_config(
        tmp_path / "cfg", root=tmp_path / "root", host="127.0.0.1", pki=station
    )
    cfg, _ = read_validated_config(str(path))
    assert cfg["tls"] == {k: str(v) for k, v in station.items()}
    assert cfg["root"] == str(tmp_path / "root")
    log = logging.getLogger("test_tls_probe")
    checked = 0
    for server in cfg["servers"].values():
        for code in ("fast", "bokeh"):
            if code in server:
                deployment = resolve_app_deployment(server, server[code], str(path), log)
                app_module_path(deployment, server[code])  # raises if absent
                checked += 1
    assert checked == 3  # ORCH, SIM, LIVE


def test_tls_off_copy_drops_the_block_and_unwanted_servers(tmp_path):
    path = tls_group.write_config(
        tmp_path,
        root=tmp_path / "root",
        host="127.0.0.1",
        pki=None,
        servers=("ORCH", "SIM"),
    )
    cfg, _ = read_validated_config(str(path))
    assert "tls" not in cfg
    assert set(cfg["servers"]) == {"ORCH", "SIM"}


def test_implied_ports_cover_every_offset():
    cfg = {"log_port": 8190, "servers": {"A": {"port": 8101}, "B": {"port": 5110}}}
    assert tls_group.implied_ports(cfg) == sorted(
        {8190, 8101, 8102, 9101, 18101, 5110, 5111, 6110, 15110}
    )


def test_child_env_strips_tls_and_applies_extra(monkeypatch):
    for var in tls_group.TLS_ENV:
        monkeypatch.setenv(var, "/test/client/cert")
    env = tls_group.child_env({"HELAO_TLS_CA": "/deliberate"})
    assert env["HELAO_TLS_CA"] == "/deliberate"
    assert "HELAO_TLS_CERT" not in env and "HELAO_TLS_KEY" not in env
    assert env["PYTHONPATH"] == str(tls_group.REPO)


def test_lan_address_skips_debian_loopback_alias(monkeypatch):
    monkeypatch.setattr(socket, "gethostbyname", lambda name: "127.0.1.1")
    addr = tls_group.lan_address()
    if addr == "127.0.1.1":
        pytest.skip("this host has no default route to read an address from")
    assert not ipaddress.ip_address(addr).is_loopback
```

- [ ] **Step 3: Run the tests and confirm they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/deploy/test/tests/test_tls_probe.py -q`
Expected: collection error, `ImportError: cannot import name 'tls_group' from 'helao.deploy.test.tests'`.

- [ ] **Step 4: Write the helper**

Create `helao/deploy/test/tests/tls_group.py`:

```python
"""Launch, probe and stop the goldentls group (TLS end-to-end helpers).

Not a test module: ``test_goldentls_e2e.py`` and ``tls_latency_gate.py``
import it. It writes a copy of ``configs/goldentls.yml`` with absolute TLS
paths and a chosen host, launches it by full path through ``launch.py``, and
stops it with SIGTERM, which runs the launcher's normal teardown (CTRL-x).
"""

from __future__ import annotations

import ipaddress
import json
import os
import signal
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

import httpx
import msgspec
import psutil
import zmq

from helao.core.rpc.zmq_rpc import RPCRequest
from helao.helpers import helao_ca, tls
from helao.helpers.yml_tools import yml_dumps, yml_load

REPO = Path(__file__).resolve().parents[4]
GOLDENTLS = REPO / "helao" / "deploy" / "test" / "configs" / "goldentls.yml"
TLS_ENV = ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY")
HTTP_GET = b"GET / HTTP/1.1\r\nHost: probe\r\nConnection: close\r\n\r\n"
PROBE_TIMEOUT_S = 3.0


def lan_address() -> str:
    """This host's LAN address: the hostname's, else the default route's.

    Debian-style ``/etc/hosts`` maps the hostname to 127.0.1.1, which would
    turn every LAN probe into a loopback probe. A UDP ``connect`` sends no
    packet; it only asks the kernel which source address the default route
    uses. Returns a loopback address only when there is no route at all.
    """
    addr = socket.gethostbyname(socket.gethostname())
    if not ipaddress.ip_address(addr).is_loopback:
        return addr
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # TEST-NET-1: never routed anywhere
            return s.getsockname()[0]
    except OSError:
        return addr


def make_station_pki(pki_dir: Path, hosts: list[str]) -> dict:
    """A throwaway lab CA with one station cert, one operator cert, and a
    client cert from a second, foreign CA."""
    pki_dir.mkdir(parents=True, exist_ok=True)
    helao_ca.init_ca(pki_dir)
    cert, key = helao_ca.issue_server(pki_dir, "station", hosts)
    client_cert, client_key = helao_ca.issue_client(pki_dir, "operator")
    foreign = pki_dir.parent / f"{pki_dir.name}-foreign"
    foreign.mkdir(parents=True, exist_ok=True)
    helao_ca.init_ca(foreign)
    foreign_cert, foreign_key = helao_ca.issue_client(foreign, "intruder")
    return {
        "dir": pki_dir,
        "ca": pki_dir / "ca.pem",
        "cert": cert,
        "key": key,
        "client_cert": client_cert,
        "client_key": client_key,
        "foreign_ca": foreign / "ca.pem",
        "foreign_cert": foreign_cert,
        "foreign_key": foreign_key,
    }


def write_config(
    dest: Path,
    *,
    root: Path,
    host: str,
    pki: dict | None,
    servers: tuple[str, ...] | None = None,
) -> Path:
    """Write ``dest/goldentls.yml``: goldentls with ``root``, every server on
    ``host``, absolute ``tls:`` paths from ``pki`` (or no block when ``None``),
    and only ``servers`` when given. The file name keeps the prefix
    ``goldentls``."""
    cfg = yml_load(GOLDENTLS)
    cfg["root"] = str(root)
    if servers is not None:
        cfg["servers"] = {k: v for k, v in cfg["servers"].items() if k in servers}
    for server in cfg["servers"].values():
        server["host"] = host
    if pki is None:
        cfg.pop("tls", None)
    else:
        cfg["tls"] = {k: str(pki[k]) for k in ("ca", "cert", "key")}
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / "goldentls.yml"
    path.write_text(yml_dumps(cfg), encoding="utf-8")
    return path


def implied_ports(cfg: dict) -> list[int]:
    """Every port the config implies: each server's port, Reflex backend
    (+1), plate aligner (+1000), ZMQ RPC (+10000), and the log collector."""
    ports = {cfg["log_port"]}
    for server in cfg["servers"].values():
        p = server["port"]
        ports.update({p, p + 1, p + 1000, p + 10000})
    return sorted(ports)


def _tail(log_path: Path, n: int = 40) -> str:
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return "(no launch log)"
    return "\n".join(lines[-n:])


def child_env(extra_env: dict | None = None) -> dict:
    """Env for a launcher or runner child: this process's env minus
    ``HELAO_TLS_*`` (those carry the *test client's* cert), plus ``extra_env``.

    ``launch.py`` spawns children as ``python``, so this interpreter's
    directory goes first on PATH.
    """
    env = {k: v for k, v in os.environ.items() if k not in TLS_ENV}
    env["PYTHONPATH"] = str(REPO)
    env["PATH"] = os.pathsep.join([str(Path(sys.executable).parent), env["PATH"]])
    env.update(extra_env or {})
    return env


def launch_group(
    config_path: Path, log_path: Path, extra_env: dict | None = None
) -> subprocess.Popen:
    """Start ``launch.py <config_path> --no-hot-reload`` from the repo root.

    The group's TLS comes from its config alone: ``launch.py`` strips
    ``HELAO_TLS_*`` from every server it spawns. ``extra_env`` lets a test
    hand the launcher a conflicting ``HELAO_TLS_*`` set to prove that.
    """
    with log_path.open("w", encoding="utf-8") as log:
        return subprocess.Popen(
            [sys.executable, "launch.py", str(config_path), "--no-hot-reload"],
            cwd=REPO,
            env=child_env(extra_env),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )


def start_runner(
    config_path: Path, module: str, params: dict, log_path: Path
) -> subprocess.Popen:
    """Start ``python -m helao.core.runners.launch <config> <module>``.

    The runner takes TLS from the config, like a server, so its env carries no
    ``HELAO_TLS_*``.
    """
    with log_path.open("w", encoding="utf-8") as log:
        return subprocess.Popen(
            [
                sys.executable,
                "-m",
                "helao.core.runners.launch",
                str(config_path),
                module,
                "--params",
                json.dumps(params),
            ],
            cwd=REPO,
            env=child_env(),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )


def listening_addresses(pid: int) -> list[tuple[str, int]]:
    """``(ip, port)`` of every TCP socket process ``pid`` listens on."""
    return [
        (c.laddr.ip, c.laddr.port)
        for c in psutil.Process(pid).net_connections(kind="tcp")
        if c.status == psutil.CONN_LISTEN
    ]


def wait_ready(
    cfg: dict, proc: subprocess.Popen, log_path: Path, timeout_s: float = 900.0
) -> None:
    """Block until every server answers: a FastAPI server POST /get_status 200,
    a Bokeh or Reflex server any HTTP response below 500 on ``/``.

    It uses this process's TLS settings, so the caller sets ``HELAO_TLS_*``
    (and calls ``tls.reset_tls_cache()``) first when the group runs TLS. The
    timeout covers a first Reflex bundle build.
    """
    ctx = tls.client_context()
    pending = dict(cfg["servers"])
    deadline = time.monotonic() + timeout_s
    with httpx.Client(verify=ctx if ctx is not None else True, timeout=5.0) as client:
        while pending:
            if proc.poll() is not None:
                raise RuntimeError(
                    f"launcher exited with {proc.returncode}:\n{_tail(log_path)}"
                )
            if time.monotonic() > deadline:
                raise TimeoutError(
                    f"not ready after {timeout_s}s: {sorted(pending)}\n{_tail(log_path)}"
                )
            for key, server in list(pending.items()):
                host, port = server["host"], server["port"]
                try:
                    if "fast" in server:
                        url = tls.http_url(host, port, "/get_status")
                        ok = client.post(url, json={}).status_code == 200
                    else:
                        url = tls.http_url(host, port, "/")
                        ok = client.get(url).status_code < 500
                except httpx.HTTPError:
                    ok = False
                if ok:
                    del pending[key]
            time.sleep(2.0)


def stop_group(proc: subprocess.Popen, timeout_s: float = 120.0) -> None:
    """SIGTERM the launcher (graceful teardown), SIGKILL it if that hangs.

    The servers carry PR_SET_PDEATHSIG, so they die with a killed launcher.
    """
    if proc.poll() is not None:
        return
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _answers_http(sock: socket.socket) -> bool:
    """Send an HTTP GET on a connected socket: does an HTTP status line come back?"""
    sock.settimeout(PROBE_TIMEOUT_S)
    data = b""
    try:
        sock.sendall(HTTP_GET)
        while len(data) < 5:
            chunk = sock.recv(5 - len(data))
            if not chunk:
                break
            data += chunk
    except OSError:  # ssl.SSLError included: alert, reset, timeout
        return False
    return data == b"HTTP/"


def _plain_answers(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=PROBE_TIMEOUT_S) as s:
            return _answers_http(s)
    except OSError:
        return False


def _tls_answers(
    host: str, port: int, ca: Path, cert: Path | None = None, key: Path | None = None
) -> bool:
    """HTTP over TLS that trusts the lab CA, with an optional client cert.

    The hostname check is off: the question is the client cert, not the name.
    """
    ctx = ssl.create_default_context(cafile=str(ca))
    ctx.check_hostname = False
    if cert is not None:
        ctx.load_cert_chain(str(cert), str(key))
    try:
        with socket.create_connection((host, port), timeout=PROBE_TIMEOUT_S) as raw:
            with ctx.wrap_socket(raw) as s:
                return _answers_http(s)
    except OSError:
        return False


def _zmq_answers(host: str, port: int) -> bool:
    """A plain (NULL-mechanism, no CURVE) ZMQ RPC request: does a reply come back?"""
    sock = zmq.Context.instance().socket(zmq.REQ)
    sock.setsockopt(zmq.LINGER, 0)
    sock.setsockopt(zmq.SNDTIMEO, int(PROBE_TIMEOUT_S * 1000))
    try:
        sock.connect(f"tcp://{host}:{port}")
        sock.send(msgspec.msgpack.encode(RPCRequest(id=1, method="get_status")))
        return bool(sock.poll(int(PROBE_TIMEOUT_S * 1000)) & zmq.POLLIN)
    except zmq.ZMQError:
        return False
    finally:
        sock.close(linger=0)


def probe_port(
    host: str, port: int, ca: Path, foreign_cert: Path, foreign_key: Path
) -> str:
    """``"unbound"``, ``"refused"``, or ``"answered: <clients that got through>"``.

    Every bound port gets all four clients: plaintext HTTP, TLS with no client
    cert, TLS with a foreign CA's client cert, and plain ZMQ RPC. A TLS port
    answers none of them, and neither does a CURVE port.
    """
    try:
        socket.create_connection((host, port), timeout=PROBE_TIMEOUT_S).close()
    except OSError:
        return "unbound"
    answered = []
    if _plain_answers(host, port):
        answered.append("plaintext HTTP")
    if _tls_answers(host, port, ca):
        answered.append("TLS without client cert")
    if _tls_answers(host, port, ca, foreign_cert, foreign_key):
        answered.append("TLS with foreign-CA cert")
    if _zmq_answers(host, port):
        answered.append("plain ZMQ RPC")
    return "answered: " + ", ".join(answered) if answered else "refused"
```

- [ ] **Step 5: Run the tests and confirm they pass**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/deploy/test/tests/test_tls_probe.py -q`
Expected: `10 passed`. `test_lan_address_skips_debian_loopback_alias` may report as skipped, but only on a host with no default route.

Mutation checks, restoring the code after each:
- Make `_plain_answers` return `False`. `test_plaintext_server_is_reported` must fail.
- In `_tls_answers`, drop `ctx.check_hostname = False` and leave the rest unchanged. Every test must still pass, because the fixture's server cert has 127.0.0.1 in its SANs. This shows the hostname flag is not what refuses a client.
- In `lan_address`, return `addr` straight away. `test_lan_address_skips_debian_loopback_alias` must fail.

- [ ] **Step 6: Confirm the plaintext-URL guard still passes**

`tls_group.py` (`f"tcp://{host}:{port}"` in `_zmq_answers`) and `test_tls_probe.py` (`"tcp://127.0.0.1"`) use plaintext ZMQ on purpose: that is the client the probe must see refused. The phase 2 guard, `helao/core/tests/test_plaintext_url_guard.py`, skips every path with a `tests` directory part (`sweep_targets`), so neither file needs an `ALLOWED` entry. Do not add one.

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_plaintext_url_guard.py -q`
Expected: pass, with `test_plaintext_url_guard.py` itself unchanged.

- [ ] **Step 7: Format and commit**

```bash
PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m black helao/deploy/test/tests/tls_group.py helao/deploy/test/tests/test_tls_probe.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/deploy/test/configs/goldentls.yml helao/deploy/test/tests/tls_group.py helao/deploy/test/tests/test_tls_probe.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "test(tls): goldentls config and launch/probe helpers

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: Opt-in end-to-end test

**Files:**
- Create: `helao/deploy/test/tests/test_goldentls_e2e.py`

**Interfaces:**
- Consumes: everything `tls_group` produces (Task 2), including `child_env`, `start_runner` and `listening_addresses`; the runner `helao.deploy.test.runners.simulatews_runner` (`run(orch, wait_time=3.0, data_duration=5.0)`), started through `python -m helao.core.runners.launch <config> <module> --params JSON`; `dispatcher.private_dispatcher`, `dispatcher.close_all_sync_rpc_clients`; `tls.reset_tls_cache`; `premodels.ExperimentPlanMaker`, `premodels.Sequence`; `time_utils.gen_uuid`; `meta_io.meta_glob(root, kind, prefix_pattern)`, `meta_io.read_meta(path) -> dict`; `yml_tools.yml_load`; ORCH private routes `append_sequence` (body `{"sequence": ...}`), `start` and `get_orch_state` (keys `active_sequence`, `last_sequence`); the experiment `SIM_websocket_data(wait_time, data_duration)` from `helao/deploy/test/experiments/simulatews_exp.py`.
- Produces: nothing other tasks import.

- [ ] **Step 1: Write the test**

Create `helao/deploy/test/tests/test_goldentls_e2e.py`:

```python
"""goldentls end to end: launch with mutual TLS on the LAN address, probe every
implied port, and run one sequence through the orchestrator.

Opt-in: set HELAO_TLS_E2E=1. It launches a whole orchestration group (the
first run also builds the Reflex bundle) and takes minutes. Nothing else may
be running on goldentls's ports (8101-8102, 5102, 5110-5111, 8190, 18101-18102).

    HELAO_TLS_E2E=1 PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python \\
        -m pytest helao/deploy/test/tests/test_goldentls_e2e.py -q

The test process acts as an off-host client: HELAO_TLS_* carry the operator
cert, while the group's own TLS comes from its config. The launcher is
deliberately started with HELAO_TLS_* pointing at a FOREIGN CA's certs:
launch.py strips them from every server, so the group must still serve the
config's certs.
"""

import ipaddress
import os
import ssl
import tempfile
import time
from pathlib import Path

import httpx
import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("HELAO_TLS_E2E") != "1",
    reason="set HELAO_TLS_E2E=1 to launch the goldentls group",
)

from helao.core.error import ErrorCodes  # noqa: E402
from helao.deploy.test.tests import tls_group  # noqa: E402
from helao.helpers import dispatcher, tls  # noqa: E402
from helao.helpers.meta_io import meta_glob, read_meta  # noqa: E402
from helao.helpers.premodels import ExperimentPlanMaker, Sequence  # noqa: E402
from helao.helpers.time_utils import gen_uuid  # noqa: E402
from helao.helpers.yml_tools import yml_load  # noqa: E402

#: Fixed (not per-run) so the Reflex bundle built on the first run is reused.
ROOT = Path(tempfile.gettempdir()) / "helao-goldentls-e2e"
SEQUENCE_TIMEOUT_S = 300.0


@pytest.fixture(scope="module")
def group(tmp_path_factory):
    host = tls_group.lan_address()
    if ipaddress.ip_address(host).is_loopback:
        pytest.skip(f"no LAN address on this host (got {host})")
    tmp = tmp_path_factory.mktemp("goldentls")
    pki = tls_group.make_station_pki(tmp / "pki", [host])
    path = tls_group.write_config(tmp / "cfg", root=ROOT, host=host, pki=pki)
    cfg = yml_load(path)
    log = tmp / "launch.log"
    with pytest.MonkeyPatch.context() as mp:
        for var, k in zip(tls_group.TLS_ENV, ("ca", "client_cert", "client_key")):
            mp.setenv(var, str(pki[k]))
        tls.reset_tls_cache()
        foreign_env = {
            "HELAO_TLS_CA": str(pki["foreign_ca"]),
            "HELAO_TLS_CERT": str(pki["foreign_cert"]),
            "HELAO_TLS_KEY": str(pki["foreign_key"]),
        }
        proc = tls_group.launch_group(path, log, extra_env=foreign_env)
        try:
            tls_group.wait_ready(cfg, proc, log)
            yield {"cfg": cfg, "host": host, "pki": pki, "path": path, "tmp": tmp}
        finally:
            dispatcher.close_all_sync_rpc_clients()
            tls_group.stop_group(proc)
            tls.reset_tls_cache()


def test_no_lan_port_answers_without_a_lab_certificate(group):
    cfg, host, pki = group["cfg"], group["host"], group["pki"]
    results = {
        port: tls_group.probe_port(
            host, port, pki["ca"], pki["foreign_cert"], pki["foreign_key"]
        )
        for port in tls_group.implied_ports(cfg)
    }
    answered = {p: r for p, r in results.items() if r not in ("refused", "unbound")}
    assert not answered, answered
    # A group that never bound the LAN address passes the check above. Every
    # declared port, and every FastAPI server's RPC port, must be listening.
    servers = cfg["servers"].values()
    declared = [s["port"] for s in servers]
    declared += [s["port"] + 10000 for s in servers if "fast" in s]
    unbound = [p for p in declared if results[p] == "unbound"]
    assert not unbound, f"declared ports not bound on {host}: {unbound}"


def test_one_sequence_runs_to_completion(group):
    host = group["host"]
    port = group["cfg"]["servers"]["ORCH"]["port"]
    started = time.time()
    params = {"wait_time": 1.0, "data_duration": 2.0}
    epm = ExperimentPlanMaker()
    epm.add("SIM_websocket_data", params)
    seq = Sequence(
        sequence_name="SIM_websocket_data_seq",
        sequence_label="goldentls",
        sequence_params=params,
        planned_experiments=epm.planned_experiments,
        sequence_uuid=gen_uuid(),
        dummy=True,
        simulation=True,
    )
    _, err = dispatcher.private_dispatcher(
        "ORCH", host, port, "append_sequence", json_dict={"sequence": seq.as_dict()}
    )
    assert err == ErrorCodes.none, err
    _, err = dispatcher.private_dispatcher("ORCH", host, port, "start")
    assert err == ErrorCodes.none, err

    deadline = time.monotonic() + SEQUENCE_TIMEOUT_S
    while True:
        state, err = dispatcher.private_dispatcher(
            "ORCH", host, port, "get_orch_state"
        )
        last = (state or {}).get("last_sequence") or {}
        if (
            err == ErrorCodes.none
            and not state["active_sequence"]
            and str(last.get("sequence_uuid")) == str(seq.sequence_uuid)
        ):
            break
        assert time.monotonic() < deadline, f"ORCH state: {state}"
        time.sleep(2.0)
    assert "finished" in last["sequence_status"], last

    acquired = []
    for record in meta_glob(ROOT / "RUNS", "act", "**/*"):
        if record.stat().st_mtime < started:
            continue
        act = read_meta(record)
        if act.get("action_name") == "acquire_data":
            status = act.get("action_status")
            acquired.append([status] if isinstance(status, str) else status or [])
    assert len(acquired) == 2, acquired  # SIM_websocket_data acquires twice
    assert all("finished" in s for s in acquired), acquired


def _url(server: dict) -> tuple[str, str]:
    """(method, url) of a cheap request every server answers."""
    if "fast" in server:
        return "POST", tls.http_url(server["host"], server["port"], "/get_status")
    return "GET", tls.http_url(server["host"], server["port"], "/")


def test_servers_ignore_launcher_tls_env(group):
    """The launcher ran with HELAO_TLS_* naming a foreign CA's certs. Every
    server must still present the config's (lab CA) cert and accept a lab
    client cert, and none may present a cert the foreign CA would vouch for."""
    pki = group["pki"]
    foreign = ssl.create_default_context(cafile=str(pki["foreign_ca"]))
    foreign.load_cert_chain(str(pki["foreign_cert"]), str(pki["foreign_key"]))
    with (
        httpx.Client(verify=tls.client_context(), timeout=10.0) as lab_client,
        httpx.Client(verify=foreign, timeout=10.0) as foreign_client,
    ):
        for key, server in group["cfg"]["servers"].items():
            method, url = _url(server)
            resp = lab_client.request(method, url, json={} if method == "POST" else None)
            assert resp.status_code < 500, f"{key}: {resp.status_code}"
            if method == "POST":
                assert resp.status_code == 200, f"{key}: {resp.status_code}"
            with pytest.raises(httpx.ConnectError):
                foreign_client.request(method, url)


def test_runner_rpc_is_loopback_only(group):
    """A runner in TLS mode serves plaintext RPC on 127.0.0.1 only: nothing it
    listens on may be reachable on the LAN address."""
    host, pki, tmp = group["host"], group["pki"], group["tmp"]
    log = tmp / "runner.log"
    runner = tls_group.start_runner(
        group["path"],
        "helao.deploy.test.runners.simulatews_runner",
        {"wait_time": 5.0, "data_duration": 5.0},
        log,
    )
    try:
        deadline = time.monotonic() + 60.0
        listening = []
        while not listening:
            assert runner.poll() is None, log.read_text(encoding="utf-8")
            assert time.monotonic() < deadline, "runner never listened"
            listening = tls_group.listening_addresses(runner.pid)
            time.sleep(0.5)
        not_loopback = [a for a in listening if not ipaddress.ip_address(a[0]).is_loopback]
        assert not not_loopback, f"runner listens beyond loopback: {not_loopback}"
        for _, port in listening:
            result = tls_group.probe_port(
                host, port, pki["ca"], pki["foreign_cert"], pki["foreign_key"]
            )
            assert result == "unbound", f"runner port {port} on {host}: {result}"
        assert runner.wait(120) == 0, log.read_text(encoding="utf-8")
    finally:
        tls_group.stop_group(runner)
```

- [ ] **Step 2: Confirm it skips in an ordinary sweep**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/deploy/test/tests/test_goldentls_e2e.py -q`
Expected: `4 skipped`. It must not launch anything; `ps -ef | grep launch.py` shows no new launcher.

- [ ] **Step 3: Run it for real (main session, with the user's go-ahead; it launches a group)**

Check that nothing listens on the goldentls ports first: `ss -ltn | grep -E ':(8101|8102|5102|5110|5111|8190|18101|18102)\b'` must print nothing. Then:

Run: `HELAO_TLS_E2E=1 PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/deploy/test/tests/test_goldentls_e2e.py -q`
Expected: `4 passed`. Afterwards, the `ss` check prints nothing again, which shows teardown ran.

Mutation check (scratch copy only, never committed): in a copy of `tls_group.write_config`, skip setting `cfg["tls"]`, so the group launches in plaintext. Rerun. `test_no_lan_port_answers_without_a_lab_certificate` must fail with `plaintext HTTP` on 8101, 8102 and 5102.

If `wait_ready` times out with every server listed as pending, check whether `launch.py` passed the foreign `HELAO_TLS_*` through to its servers. In that case the servers present the foreign `intruder` cert, which the lab client rejects. That is a phase 1 defect (the strip), not a phase 5 one: report it, and do not remove `extra_env` from the fixture.

`test_runner_rpc_is_loopback_only` covers phase 3's runner rule. If it fails with a LAN address in `listening`, that is phase 3's loopback binding, not this test.

- [ ] **Step 4: Format and commit**

```bash
PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m black helao/deploy/test/tests/test_goldentls_e2e.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/deploy/test/tests/test_goldentls_e2e.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "test(tls): opt-in goldentls end-to-end test (port probe + sequence)

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: Latency gate

**Files:**
- Create: `helao/deploy/test/tests/tls_latency_gate.py`
- Test: `helao/deploy/test/tests/test_tls_latency_gate.py`

**Interfaces:**
- Consumes: `tls_group.{REPO, TLS_ENV, make_station_pki, write_config, launch_group, wait_ready, stop_group}` (Task 2); `dispatcher.HTTP_FALLBACKS` (Task 1); `dispatcher.async_private_dispatcher`, `dispatcher.aclose_all_rpc_clients`; `tls.reset_tls_cache`; `ErrorCodes.none`.
- Produces: `percentiles(samples: list[float]) -> tuple[float, float]` and `verdict(off: dict, on: dict) -> tuple[list[str], bool]`, where each dict is `{"samples_ms": list[float], "fallbacks": int}`. Also the constants `N_DISPATCHES = 1000`, `N_WARMUP = 50`, `P50_BUDGET_MS = 0.5`, `P99_BUDGET_MS = 2.0`.

- [ ] **Step 1: Write the failing tests**

Create `helao/deploy/test/tests/test_tls_latency_gate.py`:

```python
"""The latency gate's verdict: budgets from spec 2026-12-11 section 6."""

from helao.deploy.test.tests.tls_latency_gate import (
    P50_BUDGET_MS,
    P99_BUDGET_MS,
    percentiles,
    verdict,
)


def _run(base: float, tail: float | None = None, fallbacks: int = 0) -> dict:
    """1000 samples at ``base``; the top 20 at ``tail``, which puts p99 at ``tail``."""
    samples = [base] * 1000
    if tail is not None:
        samples[-20:] = [tail] * 20
    return {"samples_ms": samples, "fallbacks": fallbacks}


def test_percentiles_read_the_tail():
    assert percentiles(_run(1.0, tail=5.0)["samples_ms"]) == (1.0, 5.0)


def test_within_budget_passes_and_prints_a_table():
    lines, ok = verdict(_run(1.0, tail=1.5), _run(1.4, tail=3.0))
    assert ok, lines
    assert lines[0].split() == ["mode", "p50", "ms", "p99", "ms", "fallbacks"]
    assert lines[-1] == "PASS"


def test_budget_edge_passes():
    off = _run(1.0, tail=2.0)
    on = _run(1.0 + P50_BUDGET_MS, tail=2.0 + P99_BUDGET_MS)
    assert verdict(off, on)[1]


def test_p50_over_budget_fails():
    lines, ok = verdict(_run(1.0), _run(1.6))
    assert not ok
    assert any(line.startswith("FAIL: p50") for line in lines), lines


def test_p99_over_budget_fails():
    lines, ok = verdict(_run(1.0, tail=1.5), _run(1.0, tail=4.0))
    assert not ok
    assert any(line.startswith("FAIL: p99") for line in lines), lines


def test_fallback_in_either_mode_fails():
    for off_fb, on_fb in ((0, 1), (3, 0)):
        lines, ok = verdict(_run(1.0, fallbacks=off_fb), _run(1.0, fallbacks=on_fb))
        assert not ok, (off_fb, on_fb)
        assert any("fell back to HTTP" in line for line in lines), lines
```

- [ ] **Step 2: Run the tests and confirm they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/deploy/test/tests/test_tls_latency_gate.py -q`
Expected: collection error, `ModuleNotFoundError: No module named 'helao.deploy.test.tests.tls_latency_gate'`.

- [ ] **Step 3: Write the gate**

Create `helao/deploy/test/tests/tls_latency_gate.py`:

```python
"""TLS latency gate: no-op dispatches to goldentls's SIM, TLS off then on.

Spec 2026-12-11 section 6. Pass: on-p50 <= off-p50 + 0.5 ms, on-p99 <=
off-p99 + 2 ms, and no dispatch fell back to HTTP(S) in either mode. Prints a
table; exit status 1 on fail. A failure blocks rollout.

It launches goldentls's ORCH and SIM twice on 127.0.0.1 (copies in a temp dir;
no Reflex, no Bokeh), so nothing else may be running on 8101-8102, 8190 or
18101-18102. From the repo root:

    PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python \\
        helao/deploy/test/tests/tls_latency_gate.py

The no-op is SIM's private ``get_status`` route. It is RPC-mirrored, writes
nothing and does no work, so the timing is the transport, which is all that
TLS changes. Each mode is measured in a fresh child process, so no RPC
socket, enrollment or TLS cache carries over from one mode to the other.
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

N_DISPATCHES = 1000
N_WARMUP = 50
P50_BUDGET_MS = 0.5
P99_BUDGET_MS = 2.0


def percentiles(samples: list[float]) -> tuple[float, float]:
    """(p50, p99) of ``samples``."""
    q = statistics.quantiles(samples, n=100, method="inclusive")
    return q[49], q[98]


def verdict(off: dict, on: dict) -> tuple[list[str], bool]:
    """Table lines plus PASS or FAIL lines, and whether the gate passed."""
    off50, off99 = percentiles(off["samples_ms"])
    on50, on99 = percentiles(on["samples_ms"])
    lines = [
        f"{'mode':<8}{'p50 ms':>10}{'p99 ms':>10}{'fallbacks':>11}",
        f"{'off':<8}{off50:>10.3f}{off99:>10.3f}{off['fallbacks']:>11}",
        f"{'on':<8}{on50:>10.3f}{on99:>10.3f}{on['fallbacks']:>11}",
        f"{'delta':<8}{on50 - off50:>10.3f}{on99 - off99:>10.3f}",
        f"{'budget':<8}{P50_BUDGET_MS:>10.3f}{P99_BUDGET_MS:>10.3f}{0:>11}",
    ]
    failures = []
    if on50 > off50 + P50_BUDGET_MS:
        failures.append(
            f"FAIL: p50 rose {on50 - off50:.3f} ms, budget {P50_BUDGET_MS} ms"
        )
    if on99 > off99 + P99_BUDGET_MS:
        failures.append(
            f"FAIL: p99 rose {on99 - off99:.3f} ms, budget {P99_BUDGET_MS} ms"
        )
    for mode, run in (("off", off), ("on", on)):
        if run["fallbacks"]:
            failures.append(
                f"FAIL: {run['fallbacks']} dispatches fell back to HTTP with TLS {mode}"
            )
    return lines + (failures or ["PASS"]), not failures


async def _measure(host: str, port: int, n: int) -> dict:
    """Child side: N_WARMUP untimed, then ``n`` timed dispatches."""
    from helao.core.error import ErrorCodes
    from helao.helpers import dispatcher

    samples = []
    try:
        for i in range(N_WARMUP + n):
            t0 = time.perf_counter()
            _, err = await dispatcher.async_private_dispatcher(
                "SIM", host, port, "get_status", timeout=10, retries=1
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if err != ErrorCodes.none:
                raise RuntimeError(f"dispatch {i} failed: {err}")
            if i >= N_WARMUP:
                samples.append(elapsed_ms)
    finally:
        await dispatcher.aclose_all_rpc_clients()
    return {
        "samples_ms": samples,
        "fallbacks": sum(dispatcher.HTTP_FALLBACKS.values()),
    }


def _run_mode(work: Path, pki: dict | None) -> dict:
    """Parent side: launch ORCH+SIM in one mode, measure in a child, stop."""
    from helao.deploy.test.tests import tls_group
    from helao.helpers import tls
    from helao.helpers.yml_tools import yml_load

    mode = "on" if pki else "off"
    path = tls_group.write_config(
        work / mode,
        root=work / mode / "root",
        host="127.0.0.1",
        pki=pki,
        servers=("ORCH", "SIM"),
    )
    cfg = yml_load(path)
    for var in tls_group.TLS_ENV:
        os.environ.pop(var, None)
    if pki:
        os.environ["HELAO_TLS_CA"] = str(pki["ca"])
        os.environ["HELAO_TLS_CERT"] = str(pki["client_cert"])
        os.environ["HELAO_TLS_KEY"] = str(pki["client_key"])
    tls.reset_tls_cache()  # wait_ready below runs in this process
    log = work / mode / "launch.log"
    proc = tls_group.launch_group(path, log)
    try:
        tls_group.wait_ready(cfg, proc, log, timeout_s=180.0)
        port = cfg["servers"]["SIM"]["port"]
        child = subprocess.run(
            [sys.executable, __file__, "--measure", "127.0.0.1", str(port)],
            cwd=tls_group.REPO,
            env=dict(os.environ, PYTHONPATH=str(tls_group.REPO)),
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
    finally:
        tls_group.stop_group(proc)
    if child.returncode != 0:
        raise RuntimeError(f"TLS {mode} measurement failed:\n{child.stderr[-3000:]}")
    return json.loads(child.stdout.strip().splitlines()[-1])


def main() -> int:
    if sys.argv[1:2] == ["--measure"]:
        host, port = sys.argv[2], int(sys.argv[3])
        print(json.dumps(asyncio.run(_measure(host, port, N_DISPATCHES))))
        return 0

    from helao.deploy.test.tests import tls_group

    work = Path(tempfile.mkdtemp(prefix="helao-tls-gate-"))
    pki = tls_group.make_station_pki(work / "pki", ["127.0.0.1"])
    off = _run_mode(work, None)
    on = _run_mode(work, pki)
    lines, ok = verdict(off, on)
    print(f"{N_DISPATCHES} dispatches of SIM get_status per mode ({work})")
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/deploy/test/tests/test_tls_latency_gate.py -q`
Expected: `6 passed`.

Mutation check: change `if run["fallbacks"]:` to `if mode == "on" and run["fallbacks"]:`. `test_fallback_in_either_mode_fails` must fail. Restore it.

- [ ] **Step 5: Run the gate (main session, with the user's go-ahead; it launches two groups in turn)**

Check that the ports are free: `ss -ltn | grep -E ':(8101|8102|8190|18101|18102)\b'` must print nothing. Then:

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python helao/deploy/test/tests/tls_latency_gate.py; echo "exit=$?"`
Expected: a 5-row table, then `PASS` and `exit=0`. A `FAIL:` line with `exit=1` blocks rollout: report the table to the user verbatim and do not retune the budgets.

- [ ] **Step 6: Format and commit**

```bash
PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m black helao/deploy/test/tests/tls_latency_gate.py helao/deploy/test/tests/test_tls_latency_gate.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/deploy/test/tests/tls_latency_gate.py helao/deploy/test/tests/test_tls_latency_gate.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "test(tls): dispatch latency gate, TLS off vs on

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 5: Playwright check with client certificates

**Files:**
- Create: `helao/deploy/test/tests/browser_check_tls.py`. It is not a pytest module (no `test_` prefix), and it imports nothing from helao, because it runs in a scratch venv.

**Interfaces:**
- Consumes: a goldentls group launched by hand from the in-tree config (Task 2's `goldentls.yml`, PKI at `/tmp/helao-goldentls/pki`); Playwright Python >= 1.46, `browser.new_context(client_certificates=[{"origin", "certPath", "keyPath"}], ignore_https_errors=...)`; SIM action `acquire_data(duration, acquisition_rate)` with body `{"fast_samples_in": []}`; ORCH action `wait(waittime)`.
- Produces: exit status 0 (PASS) or 1, with `FAIL:` lines.

- [ ] **Step 1: Write the script**

Create `helao/deploy/test/tests/browser_check_tls.py`:

```python
"""Headless check of goldentls's Bokeh and Reflex pages over mutual TLS.

Not a pytest module, and not run in the helao env: Playwright lives in a
scratch venv. Needs Playwright >= 1.46 (``client_certificates``).

From the repo root:

    PY=.helao-env/.pixi/envs/default/bin/python
    PKI=/tmp/helao-goldentls/pki
    PYTHONPATH=$PWD $PY -m helao.helpers.helao_ca init $PKI
    PYTHONPATH=$PWD $PY -m helao.helpers.helao_ca server $PKI station --san "$(hostname)"
    PYTHONPATH=$PWD $PY -m helao.helpers.helao_ca client $PKI operator
    bash ./helao.sh goldentls          # another terminal; CTRL-x stops it

    python3 -m venv /tmp/pw-venv && /tmp/pw-venv/bin/pip install playwright==1.62.0
    /tmp/pw-venv/bin/python -m playwright install chromium
    /tmp/pw-venv/bin/python helao/deploy/test/tests/browser_check_tls.py [--pki DIR] [--host H]

Checks:
1. Without a client certificate, neither page loads.
2. With the operator certificate, both pages load without page errors.
3. Live updates: after the script starts a SIM acquisition and an ORCH wait
   (over mTLS), each page's websockets receive frames.

The browser contexts set ``ignore_https_errors``, because Playwright has no
per-context trust anchor for a private CA. The server chain is still verified,
against the lab CA, by this script's own urllib calls, by
test_goldentls_e2e.py and by the station's launch checks.
"""

import argparse
import json
import ssl
import sys
import urllib.request
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

ORCH_PORT, SIM_PORT, LIVE_PORT, UI_PORT = 8101, 8102, 5102, 5110
SETTLE_MS = 8000  # page load to first steady state
LIVE_WINDOW_MS = 10000  # frames counted after the trigger
MIN_FRAMES = 2
ACTIVITY_S = 15  # length of the triggered acquisition and wait


def _post(url: str, ctx: ssl.SSLContext, body: dict) -> int:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, context=ctx, timeout=30) as resp:
        return resp.status


def _trigger(host: str, ctx: ssl.SSLContext) -> None:
    """Make both pages have something to show: SIM streams data, ORCH runs an action."""
    _post(
        f"https://{host}:{SIM_PORT}/SIM/acquire_data?duration={ACTIVITY_S}&acquisition_rate=0.2",
        ctx,
        {"fast_samples_in": []},
    )
    _post(f"https://{host}:{ORCH_PORT}/ORCH/wait?waittime={ACTIVITY_S}", ctx, {})


def _refused_without_cert(browser, url: str) -> bool:
    context = browser.new_context(ignore_https_errors=True)
    try:
        resp = context.new_page().goto(url, wait_until="load", timeout=30000)
        return resp is None or not resp.ok
    except PlaywrightError:
        return True
    finally:
        context.close()


def _check_page(browser, url: str, origin: str, pki: Path, trigger) -> list[str]:
    problems = []
    context = browser.new_context(
        ignore_https_errors=True,
        client_certificates=[
            {
                "origin": origin,
                "certPath": str(pki / "operator.pem"),
                "keyPath": str(pki / "operator.key"),
            }
        ],
    )
    page = context.new_page()
    errors, frames = [], []
    page.on("pageerror", lambda e: errors.append(str(e)[:300]))
    page.on("websocket", lambda ws: ws.on("framereceived", lambda _: frames.append(1)))
    try:
        resp = page.goto(url, wait_until="load", timeout=60000)
        if resp is None or not resp.ok:
            problems.append(
                f"{url}: status {resp.status if resp else 'none'} with a client cert"
            )
            return problems
        page.wait_for_timeout(SETTLE_MS)
        before = len(frames)
        trigger()
        page.wait_for_timeout(LIVE_WINDOW_MS)
        got = len(frames) - before
        if got < MIN_FRAMES:
            problems.append(f"{url}: {got} websocket frames in {LIVE_WINDOW_MS} ms")
        if errors:
            problems.append(f"{url}: page errors {errors[:3]}")
    except PlaywrightError as e:
        problems.append(f"{url}: {str(e)[:300]}")
    finally:
        context.close()
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pki", type=Path, default=Path("/tmp/helao-goldentls/pki"))
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()

    ctx = ssl.create_default_context(cafile=str(args.pki / "ca.pem"))
    ctx.load_cert_chain(str(args.pki / "operator.pem"), str(args.pki / "operator.key"))
    pages = [
        (f"https://{args.host}:{LIVE_PORT}/live_visualizer", LIVE_PORT),
        (f"https://{args.host}:{UI_PORT}/group", UI_PORT),
    ]
    problems = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for url, port in pages:
            if not _refused_without_cert(browser, url):
                problems.append(f"{url}: loaded WITHOUT a client certificate")
            problems += _check_page(
                browser,
                url,
                f"https://{args.host}:{port}",
                args.pki,
                lambda: _trigger(args.host, ctx),
            )
        browser.close()

    for line in problems:
        print(f"FAIL: {line}")
    print("PASS" if not problems else f"{len(problems)} problem(s)")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 2: Check that it compiles in the helao env (no Playwright needed)**

Run: `.helao-env/.pixi/envs/default/bin/python -m py_compile helao/deploy/test/tests/browser_check_tls.py && echo ok`
Expected: `ok`.

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python run_tests.py --list --filter browser_check_tls`
Expected: the file is not listed, because the sweep collects only `test_*.py`.

- [ ] **Step 3: Run it against a launched goldentls (main session, with the user's go-ahead)**

Follow the setup commands in the script's docstring, wait until the launcher shows every server up, then:

Run: `/tmp/pw-venv/bin/python helao/deploy/test/tests/browser_check_tls.py; echo "exit=$?"`
Expected: `PASS` and `exit=0`. Stop the group with CTRL-x.

Mutation check: replace the `client_certificates` list with `[]`. Both pages must report `FAIL:` (a non-OK status or a Playwright error). Restore it.

- [ ] **Step 4: Format and commit**

```bash
PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m black helao/deploy/test/tests/browser_check_tls.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/deploy/test/tests/browser_check_tls.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "test(tls): headless Playwright check with client certificates

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 6: Operator docs

**Files:**
- Create: `docs/tls.md`
- Modify: `CLAUDE.md`. Insert a new `### TLS (opt-in)` section directly before `### Colours` (line 71 at the time of writing).
- Modify: `docs/config-schema.md`. Add a row to the "### Optional" table (after the `alert_config_path` row, line 116), and a paragraph at the end of "## Ports" (before `## Group conventions for \`params:\``).

None of the nine server READMEs under `helao/deploy/base/servers/` and `helao/deploy/test/servers/` documents top-level keys. Each points to `docs/config-schema.md` for them, so the `tls:` block is documented there (see Open questions).

**Interfaces:**
- Consumes: CLI names from the spec (`init`, `server ... --san`, `client ... --p12`, `list`), env vars `HELAO_TLS_CA`, `HELAO_TLS_CERT` and `HELAO_TLS_KEY`, and the file names from Tasks 2 to 5.
- Produces: docs only.

- [ ] **Step 1: Write `docs/tls.md`**

Create `docs/tls.md` with exactly this content:

````markdown
# TLS for helao stations: operator guide

TLS is opt-in, per config. When a config has a `tls:` block, every helao port a
LAN client can reach requires mutual TLS: the client must present a
certificate issued by the lab CA. Without the block, nothing changes.

Design and threat model: `docs/superpowers/specs/2026-12-11-tls-encryption-design.md`.

## What changes in TLS mode

| Listener | Plain mode | TLS mode |
|---|---|---|
| FastAPI action, orchestrator and operator servers (`port`) | `http`/`ws` | `https`/`wss`, client cert required |
| Bokeh visualizers, plate aligner | `http`/`ws` | `https`/`wss`, client cert required |
| ZMQ RPC (`port + 10000`) | plaintext | CURVE; keys enrolled over mTLS (`POST /_rpc_enroll`) |
| Reflex frontend (`port`) | `http` | `https`, client cert required; relays the backend |
| Reflex backend (`port + 1`) | config host | `127.0.0.1` only |
| Log collector (`log_port`) | `127.0.0.1` | unchanged |
| Runner RPC (a runner's `port + 10000`; the port is picked at random in 20000-40000) | the Reflex server's `host` | `127.0.0.1` only, plaintext, no CURVE |

Runners are local processes, so in TLS mode they are reachable only from the
station host itself. A port probe of the LAN address finds them unbound.

Any client with a certificate from the lab CA has full access. There are no
per-user roles.

## 1. Create the lab CA (once)

Run this on an admin machine, not on a station:

```
python -m helao.helpers.helao_ca init D:\helao_ca
```

This writes `ca.pem` (the certificate, safe to copy anywhere) and `ca.key`
(the signing key). **Keep the CA directory offline**: on an encrypted USB
stick or an admin laptop, with a backup. Anyone with `ca.key` can issue a
certificate every station accepts. A station needs only `ca.pem`.

## 2. Issue a station certificate

One certificate per host, shared by every server in the group. Its SANs must
cover every `host:` value in the station's config. `localhost` and
`127.0.0.1` are always added.

```
python -m helao.helpers.helao_ca server D:\helao_ca STATION1 --san STATION1 --san station1.lab.example.edu
```

Copy `ca.pem`, `STATION1.pem` and `STATION1.key` to the station, for example
to `C:\helao_pki\`, then add the block to the station's config:

```yaml
tls:
  ca: C:\helao_pki\ca.pem
  cert: C:\helao_pki\STATION1.pem
  key: C:\helao_pki\STATION1.key
```

A relative path resolves against the config's `root:`.

Before any server starts, `launch.py` checks the files. They must exist and
parse, the key must match the cert, the cert must chain to the CA and carry
serverAuth and clientAuth, it must not have expired, and its SANs must cover
every `host:`. Any failure aborts the launch with a message that names the
file. The launcher warns when the cert expires within 30 days.

## 3. Protect key files

- **Linux:** `helao_ca` writes keys with mode 0600. Keep it that way:
  `chmod 600 /path/STATION1.key`.
- **Windows:** mode 0600 does not apply. Restrict the key to the account that
  runs helao, plus SYSTEM and Administrators, from an elevated prompt:

  ```
  icacls C:\helao_pki\STATION1.key /inheritance:r /grant:r "%USERNAME%:R" "SYSTEM:F" "Administrators:F"
  icacls C:\helao_pki\STATION1.key
  ```

  The second command shows the result. No other user or group should appear.
  Do the same for every `<name>.key` and `.p12` you copy to a PC. `ca.key`
  never leaves the CA directory.

## 4. Issue client certificates (people, scripts, Jupyter)

```
python -m helao.helpers.helao_ca client D:\helao_ca alice --p12
```

`--p12` also writes `alice.p12`, a password-protected bundle for browsers. You
are prompted for the password; it is never a command-line argument. Hand the
`.p12` and its password over by separate channels.

`python -m helao.helpers.helao_ca list D:\helao_ca` shows every issued
certificate with its SANs, key usage and expiry date.

## 5. Browsers

A browser needs two imports: the lab CA as a trusted root (so the station's
certificate is accepted), and the person's `.p12` (so the station accepts the
browser).

**Chrome and Edge on Windows** use the Windows certificate store:

1. Copy `ca.pem` to `lab-ca.crt` and double-click it: *Install Certificate* →
   *Current User* → *Place all certificates in the following store* →
   *Trusted Root Certification Authorities*.
2. Double-click `alice.p12`, choose *Current User*, enter the password, and
   leave the store selection on automatic (*Personal*).
3. Restart the browser. On the first visit it asks which certificate to
   present; pick the lab one.

**Chrome on Linux** uses the NSS database:

```
certutil -d sql:$HOME/.pki/nssdb -A -t "C,," -n helao-lab-ca -i ca.pem
pk12util -d sql:$HOME/.pki/nssdb -i alice.p12
```

**Firefox keeps its own store** on every OS and ignores the steps above:

1. *Settings* → *Privacy & Security* → *Certificates* → *View Certificates*.
2. *Authorities* → *Import* → `ca.pem` → tick *Trust this CA to identify
   websites*.
3. *Your Certificates* → *Import* → `alice.p12` → enter the password.

Without a certificate, the browser shows its own error (for example
`ERR_BAD_SSL_CLIENT_AUTH_CERT` or "certificate required") before any helao
page loads. That is the expected refusal, not a helao fault.

## 6. Scripts and Jupyter

A process that is not launched from a station config turns TLS on with three
env vars. Either all three are set, or none is; a partial set is an error that
names the missing variable.

| Variable | Value |
|---|---|
| `HELAO_TLS_CA` | path to `ca.pem` |
| `HELAO_TLS_CERT` | path to the person's `<name>.pem` |
| `HELAO_TLS_KEY` | path to the person's `<name>.key` |

Set them before the first helao import, for example in the first notebook
cell:

```python
import os
os.environ["HELAO_TLS_CA"] = r"C:\helao_pki\ca.pem"
os.environ["HELAO_TLS_CERT"] = r"C:\helao_pki\alice.pem"
os.environ["HELAO_TLS_KEY"] = r"C:\helao_pki\alice.key"
```

Or set them once per kernel, in the `env` map of the kernel's `kernel.json`.
They take precedence over any config's `tls:` block. helao builds
`https`/`wss` URLs and loads the certificate itself; scripts call the
dispatcher as before.

These variables never reach a station's servers: `launch.py` strips
`HELAO_TLS_*` from every process it spawns, so servers take TLS only from the
config's `tls:` block. Setting them in an environment that also launches
helao is therefore safe.

## 7. Jupyter / JupyterHub on a station host

A station host running JupyterHub serves notebooks to several users, and each
kernel is an off-host-style client of the station's servers. Give the kernels
their own certificate, separate from the host's:

1. On the CA machine, issue a client certificate (clientAuth only, so it
   cannot serve):

   ```
   python -m helao.helpers.helao_ca client D:\helao_ca jupyter
   ```

2. Copy `ca.pem`, `jupyter.pem` and `jupyter.key` to the station host, for
   example to `/etc/helao_pki/`. Make the client key readable only by the
   group of hub users, and keep the host key readable only by the service
   account that runs helao:

   ```
   sudo chown root:<hub-users-group> /etc/helao_pki/jupyter.pem /etc/helao_pki/jupyter.key
   sudo chmod 640 /etc/helao_pki/jupyter.pem /etc/helao_pki/jupyter.key
   sudo chown <helao-service-account> /etc/helao_pki/STATION1.key
   sudo chmod 600 /etc/helao_pki/STATION1.key
   ```

   Anyone in the hub users' group has full access to the station; that group's
   membership is the access control. To cut one person off without rotating
   the CA, remove them from the group. If they may have copied the key, rotate
   the CA (section 10).

3. Set the three variables for every kernel. Either use JupyterHub's
   `jupyterhub_config.py`:

   ```python
   c.Spawner.environment = {
       "HELAO_TLS_CA": "/etc/helao_pki/ca.pem",
       "HELAO_TLS_CERT": "/etc/helao_pki/jupyter.pem",
       "HELAO_TLS_KEY": "/etc/helao_pki/jupyter.key",
   }
   ```

   or set them as env vars on the shared kernel environment: in conda,
   `conda env config vars set -n <env> HELAO_TLS_CA=/etc/helao_pki/ca.pem ...`;
   in pixi, the workspace's `[activation.env]` table. This is safe even when
   the same environment launches helao, because `launch.py` strips
   `HELAO_TLS_*` from the servers it spawns.

4. Restart the hub (or users' servers) so new kernels pick the variables up.
   From a notebook, `from helao.helpers import tls; tls.tls_enabled()` should
   return `True`.

## 8. Changes that apply with TLS off too

The TLS work changed three things for every station, with or without a `tls:`
block. The user accepted these:

- The dispatcher's HTTP calls use pooled `httpx` clients, one per event loop
  (or thread) and timeout profile, with `keepalive_expiry=2.0` s. An idle
  connection is dropped after 2 s, so a restarted peer is reconnected.
- The Reflex frontend's chart relay ignores `HTTP_PROXY`/`HTTPS_PROXY`,
  forwards the request headers to the backend, and times out after 30 s.
- Runners serve their RPC on `127.0.0.1` in TLS mode only. With TLS off they
  bind as before.

## 9. Expiry and renewal

Host and client certificates last 2 years, the CA 10 years.

- `helao_ca list <dir>` shows the expiry dates. Check it when planning a
  station's maintenance.
- `launch.py` warns from 30 days before a station certificate expires, and
  refuses to launch once it has expired.
- To renew, `helao_ca` refuses to overwrite an existing key, so move the old
  `<name>.pem`/`<name>.key` aside first. Then issue again under the same name,
  copy the new pair to the host, and relaunch.

## 10. Revocation: rotate the CA

There is no CRL. To revoke a lost key or a departed user, replace the CA:

1. `helao_ca init` a **new** CA directory.
2. Issue a new certificate for every station and every remaining user.
3. Per station, in the rollout order below: install the new files, update the
   `tls:` paths, and relaunch.
4. In every browser, import the new root and the new `.p12`, then delete the
   old root (Windows: `certmgr.msc` → *Trusted Root Certification
   Authorities*; Firefox: *Authorities* tab). Until the old root is deleted, a
   browser still trusts certificates the old CA signed.
5. Destroy the old `ca.key`.

## 11. Rollout

A station with `tls:` rejects every plaintext caller, so get its off-host
clients ready **before** its config changes: browsers with root + `.p12`,
Jupyter users with env vars, and scripts on other hosts.

1. `goldentls` on the dev workstation. Run the end-to-end test, the latency
   gate and the browser check (below). The gate must pass.
2. One low-risk station, together with its operator browsers and the Jupyter
   users that reach it.
3. The other stations, one at a time.

## 12. Verification tools

| Tool | What it proves | Command (repo root) |
|---|---|---|
| `helao/deploy/test/tests/test_goldentls_e2e.py` | No implied port on the LAN address answers plaintext, a no-cert TLS client, a foreign-CA client or plain ZMQ; one sequence completes | `HELAO_TLS_E2E=1 PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/deploy/test/tests/test_goldentls_e2e.py -q` |
| `helao/deploy/test/tests/tls_latency_gate.py` | Dispatch p50/p99 with TLS on stays within 0.5/2 ms of TLS off, with 0 HTTP fallbacks | `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python helao/deploy/test/tests/tls_latency_gate.py` |
| `helao/deploy/test/tests/browser_check_tls.py` | Bokeh and Reflex `/group` pages load only with a client cert and update live | see the script's docstring (scratch Playwright venv) |

To check a station by hand from another PC, these must all fail:
`curl http://STATION1:<port>/get_status` and
`curl --cacert ca.pem -X POST https://STATION1:<port>/get_status`. This one
must succeed:
`curl --cacert ca.pem --cert alice.pem --key alice.key -X POST https://STATION1:<port>/get_status`.
````

- [ ] **Step 2: Add the CLAUDE.md section**

In `CLAUDE.md`, insert this directly before the line `### Colours`:

```markdown
### TLS (opt-in)

A top-level `tls:` block (`ca`, `cert`, `key` paths; relative paths resolve against `root:`) turns on mutual TLS for every LAN listener in the group:
- FastAPI and Bokeh serve `https`/`wss` and require a client certificate.
- ZMQ RPC uses CURVE, with keys enrolled over mTLS (`/_rpc_enroll`).
- The Reflex backend binds `127.0.0.1`, behind the TLS frontend.

No block means no change. Off-host clients (scripts, Jupyter) opt in with `HELAO_TLS_CA`, `HELAO_TLS_CERT` and `HELAO_TLS_KEY` (all three or none). `helao/helpers/tls.py` is the only reader of these settings. Build URLs with its `http_url`/`ws_url`, never with a hardcoded scheme; an AST guard test enforces this. Certificates come from `python -m helao.helpers.helao_ca`. Operator guide, including browser import, Windows key ACLs, expiry and CA rotation: `docs/tls.md`. The end-to-end proof is the `goldentls` config (`test` deployment), with `test_goldentls_e2e.py` (opt-in, `HELAO_TLS_E2E=1`), `tls_latency_gate.py` and `browser_check_tls.py` under `helao/deploy/test/tests/`.
- `launch.py` strips `HELAO_TLS_*` from every child it spawns. Servers take TLS only from `tls:`, so the env vars are safe in an environment that also launches helao (e.g. a JupyterHub kernel env on a station host).
- Runners in TLS mode serve plaintext RPC on `127.0.0.1` only (no CURVE). They are local processes and never reachable from the LAN.
- These also apply with TLS off: pooled httpx clients with `keepalive_expiry=2.0` s, and a Reflex chart relay that ignores `HTTP_PROXY`, forwards headers, and times out after 30 s.
```

- [ ] **Step 3: Add the config-schema row and the Ports note**

In `docs/config-schema.md`, in the "### Optional" table, add this row directly after the `alert_config_path` row:

```markdown
| `tls` | map | — (TLS off) | Opt-in mutual TLS for every LAN listener of the group: `{ca, cert, key}`, paths to the lab CA certificate and this host's certificate and key. A relative path resolves against `root`. The cert's SANs must cover every server `host`. `launch.py` checks the files before any server starts and aborts on a problem. `HELAO_TLS_CA`/`HELAO_TLS_CERT`/`HELAO_TLS_KEY`, when all set, take precedence. See `docs/tls.md`. |
```

At the end of the "## Ports" section (after the paragraph that ends "...the same wildcard fallback applies."), add:

```markdown
With `tls:` set, the same ports are claimed, but none of them serves plaintext
on the config host. `port` (FastAPI, Bokeh, Reflex frontend) and the aligner
port require mutual TLS. The RPC port accepts only CURVE peers enrolled over
mTLS. The Reflex backend (`port + 1`) binds `127.0.0.1`. The log collector is
on `127.0.0.1` in both modes.
```

- [ ] **Step 4: Check the docs**

Run: `grep -c "HELAO_TLS_CA" docs/tls.md CLAUDE.md docs/config-schema.md`
Expected: every count is at least 1.

Run: `grep -nE "helao/deploy/[a-z]+" docs/tls.md | grep -vE "helao/deploy/(base|test|hte)/"`
Expected: no output (no private deployment is named).

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_tooling_hygiene.py -q`
Expected: pass (the docs-adjacent hygiene sweep, unchanged).

- [ ] **Step 5: Commit**

```bash
git -C /mnt/STORAGE/repos/helao/helao-async add docs/tls.md CLAUDE.md docs/config-schema.md
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "docs(tls): operator guide, CLAUDE.md section, config-schema tls key

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

## Final verification (main session)

- [ ] `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_dispatch_fallback_counter.py helao/deploy/test/tests/test_tls_probe.py helao/deploy/test/tests/test_tls_latency_gate.py helao/deploy/test/tests/test_goldentls_e2e.py -q`. Expected: all pass, with the e2e's 4 tests skipped.
- [ ] TLS-off parity: run the full `run_tests.py` sweep, then compare its failing set against the baseline kept in the job dir. It must be identical, apart from the new test files, which all pass or skip.
- [ ] With the user's go-ahead: the e2e (Task 3, Step 3), the gate (Task 4, Step 5) and the browser check (Task 5, Step 3). Report the gate's table verbatim.
