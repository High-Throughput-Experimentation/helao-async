# TLS Phase 4: Reflex Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** In TLS mode, a Reflex server exposes only its mTLS frontend on the LAN. The backend binds loopback, and the frontend relays every backend route (HTTP and the `/_event` WebSocket) to it. With TLS off, nothing changes.

**Architecture:** A new stdlib-only module, `helao/helpers/reflex_urls.py`, is the single source for "where is the backend": the baked `api_url`, `REFLEX_DEPLOY_URL`, the backend bind host, and the URL local processes use. It takes an explicit `tls` flag. `reflex_launcher.py` replaces `_buffer_proxy` with `BackendRelay`, an ASGI wrapper around the static app. The relay sends matching paths to `http://<backend host>:<port+1>` through one pooled `httpx.AsyncClient`, and relays the WebSocket with a `websockets` client. TLS off keeps the relay's route list at just the chart buffer. Runner feeds and the hot-reload `/runners_busy` probe target `127.0.0.1:<port+1>` when the config has `tls:`.

**Tech Stack:** Python 3.14, uvicorn 0.55, starlette 1.10 / FastAPI 0.165, httpx 0.29, websockets 17.4, reflex 0.11 (`reflex_base`).

**Spec:** `docs/superpowers/specs/2026-12-11-tls-encryption-design.md` (section 4; section 6 "Reflex relay").
**Contract:** `docs/superpowers/specs/2026-12-11-tls-interface-contract.md` (binding). This phase consumes `helao.helpers.tls.{tls_enabled, uvicorn_kwargs, reset_tls_cache}` and `helao.core.tests.tls_fixtures.{make_pki, tls_env}` and redefines none of them.

## Finding: does the exported bundle bake `api_url`? Yes.

- `reflex/utils/build.py:set_env_json()` writes `.web/env.json` at export: `{endpoint.name: endpoint.get_url() for endpoint in constants.Endpoint}` (`reflex_base/constants/event.py:25-44`, `config.api_url + path`, with `http(s)` turned into `ws(s)` for `EVENT`).
- `reflex_base/.templates/web/utils/state.js:4` does `import env from "$/env.json"`, so `EVENT`, `PING`, `UPLOAD`, ... are compiled into the JS bundle.
- `deploy_url` is **not** baked into the frontend: only the sitemap plugin, which helao does not enable, reads it at build. The backend reads it at runtime from `REFLEX_DEPLOY_URL` for its websocket origin check (`reflex/app.py:512-535`).
- **Consequence:** TLS mode changes the baked URL from `http://host:port+1` to `https://host:port`. `api_url` is already a compared stamp field (`reflex_bundle.COMPARED_FIELDS`), so making `api_url_for` TLS-aware puts the TLS mode into the stamp, and a mode switch forces a rebuild. This needs no new stamp field and no `STAMP_SCHEMA` bump. The legacy-fallback check (`choice.reason != api_url`) refuses a plain-mode legacy bundle in TLS mode for the same reason. Task 1 makes `api_url_for` TLS-aware in both the launcher and `build_reflex_bundle.py`, and pins the stamp behaviour with a test.
- **Trap found in the same file:** `state.js:177-199` (`getBackendURL`). When the baked hostname is one of `SAME_DOMAIN_HOSTNAMES` (`localhost`, `0.0.0.0`, `::`, `0:0:0:0:0:0:0:0`) and the page is `https:`, the client **drops the port**, expecting a load balancer on 443. A TLS Reflex server configured with one of those hosts would point every socket at port 443. Task 1 adds a launch refusal and a drift test against `state.js`.

Reflex 0.11 backend routes (relayed by prefix in TLS mode, from `reflex_base.constants.Endpoint`): `/ping`, `/_event` (engine.io ASGI mount), `/_upload` (POST, plus a mounted file tree), `/auth-codespace`, `/_health`, `/_all_routes`. `backend_path` is unset in `rxconfig.py`, so none of them has a prefix. helao's backend routes (`app.build_app`'s `api_transformer`): `GET /xy/buffers/{panel_id}`, `POST /runners/{key}/frame`, `DELETE /runners/{key}`, `GET|POST /runners_busy`. `reflex run --backend-host` exists (`reflex/reflex.py:835-838`) and is passed through to `_run_prod`.

## Global Constraints

- With no `tls:` block (and no `HELAO_TLS_*` env), helao behaves exactly as today: the backend keeps its current bind, the browser talks to `port + 1`, and the relay keeps only the chart-buffer route. The env vars `HELAO_REFLEX_API_URL=http://host:port+1` and `REFLEX_DEPLOY_URL=http://host:port` keep their values.
- TLS mode: `--backend-host 127.0.0.1`. The frontend gets `**uvicorn_kwargs()`. `HELAO_REFLEX_API_URL` and `REFLEX_DEPLOY_URL` are both `https://host:port`. Runner feed and `/runners_busy` target `http://127.0.0.1:<port+1>`.
- Every test binds `127.0.0.1` on ephemeral ports and builds a throwaway CA in `tmp_path` with `tls_fixtures.make_pki`. TLS is switched on with `tls_env(monkeypatch, pki)`.
- Use only the phase-1 names from the contract, never a redefinition. Phase 1 (`helao/helpers/tls.py`, `helao/core/tests/tls_fixtures.py`) must already be merged.
- Never hardcode a colour (`helao/ui/shared/palette.py` rule; none is needed here).
- Never name private deployments in tracked files. Only `base`, `test` and `hte` may appear.
- Open text files with `encoding="utf-8"`.
- Run tests from the repo root: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest <file> -q`.
- Before each commit: `.helao-env/.pixi/envs/default/bin/black <changed files>`. Commits use `git -C /mnt/STORAGE/repos/helao/helao-async`. Subagents never commit; the main session runs the commit steps after user approval.
- Read `helao/ui/reflex/CLAUDE.md` before editing. **New helao imports in `reflex_launcher.py` that run before `compute_stamp` must also be imported by `build_reflex_bundle.py` before its stamp.** Otherwise the two processes' module maps differ and rebuild each other's bundle forever. Every new import here goes through `reflex_bundle` (both import it) or `helao.helpers.tls` (both import it before stamping, Tasks 1 and 3).

## Review Focus

1. **A browser reloads `/runners` (or `/runners/`) in TLS mode.** That page shares a prefix with the backend's `/runners/{key}` routes. The static page must come back, not a backend 404/405. Tests: `test_no_page_route_is_relayed` and the `/runners/` GET in `test_tls_frontend_relays_http_to_the_backend` (Task 2).
2. **The browser opens `/_event` with Reflex's version subprotocol** (`state.js:225`, `protocols: [env.REFLEX_VERSION]`). The relay must accept with the backend's chosen subprotocol, or the browser drops the socket and the page sits at "connecting". Test: `test_tls_frontend_relays_the_event_websocket` asserts `ws.subprotocol` (Task 2).
3. **The station has `HTTP_PROXY` / `ALL_PROXY` set.** The loopback hop must never go through the proxy (httpx `trust_env` and websockets' system-proxy support are both on by default). Tests: the `dead_proxy` fixture used by the HTTP and WS relay tests (Task 2).
4. **A TLS config whose Reflex host is `localhost` or `0.0.0.0`.** Reflex's client drops the port of an https backend URL on those hosts, so the launcher must refuse with a message naming the host instead of serving a page that cannot connect. Tests: `test_tls_refuses_hosts_whose_port_the_browser_drops` and the `state.js` drift test (Task 1).
5. **Hot-reload asks a TLS Reflex server whether runners are busy.** With the backend on loopback, a probe to `host:port+1` is refused, `server_is_idle` reads a refused connection as idle, and the restart kills running runners. Test: `test_reflex_busy_probe_uses_loopback_when_tls_is_on` (Task 4).

---

### Task 1: One source for the Reflex backend's URLs, TLS-aware stamp

**Files:**
- Create: `helao/helpers/reflex_urls.py`
- Modify: `reflex_bundle.py:194-206` (move `backend_port`/`api_url_for` out, re-export them)
- Modify: `build_reflex_bundle.py:97-145` (`build_bundle`: decide TLS after the app import)
- Test: `helao/core/tests/test_reflex_urls.py`

**Interfaces:**
- Consumes: `helao.helpers.tls.tls_enabled() -> bool` (in `build_reflex_bundle.py` only).
- Produces (`helao/helpers/reflex_urls.py`; stdlib-only, no imports):
  - `LOOPBACK: str = "127.0.0.1"`
  - `SAME_DOMAIN_HOSTS: tuple[str, ...]`
  - `backend_port(port: int) -> int`
  - `backend_host(host: str, tls: bool) -> str`
  - `local_backend_url(host: str, port: int, tls: bool) -> str` (always `http://`)
  - `api_url_for(host: str, port: int, tls: bool = False) -> str`
  - `deploy_url_for(host: str, port: int, tls: bool = False) -> str`
  - `tls_host_problem(host: str) -> str` (`""` when fine)
  - `reflex_bundle.api_url_for` / `reflex_bundle.backend_port` stay importable: they are the same objects, re-exported.

- [ ] **Step 0: Check that phase 1 is in place**

Run: `ls helao/helpers/tls.py helao/core/tests/tls_fixtures.py`
Expected: both files are listed. If either is missing, stop and report: this plan depends on phase 1.

- [ ] **Step 1: Write the failing tests**

Create `helao/core/tests/test_reflex_urls.py`:

```python
"""Where each of a Reflex server's two ports is reached from, TLS on and off."""

import pathlib
import re

import reflex_base

import reflex_bundle as rb
from helao.helpers.reflex_urls import (
    SAME_DOMAIN_HOSTS,
    api_url_for,
    backend_host,
    backend_port,
    deploy_url_for,
    local_backend_url,
    tls_host_problem,
)


def test_tls_off_urls_are_unchanged():
    assert backend_port(5010) == 5011
    assert api_url_for("station5", 5010) == "http://station5:5011"
    assert api_url_for("station5", 5010, False) == "http://station5:5011"
    assert deploy_url_for("station5", 5010, False) == "http://station5:5010"
    assert local_backend_url("station5", 5010, False) == "http://station5:5011"
    assert backend_host("station5", False) == "station5"


def test_tls_on_backend_is_reached_through_the_frontend_origin():
    assert api_url_for("station5", 5010, True) == "https://station5:5010"
    assert deploy_url_for("station5", 5010, True) == "https://station5:5010"
    # Local processes skip the relay and talk plain HTTP to the loopback bind.
    assert local_backend_url("station5", 5010, True) == "http://127.0.0.1:5011"
    assert backend_host("station5", True) == "127.0.0.1"


def test_reflex_bundle_reexports_the_same_helpers():
    assert rb.api_url_for is api_url_for
    assert rb.backend_port is backend_port


def test_tls_mode_changes_the_bundle_stamp():
    """The export bakes api_url into env.json, so a mode switch must rebuild."""
    base = {field: "same" for field in rb.COMPARED_FIELDS}
    off = {**base, "api_url": rb.api_url_for("station5", 5010, False)}
    on = {**base, "api_url": rb.api_url_for("station5", 5010, True)}
    assert rb.stamp_mismatch(on, off).startswith("api_url")
    assert rb.stamp_mismatch(off, off) == ""


def test_same_domain_hosts_match_the_reflex_client():
    state_js = (
        pathlib.Path(reflex_base.__file__).parent
        / ".templates"
        / "web"
        / "utils"
        / "state.js"
    )
    match = re.search(
        r"SAME_DOMAIN_HOSTNAMES = \[([^\]]*)\]", state_js.read_text(encoding="utf-8")
    )
    assert match, (
        "reflex moved SAME_DOMAIN_HOSTNAMES; re-check how getBackendURL treats "
        "an https backend URL before trusting tls_host_problem"
    )
    assert tuple(re.findall(r'"([^"]*)"', match.group(1))) == SAME_DOMAIN_HOSTS


def test_tls_refuses_hosts_whose_port_the_browser_drops():
    for host in SAME_DOMAIN_HOSTS:
        assert repr(host) in tls_host_problem(host)
    assert tls_host_problem("127.0.0.1") == ""
    assert tls_host_problem("station5.lab") == ""
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_reflex_urls.py -q`
Expected: collection error, `ModuleNotFoundError: No module named 'helao.helpers.reflex_urls'`.

- [ ] **Step 3: Create `helao/helpers/reflex_urls.py`**

```python
"""Where each of a Reflex server's two ports is reached from.

A Reflex server serves its static frontend on ``port`` and runs the Reflex
backend on ``port + 1``. With TLS off the browser talks to both, as it always
has. With TLS on (spec ``2026-12-11-tls-encryption-design.md`` section 4) the
backend binds loopback, the frontend is the only TLS origin, and it relays the
backend's routes, so the browser's backend URL *is* the frontend's origin.

``tls`` is always passed in, never looked up here. ``reflex_launcher`` and
``build_reflex_bundle`` decide it with ``helao.helpers.tls.tls_enabled()``,
which is the same rule ``uvicorn_kwargs()`` serves the frontend by. Runners and
``launch.py`` read the config's ``tls:`` key instead, because neither installs
the global config ``tls_enabled()`` consults.

Stdlib only: ``reflex_bundle`` re-exports two of these and must stay light.
"""

__all__ = [
    "LOOPBACK",
    "SAME_DOMAIN_HOSTS",
    "api_url_for",
    "backend_host",
    "backend_port",
    "deploy_url_for",
    "local_backend_url",
    "tls_host_problem",
]

LOOPBACK = "127.0.0.1"

#: Hostnames Reflex's browser client treats as "the page's own host". For these
#: it swaps in ``window.location.hostname`` and, on an https page, drops the
#: port, assuming a load balancer on 443, so a TLS frontend on any other port
#: is never reached. Copied from ``SAME_DOMAIN_HOSTNAMES`` in
#: ``reflex_base/.templates/web/utils/state.js``; ``test_reflex_urls.py`` fails
#: when the two drift.
SAME_DOMAIN_HOSTS = ("localhost", "0.0.0.0", "::", "0:0:0:0:0:0:0:0")


def backend_port(port: int) -> int:
    """Return the Reflex backend port for a server whose frontend is on ``port``."""
    return int(port) + 1


def backend_host(host: str, tls: bool) -> str:
    """Return the host the Reflex backend binds: loopback in TLS mode, else ``host``."""
    return LOOPBACK if tls else host


def local_backend_url(host: str, port: int, tls: bool) -> str:
    """Return the base URL a process on the station host uses for the backend.

    Plain HTTP in both modes. In TLS mode the backend listens on loopback only,
    which the spec leaves unencrypted (local users are trusted).
    """
    return f"http://{backend_host(host, tls)}:{backend_port(port)}"


def api_url_for(host: str, port: int, tls: bool = False) -> str:
    """Return the backend URL baked into a bundle (Reflex ``api_url``).

    One definition, used both to build the child environment and to stamp the
    bundle. Two spellings of the same string would make every bundle read as
    stale, or, worse, a genuinely mismatched one read as current. In TLS mode it
    is the frontend's own origin, which relays the backend, so the TLS mode is
    part of the stamp through this field.
    """
    if tls:
        return f"https://{host}:{int(port)}"
    return f"http://{host}:{backend_port(port)}"


def deploy_url_for(host: str, port: int, tls: bool = False) -> str:
    """Return the frontend origin the backend's websocket origin check accepts.

    reflex >= 0.11 prod mode rejects event websockets from any origin but the
    backend's own unless ``REFLEX_DEPLOY_URL`` names the frontend.
    """
    return f"{'https' if tls else 'http'}://{host}:{int(port)}"


def tls_host_problem(host: str) -> str:
    """Explain why a TLS Reflex server cannot use ``host``, or return ``""``."""
    if host in SAME_DOMAIN_HOSTS:
        return (
            f"a TLS Reflex server cannot use host {host!r}: Reflex's browser "
            f"client drops the port of an https backend URL on that host and "
            f"connects to 443 instead, so the page would render and never "
            f"connect. Set the server's host to the station's hostname or "
            f"127.0.0.1."
        )
    return ""
```

- [ ] **Step 4: Re-export from `reflex_bundle.py`**

In `reflex_bundle.py`, after the import block's last line `from typing import NamedTuple, Optional`, add:

```python

# Re-exported (listed in __all__): one definition, shared with runners and
# launch.py, which must not import this module.
from helao.helpers.reflex_urls import api_url_for, backend_port
```

Then delete these two functions (currently `reflex_bundle.py:194-206`):

```python
def backend_port(port: int) -> int:
    """Return the Reflex backend port for a server whose frontend is on ``port``."""
    return int(port) + 1


def api_url_for(host: str, port: int) -> str:
    """Return the backend URL baked into a bundle for ``host``/frontend ``port``.

    One definition, used both to build the child environment and to stamp the
    bundle. Two spellings of the same string would make every bundle read as
    stale, or -- worse -- a genuinely mismatched one read as current.
    """
    return f"http://{host}:{backend_port(port)}"
```

- [ ] **Step 5: Make `build_reflex_bundle.py` bake the same URL the launcher stamps**

In `build_reflex_bundle.py`, replace the body of `build_bundle` from `repo_root = ...` through `import_module("helao.ui.reflex.app")` with the version below, which decides the URL *after* the app import. The current text is:

```python
    repo_root = os.path.dirname(os.path.abspath(__file__))
    world_cfg = read_config(config_arg)
    key, host, port = find_reflex_server(world_cfg, server_key)
    api_url = api_url_for(host, port)
    root = world_cfg.get("root")
    config_prefix = os.path.splitext(os.path.basename(str(config_arg)))[0]
    print(f"config '{config_arg}': Reflex server '{key}' on {host}:{port}")
    print(f"backend URL baked into the bundle: {api_url}")
    print(f"installing to: {install_dir(repo_root, root, config_prefix, key)}")
    if not node_modules_present(repo_root):
        print(
            "no .web/node_modules yet, so this first build also downloads the "
            "npm packages (~270 MB). Later rebuilds take a few seconds and "
            "happen automatically at launch."
        )

    # The export reads the app through the `reflex` CLI in a subprocess, which
    # does not populate *this* process's sys.modules; import it here so the
    # stamp sees the panel modules.
    os.environ["HELAO_REFLEX_CONFIG"] = str(config_arg)
    os.environ["HELAO_REFLEX_SERVER_KEY"] = key
    os.environ["HELAO_REFLEX_API_URL"] = api_url
    import_module("helao.ui.reflex.app")
```

Replace it with:

```python
    repo_root = os.path.dirname(os.path.abspath(__file__))
    world_cfg = read_config(config_arg)
    key, host, port = find_reflex_server(world_cfg, server_key)
    root = world_cfg.get("root")
    config_prefix = os.path.splitext(os.path.basename(str(config_arg)))[0]

    # The export reads the app through the `reflex` CLI in a subprocess, which
    # does not populate *this* process's sys.modules; import it here so the
    # stamp sees the panel modules. The import also installs this config as
    # the global CONFIG (app._load_backend_config), which tls_enabled() reads:
    # the URL baked below must follow the same TLS rule as the launcher's, or
    # the two would rebuild each other's bundle on every run.
    os.environ["HELAO_REFLEX_CONFIG"] = str(config_arg)
    os.environ["HELAO_REFLEX_SERVER_KEY"] = key
    import_module("helao.ui.reflex.app")
    from helao.helpers.tls import tls_enabled

    api_url = api_url_for(host, port, tls_enabled())
    os.environ["HELAO_REFLEX_API_URL"] = api_url
    print(f"config '{config_arg}': Reflex server '{key}' on {host}:{port}")
    print(f"backend URL baked into the bundle: {api_url}")
    print(f"installing to: {install_dir(repo_root, root, config_prefix, key)}")
    if not node_modules_present(repo_root):
        print(
            "no .web/node_modules yet, so this first build also downloads the "
            "npm packages (~270 MB). Later rebuilds take a few seconds and "
            "happen automatically at launch."
        )
```

Leave the remaining `with build_lock(repo_root): ...` block unchanged.

- [ ] **Step 6: Run the tests to verify they pass**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_reflex_urls.py helao/core/tests/test_reflex_bundle.py helao/core/tests/test_reflex_launcher.py -q`
Expected: all pass. The two existing launcher files must still pass, which shows the re-export kept every caller working.

- [ ] **Step 7: Format and commit**

```bash
.helao-env/.pixi/envs/default/bin/black helao/helpers/reflex_urls.py reflex_bundle.py build_reflex_bundle.py helao/core/tests/test_reflex_urls.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/helpers/reflex_urls.py reflex_bundle.py build_reflex_bundle.py helao/core/tests/test_reflex_urls.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(tls): one source for Reflex backend URLs; TLS mode enters the bundle stamp via api_url"
```

---

### Task 2: The frontend's backend relay (HTTP + `/_event` WebSocket)

**Files:**
- Modify: `reflex_launcher.py`: imports (lines 42-71), `__all__` (lines 23-40), and the replacement of `_buffer_proxy` + `_serve_frontend` (lines 408-473)
- Modify: `helao/core/tests/test_reflex_launcher.py`: `test_frontend_proxies_the_buffer_route_to_the_backend` and `test_buffer_proxy_reports_a_dead_backend_as_502` (lines 365-461)
- Test: `helao/core/tests/test_reflex_tls_relay.py` (new)
- Test: `helao/core/tests/test_reflex_relay_routes.py` (new)

**Interfaces:**
- Consumes: `helao.helpers.reflex_urls.local_backend_url` (Task 1), `helao.helpers.tls.{tls_enabled, uvicorn_kwargs, reset_tls_cache}`, `tls_fixtures.{make_pki, tls_env}`.
- Produces (`reflex_launcher.py`):
  - `RELAY_TIMEOUT: float = 30.0`
  - `relay_routes(tls: bool) -> list[tuple[re.Pattern, frozenset[str] | None]]` (`None` = any method, WebSocket included)
  - `relayed(routes, path: str, method: str) -> bool` (`method="WEBSOCKET"` for an upgrade)
  - `class BackendRelay(app, backend_url: str, routes)`: an ASGI callable with `.backend_url` and `.routes`
  - `frontend_app(bundle_dir: str, backend_url: str, tls: bool) -> BackendRelay`
  - `_serve_frontend(bundle_dir: str, host: str, port: int)` keeps its signature (the SIGTERM test calls it through `serve_frontend_then`)
  - `_buffer_proxy` is removed

- [ ] **Step 1: Write the failing relay tests**

Create `helao/core/tests/test_reflex_tls_relay.py`:

```python
"""The Reflex frontend's backend relay, TLS on and off (spec section 4)."""

import contextlib
import socket
import ssl
import threading
import time

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import JSONResponse, Response

import reflex_launcher as rl
from helao.core.tests.tls_fixtures import make_pki, tls_env
from helao.helpers import config_loader
from helao.helpers.tls import reset_tls_cache, uvicorn_kwargs
from helao.ui.reflex.xy_component import BUFFER_ROUTE_PREFIX

DEAD_PROXY = "http://127.0.0.1:9"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@contextlib.contextmanager
def _serve(app, **kwargs):
    """Run ``app`` under uvicorn on an ephemeral loopback port; yield the port."""
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", **kwargs)
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            time.sleep(0.05)
        assert server.started, "test server never started"
        yield port
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def _stub_backend() -> FastAPI:
    """Stands in for the Reflex backend: one route of each kind the relay carries."""
    app = FastAPI()

    @app.post("/runners/{key}/frame")
    async def frame(key: str, request: Request):
        return JSONResponse(
            {
                "key": key,
                "query": request.url.query,
                "body": (await request.body()).decode("utf-8"),
                "x_probe": request.headers.get("x-probe"),
                "host": request.headers.get("host"),
            },
            headers={"x-backend": "yes"},
        )

    @app.get("/ping")
    async def ping():
        return "pong"

    @app.get(f"{BUFFER_ROUTE_PREFIX}/{{panel_id}}")
    async def buffers(panel_id: str):
        return Response(
            b"FRAME" + panel_id.encode(), media_type="application/octet-stream"
        )

    @app.websocket("/_event/")
    async def event(ws: WebSocket):
        offered = ws.scope.get("subprotocols") or [None]
        await ws.accept(subprotocol=offered[0])
        await ws.send_text(f"origin={ws.headers.get('origin')} query={ws.url.query}")
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                return
            if message.get("text") is not None:
                await ws.send_text("echo:" + message["text"])
            else:
                await ws.send_bytes(message["bytes"])

    return app


def _client_ctx(pki, which="client"):
    """Trust the test CA; present ``which``'s cert (``None`` for no cert)."""
    ctx = ssl.create_default_context(cafile=str(pki["ca"]))
    if which:
        ctx.load_cert_chain(str(pki[f"{which}_cert"]), str(pki[f"{which}_key"]))
    return ctx


@pytest.fixture
def pki(tmp_path, monkeypatch):
    monkeypatch.setattr(config_loader, "CONFIG", None)
    keys = make_pki(tmp_path)
    tls_env(monkeypatch, keys)
    yield keys
    reset_tls_cache()


@pytest.fixture
def tls_off(monkeypatch):
    for var in ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(config_loader, "CONFIG", None)
    reset_tls_cache()
    yield
    reset_tls_cache()


@pytest.fixture
def dead_proxy(monkeypatch):
    """A station's proxy settings, pointing nowhere. The loopback hop must ignore them."""
    for var in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(var, DEAD_PROXY)


@pytest.fixture
def bundle(tmp_path):
    root = tmp_path / "bundle_static"
    (root / "runners").mkdir(parents=True)
    (root / "index.html").write_text("<html>static</html>", encoding="utf-8")
    (root / "runners" / "index.html").write_text(
        "<html>runners page</html>", encoding="utf-8"
    )
    return root


def test_tls_frontend_relays_http_to_the_backend(pki, bundle, dead_proxy):
    with _serve(_stub_backend()) as backend_port:
        front = rl.frontend_app(str(bundle), f"http://127.0.0.1:{backend_port}", True)
        with _serve(front, **uvicorn_kwargs()) as port:
            base = f"https://127.0.0.1:{port}"
            with httpx.Client(verify=_client_ctx(pki), trust_env=False) as client:
                resp = client.post(
                    f"{base}/runners/R1/frame?a=1&b=2",
                    content=b'{"x":1}',
                    headers={"x-probe": "p", "content-type": "application/json"},
                )
                assert resp.status_code == 200
                assert resp.json() == {
                    "key": "R1",
                    "query": "a=1&b=2",
                    "body": '{"x":1}',
                    "x_probe": "p",
                    # The browser's Host is dropped; httpx names the backend.
                    "host": f"127.0.0.1:{backend_port}",
                }
                assert resp.headers["x-backend"] == "yes"
                assert client.get(f"{base}/ping").json() == "pong"
                buf = client.get(f"{base}{BUFFER_ROUTE_PREFIX}/panel-x")
                assert buf.content == b"FRAMEpanel-x"
                assert buf.headers["content-type"] == "application/octet-stream"
                # The /runners *page* is the static bundle, not the backend.
                page = client.get(f"{base}/runners/")
                assert page.status_code == 200
                assert "runners page" in page.text


@pytest.mark.parametrize("which", [None, "foreign_client"])
def test_tls_frontend_refuses_a_client_without_a_good_cert(pki, bundle, which):
    with _serve(_stub_backend()) as backend_port:
        front = rl.frontend_app(str(bundle), f"http://127.0.0.1:{backend_port}", True)
        with _serve(front, **uvicorn_kwargs()) as port:
            with httpx.Client(verify=_client_ctx(pki, which), trust_env=False) as c:
                with pytest.raises(httpx.TransportError):
                    c.get(f"https://127.0.0.1:{port}/ping")


@pytest.mark.asyncio
async def test_tls_frontend_relays_the_event_websocket(pki, bundle, dead_proxy):
    from websockets.asyncio.client import connect

    with _serve(_stub_backend()) as backend_port:
        front = rl.frontend_app(str(bundle), f"http://127.0.0.1:{backend_port}", True)
        with _serve(front, **uvicorn_kwargs()) as port:
            origin = f"https://127.0.0.1:{port}"
            async with connect(
                f"wss://127.0.0.1:{port}/_event/?EIO=4&transport=websocket",
                ssl=_client_ctx(pki),
                origin=origin,
                subprotocols=["reflex-version"],
                proxy=None,
                max_size=None,
            ) as ws:
                # Without the backend's subprotocol echoed, a browser drops
                # the socket.
                assert ws.subprotocol == "reflex-version"
                # The backend's origin check sees the browser's Origin.
                assert await ws.recv() == (
                    f"origin={origin} query=EIO=4&transport=websocket"
                )
                await ws.send("hello")
                assert await ws.recv() == "echo:hello"
                # Above websockets' 1 MiB default max_size on the relay's leg.
                big = b"\x00" * (2 * 1024 * 1024)
                await ws.send(big)
                assert await ws.recv() == big


@pytest.mark.asyncio
@pytest.mark.parametrize("which", [None, "foreign_client"])
async def test_tls_frontend_refuses_a_websocket_without_a_good_cert(
    pki, bundle, which
):
    from websockets.asyncio.client import connect
    from websockets.exceptions import WebSocketException

    with _serve(_stub_backend()) as backend_port:
        front = rl.frontend_app(str(bundle), f"http://127.0.0.1:{backend_port}", True)
        with _serve(front, **uvicorn_kwargs()) as port:
            with pytest.raises((OSError, WebSocketException)):
                async with connect(
                    f"wss://127.0.0.1:{port}/_event/?EIO=4&transport=websocket",
                    ssl=_client_ctx(pki, which),
                    proxy=None,
                ) as ws:
                    await ws.recv()


def test_tls_off_relays_only_the_chart_buffer(tls_off):
    routes = rl.relay_routes(False)
    assert rl.relayed(routes, f"{BUFFER_ROUTE_PREFIX}/p1", "GET")
    for path, method in (
        ("/_event/", "WEBSOCKET"),
        ("/ping", "GET"),
        ("/runners/R1/frame", "POST"),
        ("/runners/R1", "DELETE"),
        ("/runners_busy", "GET"),
    ):
        assert not rl.relayed(routes, path, method), (path, method)


def test_serve_frontend_in_tls_mode_is_mtls_and_targets_loopback(
    pki, bundle, monkeypatch
):
    seen = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(app=app, **kw))
    rl._serve_frontend(str(bundle), "station5", 5010)
    expected = uvicorn_kwargs()
    assert expected and all(seen[k] == v for k, v in expected.items())
    assert seen["ssl_cert_reqs"] == ssl.CERT_REQUIRED
    assert seen["app"].backend_url == "http://127.0.0.1:5011"
    assert rl.relayed(seen["app"].routes, "/_event/", "WEBSOCKET")


def test_serve_frontend_with_tls_off_is_plain_and_unchanged(
    tls_off, bundle, monkeypatch
):
    seen = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(app=app, **kw))
    rl._serve_frontend(str(bundle), "station5", 5010)
    assert not any(k.startswith("ssl_") for k in seen)
    assert seen["app"].backend_url == "http://station5:5011"
    assert not rl.relayed(seen["app"].routes, "/_event/", "WEBSOCKET")
```

- [ ] **Step 2: Write the failing route-coverage tests**

Create `helao/core/tests/test_reflex_relay_routes.py`:

```python
"""Every route the Reflex backend registers is relayed in TLS mode, and no page
route is (spec section 4.3). A new backend route without a relay entry would be
unreachable from a TLS browser, since port + 1 is loopback-only there."""

import pathlib
import re

import pytest
from starlette.routing import Route, WebSocketRoute

import reflex_launcher as rl
from helao.helpers import config_loader

pytestmark = pytest.mark.usefixtures("reflex_registration")


@pytest.fixture
def backend():
    """The FastAPI app ``build_app`` hands Reflex as its ``api_transformer``."""
    saved = config_loader.CONFIG
    cfg, _ = config_loader.read_validated_config("goldenreflex")
    config_loader.install_global_config(cfg)
    from helao.ui.reflex.app import build_app

    yield build_app(cfg, "UI").api_transformer
    config_loader.CONFIG = saved


def test_every_helao_backend_route_is_relayed_in_tls_mode(backend):
    routes = rl.relay_routes(True)
    # FastAPI's generated docs are not part of the UI; in TLS mode they stay
    # loopback-only. See the plan's open questions.
    docs = {
        backend.openapi_url,
        backend.docs_url,
        backend.redoc_url,
        backend.swagger_ui_oauth2_redirect_url,
    }
    checked = 0
    for route in backend.routes:
        if isinstance(route, WebSocketRoute):
            methods = {"WEBSOCKET"}
        elif isinstance(route, Route) and route.path not in docs:
            methods = set(route.methods or {"GET"}) - {"HEAD"}
        else:
            continue
        sample = re.sub(r"\{[^}]+\}", "x", route.path)
        for method in methods:
            assert rl.relayed(routes, sample, method), (
                f"{method} {route.path} is registered on the Reflex backend but "
                f"reflex_launcher.relay_routes does not relay it"
            )
        checked += 1
    # buffer, frame, delete, runners_busy: an empty sweep would prove nothing.
    assert checked >= 4


def test_every_reflex_endpoint_is_relayed_in_tls_mode():
    from reflex_base.constants import Endpoint

    rxconfig = pathlib.Path(rl.__file__).parent / rl.APP_DIR / "rxconfig.py"
    # The relay matches the bare endpoint paths; a backend_path would move them.
    assert "backend_path" not in rxconfig.read_text(encoding="utf-8")
    routes = rl.relay_routes(True)
    for endpoint in Endpoint:
        assert rl.relayed(routes, str(endpoint), "GET"), str(endpoint)
    assert rl.relayed(routes, "/_event/", "WEBSOCKET")
    assert rl.relayed(routes, "/_upload/some/file.png", "GET")


def test_no_page_route_is_relayed():
    from helao.ui.reflex.app import SHELL_ROUTES

    routes = rl.relay_routes(True)
    for page in SHELL_ROUTES:
        for path in {page, page.rstrip("/") + "/"}:
            assert not rl.relayed(routes, path, "GET"), path
```

- [ ] **Step 3: Run the new tests to verify they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_reflex_tls_relay.py helao/core/tests/test_reflex_relay_routes.py -q`
Expected: FAIL with `AttributeError: module 'reflex_launcher' has no attribute 'frontend_app'` (and `relay_routes`).

- [ ] **Step 4: Add imports and `__all__` entries to `reflex_launcher.py`**

In the module import block, change

```python
import asyncio
import os
```

to

```python
import asyncio
import contextlib
import os
import re
```

and change

```python
import colorama
import psutil
```

to

```python
import colorama
import httpx
import psutil
```

and change

```python
import time
```

(the last stdlib import) to

```python
import time
from typing import Optional
```

After the `from reflex_bundle import (...)` block (ending `usable_bundle,\n)`), add:

```python
from helao.helpers.reflex_urls import local_backend_url
```

In `__all__`, add `"BackendRelay"` right after `"BUNDLE_DIRNAME"`, `"frontend_app"` right after `"build_env"`, and `"relay_routes"`, `"relayed"` right after `"process_start_time"`.

- [ ] **Step 5: Replace `_buffer_proxy` and `_serve_frontend`**

Delete the whole `def _buffer_proxy(backend_host: str, target_port: int):` function and the whole `def _serve_frontend(bundle_dir: str, host: str, port: int):` function (today `reflex_launcher.py:408-473`; if phase 2 changed their bodies, delete them as they are now). In their place, insert:

```python
#: Seconds the relay waits on the backend for one HTTP request. The chart-buffer
#: proxy this replaces used 10 s; an upload through ``/_upload`` can take longer.
RELAY_TIMEOUT = 30.0

#: Headers the relay never copies, in either direction: hop-by-hop headers
#: (RFC 9110 section 7.6.1), ``host`` (httpx names the backend), and the
#: length/encoding pair, which no longer describe the body once httpx has
#: decoded it. Dropping ``accept-encoding`` keeps the loopback hop uncompressed.
_DROP_HEADERS = frozenset(
    {
        "accept-encoding",
        "connection",
        "content-encoding",
        "content-length",
        "host",
        "keep-alive",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)

_CLIENT: Optional[httpx.AsyncClient] = None
_CLIENT_LOOP: Optional[asyncio.AbstractEventLoop] = None


def _relay_client() -> httpx.AsyncClient:
    """The frontend process's one pooled client for the loopback hop.

    httpx ties a client's connections to the event loop that opened them, so a
    new loop (only ever a test starting another server) gets a new client.
    ``trust_env=False``: a station's ``HTTP_PROXY`` must never capture a
    loopback call.
    """
    global _CLIENT, _CLIENT_LOOP
    loop = asyncio.get_running_loop()
    if _CLIENT is None or _CLIENT_LOOP is not loop:
        # ponytail: the previous loop's client is dropped unclosed; only tests
        # ever switch loops in one process.
        _CLIENT = httpx.AsyncClient(timeout=RELAY_TIMEOUT, trust_env=False)
        _CLIENT_LOOP = loop
    return _CLIENT


def relay_routes(tls: bool) -> list:
    """Return what the frontend relays to the backend: ``[(path regex, methods)]``.

    ``methods`` is a set of HTTP method names, or ``None`` for any method and
    the WebSocket upgrade (``"WEBSOCKET"`` in :func:`relayed`).

    TLS off keeps exactly the one route relayed before: the chart buffer. It is
    registered on the backend, but the browser resolves the chart payload's
    relative URL against the page origin, so without the relay every fetch hit
    the static server and 404'd, and a chart mounted and never painted.

    TLS on adds the rest, because ``port + 1`` is loopback-only: helao's other
    backend routes, matched method-exactly so that a reload of the ``/runners``
    *page* still reaches the static bundle, and every Reflex endpoint as a
    prefix (``/_event`` is a mounted engine.io app, ``/_upload`` a mounted file
    tree). ``test_reflex_relay_routes.py`` fails when the backend registers a
    route this list misses.
    """
    from reflex_base.constants import Endpoint
    from starlette.routing import compile_path

    from helao.ui.reflex.xy_component import BUFFER_ROUTE_PREFIX

    helao_routes = [(f"{BUFFER_ROUTE_PREFIX}/{{panel_id}}", {"GET"})]
    if tls:
        helao_routes += [
            ("/runners/{key}/frame", {"POST"}),
            ("/runners/{key}", {"DELETE"}),
            ("/runners_busy", {"GET", "POST"}),
        ]
    routes: list = [
        (compile_path(path)[0], frozenset(methods)) for path, methods in helao_routes
    ]
    if tls:
        routes += [
            (re.compile(re.escape(str(endpoint)) + r"(/.*)?$"), None)
            for endpoint in Endpoint
        ]
    return routes


def relayed(routes, path: str, method: str) -> bool:
    """Whether a request for ``path`` is relayed (``method="WEBSOCKET"`` for an upgrade)."""
    return any(
        regex.match(path) and (methods is None or method in methods)
        for regex, methods in routes
    )


class BackendRelay:
    """ASGI wrapper that relays matching requests to the Reflex backend.

    Everything else goes to ``app``, the static bundle. Because it wraps the
    whole app, the static mount at ``/`` (which swallows every path) is always
    tried last.

    Args:
        app: The ASGI app serving the exported bundle.
        backend_url: ``http://host:port`` of the backend.
        routes: :func:`relay_routes` output.
    """

    def __init__(self, app, backend_url: str, routes):
        self.app = app
        self.backend_url = backend_url
        self.routes = routes

    async def __call__(self, scope, receive, send):
        kind = scope["type"]
        if kind == "http" and relayed(self.routes, scope["path"], scope["method"]):
            from starlette.requests import Request

            response = await self._http(Request(scope, receive))
            await response(scope, receive, send)
        elif kind == "websocket" and relayed(self.routes, scope["path"], "WEBSOCKET"):
            from starlette.websockets import WebSocket

            await self._websocket(WebSocket(scope, receive, send))
        else:
            await self.app(scope, receive, send)

    async def _http(self, request):
        """Forward method, path, query, headers and body; return the backend's answer."""
        from starlette.responses import Response

        query = request.url.query
        url = f"{self.backend_url}{request.url.path}" + (f"?{query}" if query else "")
        headers = [
            (key, value)
            for key, value in request.headers.items()
            if key not in _DROP_HEADERS
        ]
        try:
            upstream = await _relay_client().request(
                request.method, url, headers=headers, content=await request.body()
            )
        except httpx.HTTPError as exc:
            # The chart keeps its last good frame on a non-200, so a backend
            # blip degrades to a stale chart rather than a blank one.
            return Response(f"backend unreachable: {exc}", 502)
        response = Response(upstream.content, upstream.status_code)
        response.raw_headers += [
            (key.encode("latin-1"), value.encode("latin-1"))
            for key, value in upstream.headers.multi_items()
            if key.lower() not in _DROP_HEADERS
        ]
        return response

    async def _websocket(self, browser):
        """Relay frames both ways between the browser and a backend socket."""
        from websockets.asyncio.client import connect
        from websockets.exceptions import WebSocketException

        query = browser.url.query
        url = (
            self.backend_url.replace("http://", "ws://", 1)
            + browser.url.path
            + (f"?{query}" if query else "")
        )
        try:
            backend = await connect(
                url,
                # The backend's prod origin check compares this against
                # REFLEX_DEPLOY_URL, which is the frontend's own origin.
                origin=browser.headers.get("origin"),
                # Reflex's client offers its version as a subprotocol; the
                # browser drops a socket accepted without the server's choice.
                subprotocols=browser.scope.get("subprotocols") or None,
                additional_headers=[
                    (key, value)
                    for key, value in browser.headers.items()
                    if key == "cookie"
                ],
                # State deltas can exceed websockets' 1 MiB default.
                max_size=None,
                # engine.io runs its own heartbeat over this socket.
                ping_interval=None,
                compression=None,
                proxy=None,
            )
        except (OSError, WebSocketException):
            # Refusing the upgrade reads in the browser as Reflex's own
            # "cannot connect" state, which is what a dead backend is.
            await browser.close(code=1011)
            return
        await browser.accept(subprotocol=backend.subprotocol)

        async def browser_to_backend():
            while True:
                message = await browser.receive()
                if message["type"] == "websocket.disconnect":
                    return
                text = message.get("text")
                await backend.send(text if text is not None else message["bytes"])

        async def backend_to_browser():
            async for data in backend:
                if isinstance(data, str):
                    await browser.send_text(data)
                else:
                    await browser.send_bytes(data)

        tasks = [
            asyncio.create_task(browser_to_backend()),
            asyncio.create_task(backend_to_browser()),
        ]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await backend.close()
            with contextlib.suppress(Exception):  # already closed by the browser
                await browser.close()


def frontend_app(bundle_dir: str, backend_url: str, tls: bool) -> BackendRelay:
    """Build the frontend ASGI app: the static bundle behind the backend relay."""
    from fastapi import FastAPI
    from fastapi.staticfiles import StaticFiles

    static_app = FastAPI()
    # StaticFiles at "/" swallows every path below it; the relay wrapping this
    # app is checked first, so the static mount is in effect mounted last.
    static_app.mount("/", StaticFiles(directory=bundle_dir, html=True), name="frontend")
    return BackendRelay(static_app, backend_url, relay_routes(tls))


def _serve_frontend(bundle_dir: str, host: str, port: int):
    """Serve the exported static frontend. Blocks until interrupted.

    In TLS mode this is the server's only TLS origin (spec section 4.2): uvicorn
    gets the mTLS settings, and the relay carries every backend route to the
    loopback-only backend.
    """
    import uvicorn

    from helao.helpers.tls import tls_enabled, uvicorn_kwargs

    tls = tls_enabled()
    uvicorn.run(
        frontend_app(bundle_dir, local_backend_url(host, port, tls), tls),
        host=host,
        port=port,
        log_level="warning",
        timeout_graceful_shutdown=FRONTEND_SHUTDOWN_TIMEOUT,
        **uvicorn_kwargs(),
    )
```

- [ ] **Step 6: Port the two existing buffer-proxy tests to `frontend_app`**

In `helao/core/tests/test_reflex_launcher.py`, replace the whole function `test_frontend_proxies_the_buffer_route_to_the_backend` with:

```python
def test_frontend_proxies_the_buffer_route_to_the_backend():
    """The blank-chart bug this guards, seen in a live browser.

    The chart-buffer route lives on the Reflex backend (port + 1), but pages
    are served from the frontend port, and the browser resolves the payload's
    relative URL against the page origin. Every fetch hit the static server and
    404'd, so the chart mounted and never painted -- while the state stream
    looked entirely healthy, latest-value table and all.
    """
    import threading

    import uvicorn
    from fastapi import FastAPI
    from fastapi.responses import Response
    from fastapi.testclient import TestClient

    from helao.ui.reflex.xy_component import BUFFER_ROUTE_PREFIX

    backend = FastAPI()

    @backend.get(f"{BUFFER_ROUTE_PREFIX}/{{panel_id}}")
    async def buffers(panel_id: str, v: int):
        if v != 7:
            return Response(status_code=404)
        return Response(
            content=b"FRAME" + panel_id.encode(),
            media_type="application/octet-stream",
        )

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        backend_free = probe.getsockname()[1]

    server = uvicorn.Server(
        uvicorn.Config(backend, host="127.0.0.1", port=backend_free, log_level="error")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        assert server.started, "test backend never started"

        with tempfile.TemporaryDirectory() as bundle:
            with open(os.path.join(bundle, "index.html"), "w", encoding="utf-8") as fh:
                fh.write("<html></html>")
            # The same app _serve_frontend hands uvicorn, TLS off.
            front = rl.frontend_app(bundle, f"http://127.0.0.1:{backend_free}", False)

            client = TestClient(front)
            ok = client.get(f"{BUFFER_ROUTE_PREFIX}/panel-x?v=7")
            assert ok.status_code == 200, "buffer route did not reach the backend"
            assert ok.content == b"FRAMEpanel-x"
            assert ok.headers["content-type"] == "application/octet-stream"
            # A stale version must still 404 through, not become a 200.
            assert client.get(f"{BUFFER_ROUTE_PREFIX}/panel-x?v=6").status_code == 404
            # The static mount still serves the app.
            assert client.get("/").status_code == 200
    finally:
        server.should_exit = True
        thread.join(timeout=10)
```

Replace the whole function `test_buffer_proxy_reports_a_dead_backend_as_502` with:

```python
def test_buffer_proxy_reports_a_dead_backend_as_502(tmp_path):
    """A 502 keeps the chart on its last good frame; a raised exception would
    surface as an opaque 500 and tell nobody which side failed."""
    from fastapi.testclient import TestClient

    from helao.ui.reflex.xy_component import BUFFER_ROUTE_PREFIX

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        dead_port = probe.getsockname()[1]

    front = rl.frontend_app(str(tmp_path), f"http://127.0.0.1:{dead_port}", False)
    resp = TestClient(front).get(f"{BUFFER_ROUTE_PREFIX}/panel-x?v=1")
    assert resp.status_code == 502
    assert "unreachable" in resp.text
```

- [ ] **Step 7: Run all relay and launcher tests**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_reflex_tls_relay.py helao/core/tests/test_reflex_relay_routes.py helao/core/tests/test_reflex_launcher.py -q`
Expected: all pass, including `test_sigterm_still_runs_the_backend_cleanup`, which serves through the new `_serve_frontend` with TLS off.

- [ ] **Step 8: Mutation-check the Review Focus tests**

Each check: make the change, run the named test, confirm it FAILS, then revert. Use `git -C /mnt/STORAGE/repos/helao/helao-async diff --stat` afterwards to confirm only the intended files differ.
1. In `relay_routes`, change `("/runners/{key}", {"DELETE"})` to `("/runners/{key}", None)` and add `(re.compile(r"/runners(/.*)?$"), None)` to `routes`. `test_no_page_route_is_relayed` must fail.
2. In `_websocket`, change `await browser.accept(subprotocol=backend.subprotocol)` to `await browser.accept()`. `test_tls_frontend_relays_the_event_websocket` must fail.
3. In `_relay_client`, drop `trust_env=False`. `test_tls_frontend_relays_http_to_the_backend` must fail (502 through the dead proxy).
4. In `_websocket`, drop `max_size=None`. `test_tls_frontend_relays_the_event_websocket` must fail on the 2 MiB frame.

- [ ] **Step 9: Format and commit**

```bash
.helao-env/.pixi/envs/default/bin/black reflex_launcher.py helao/core/tests/test_reflex_launcher.py helao/core/tests/test_reflex_tls_relay.py helao/core/tests/test_reflex_relay_routes.py
git -C /mnt/STORAGE/repos/helao/helao-async add reflex_launcher.py helao/core/tests/test_reflex_launcher.py helao/core/tests/test_reflex_tls_relay.py helao/core/tests/test_reflex_relay_routes.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(tls): Reflex frontend relays backend HTTP and /_event WS; mTLS frontend"
```

---

### Task 3: Launcher TLS wiring: loopback backend, URL env, host refusal

**Files:**
- Modify: `reflex_launcher.py`: `build_env` (lines 285-309), new `backend_args`, and the `__main__` block (port preflight, backend spawn, wait, log lines)
- Test: `helao/core/tests/test_reflex_launcher.py` (append)

**Interfaces:**
- Consumes: `helao.helpers.reflex_urls.{LOOPBACK, backend_host, deploy_url_for, tls_host_problem, api_url_for}` (Task 1), `helao.helpers.tls.tls_enabled`.
- Produces:
  - `build_env(config_path, server_key, host, port, root, tls: bool = False) -> dict`
  - `backend_args(port: int, tls: bool) -> list[str]`: the arguments after `python -m reflex`

- [ ] **Step 1: Write the failing tests**

Append to `helao/core/tests/test_reflex_launcher.py`:

```python
def test_build_env_with_tls_off_keeps_todays_urls():
    env = rl.build_env("golden.yml", "UI", "station5", 5010, None, tls=False)
    assert env["HELAO_REFLEX_API_URL"] == "http://station5:5011"
    assert env["REFLEX_DEPLOY_URL"] == "http://station5:5010"
    assert env == rl.build_env("golden.yml", "UI", "station5", 5010, None)


def test_build_env_in_tls_mode_points_the_browser_at_the_frontend_origin():
    env = rl.build_env("golden.yml", "UI", "station5", 5010, None, tls=True)
    assert env["HELAO_REFLEX_API_URL"] == "https://station5:5010"
    assert env["REFLEX_DEPLOY_URL"] == "https://station5:5010"
    assert env["HELAO_REFLEX_BACKEND_PORT"] == "5011"


def test_backend_binds_loopback_only_in_tls_mode():
    off = rl.backend_args(5010, tls=False)
    assert off == ["run", "--env", "prod", "--backend-only", "--backend-port", "5011"]
    assert rl.backend_args(5010, tls=True) == off + ["--backend-host", "127.0.0.1"]


def test_launcher_main_wires_tls_through_the_helpers():
    """The __main__ block cannot run in a unit test; pin its TLS wiring."""
    import inspect

    src = inspect.getsource(rl)
    assert "tls = tls_enabled()" in src
    assert "tls_host_problem(servHost)" in src
    assert "api_url_for(servHost, servPort, tls)" in src
    assert "backend_args(servPort, tls)" in src
    assert "build_env(confArg, server_key, servHost, servPort, root, tls)" in src
    assert "backend_bind = backend_host(servHost, tls)" in src
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_reflex_launcher.py -q -k "tls or loopback"`
Expected: FAIL with `TypeError: build_env() got an unexpected keyword argument 'tls'` and `AttributeError: ... 'backend_args'`.

- [ ] **Step 3: Extend the `reflex_urls` import and `__all__`**

Change the line added in Task 2

```python
from helao.helpers.reflex_urls import local_backend_url
```

to

```python
from helao.helpers.reflex_urls import (
    LOOPBACK,
    backend_host,
    deploy_url_for,
    local_backend_url,
    tls_host_problem,
)
```

Add `"backend_args"` to `__all__`.

- [ ] **Step 4: Replace `build_env` and add `backend_args`**

Replace the whole `build_env` function with:

```python
def build_env(
    config_path: str, server_key: str, host: str, port: int, root, tls: bool = False
):
    """Return the child environment for the Reflex backend process.

    Args:
        config_path: Config argument forwarded to the child.
        server_key: Config key of this Reflex server.
        host: Host the servers bind to.
        port: Frontend port; the backend uses ``port + 1``.
        root: HELAO output root, or ``None``.
        tls: TLS mode: the browser reaches the backend through the frontend's
            https origin instead of ``port + 1``.

    Returns:
        dict: A copy of the parent environment plus the HELAO Reflex vars.
    """
    env = dict(os.environ)
    env["HELAO_REFLEX_SERVER_KEY"] = server_key
    env["HELAO_REFLEX_CONFIG"] = str(config_path)
    env["HELAO_REFLEX_FRONTEND_PORT"] = str(port)
    env["HELAO_REFLEX_BACKEND_PORT"] = str(backend_port(port))
    env["HELAO_REFLEX_API_URL"] = api_url_for(host, port, tls)
    # reflex >= 0.11 prod mode rejects event websockets from any origin but
    # the backend's own (port + 1) unless deploy_url names the frontend. In TLS
    # mode the relay forwards the browser's Origin unchanged, so this is the
    # frontend's https origin.
    env["REFLEX_DEPLOY_URL"] = deploy_url_for(host, port, tls)
    if root:
        env["HELAO_REFLEX_ROOT"] = str(root)
    return env


def backend_args(port: int, tls: bool) -> list:
    """Return the arguments after ``python -m reflex`` that start the backend.

    In TLS mode the backend binds loopback (spec section 4.1); the frontend
    relays it, so ``port + 1`` is never on the LAN. With TLS off no host is
    passed and the backend keeps Reflex's own default bind, as before.
    """
    args = [
        "run",
        "--env",
        "prod",
        "--backend-only",
        "--backend-port",
        str(backend_port(port)),
    ]
    if tls:
        args += ["--backend-host", LOOPBACK]
    return args
```

- [ ] **Step 5: Decide the TLS mode once in `__main__`**

Replace

```python
    servHost = server_config["host"]
    servPort = server_config["port"]
```

with

```python
    servHost = server_config["host"]
    servPort = server_config["port"]

    # Decided once, by the rule uvicorn_kwargs() serves the frontend with, so
    # the baked URL, the backend bind and the frontend always agree.
    # build_reflex_bundle.py imports helao.helpers.tls too, so both processes'
    # stamp module maps still match.
    from helao.helpers.tls import tls_enabled

    tls = tls_enabled()
    if tls and tls_host_problem(servHost):
        LOGGER.error(tls_host_problem(servHost))
        sys.exit(1)
```

Replace

```python
    api_url = api_url_for(servHost, servPort)
```

with

```python
    api_url = api_url_for(servHost, servPort, tls)
```

- [ ] **Step 6: Point the port preflight at the backend's real bind**

Replace

```python
    for label, probe_port in (
        ("frontend", servPort),
        ("backend", backend_port(servPort)),
    ):
        conflict = port_holder(servHost, probe_port)
```

with

```python
    backend_bind = backend_host(servHost, tls)
    for label, probe_host, probe_port in (
        ("frontend", servHost, servPort),
        ("backend", backend_bind, backend_port(servPort)),
    ):
        conflict = port_holder(probe_host, probe_port)
```

- [ ] **Step 7: Spawn the backend with `backend_args` and wait on its bind**

Replace

```python
    backend = subprocess.Popen(
        [
            # `sys.executable -m reflex`, not bare `reflex`: launching this file
            # by absolute interpreter path without the env on PATH otherwise dies
            # with FileNotFoundError. build_reflex_bundle already spawns this way.
            sys.executable,
            "-m",
            "reflex",
            "run",
            "--env",
            "prod",
            "--backend-only",
            "--backend-port",
            str(backend_port(servPort)),
        ],
        cwd=os.path.join(helao_repo_root, APP_DIR),
        env=build_env(confArg, server_key, servHost, servPort, root),
```

with

```python
    backend_cmd = backend_args(servPort, tls)
    backend = subprocess.Popen(
        [
            # `sys.executable -m reflex`, not bare `reflex`: launching this file
            # by absolute interpreter path without the env on PATH otherwise dies
            # with FileNotFoundError. build_reflex_bundle already spawns this way.
            sys.executable,
            "-m",
            "reflex",
            *backend_cmd,
        ],
        cwd=os.path.join(helao_repo_root, APP_DIR),
        env=build_env(confArg, server_key, servHost, servPort, root, tls),
```

Replace

```python
    problem = wait_for_backend(
        backend, servHost, backend_port(servPort), BACKEND_START_TIMEOUT
    )
    if problem:
        # Serving the frontend anyway would produce a page whose only symptom is
        # a websocket error, with the real cause absent from every log.
        LOGGER.error(
            f"{problem}. The frontend will not be served. Run the same command "
            f"by hand from {APP_DIR} to see its output: "
            f"reflex run --env prod --backend-only --backend-port "
            f"{backend_port(servPort)}"
        )
```

with

```python
    problem = wait_for_backend(
        backend, backend_bind, backend_port(servPort), BACKEND_START_TIMEOUT
    )
    if problem:
        # Serving the frontend anyway would produce a page whose only symptom is
        # a websocket error, with the real cause absent from every log.
        LOGGER.error(
            f"{problem}. The frontend will not be served. Run the same command "
            f"by hand from {APP_DIR} to see its output: "
            f"reflex {' '.join(backend_cmd)}"
        )
```

Replace

```python
        f"started {server_key}: frontend {servHost}:{servPort}, "
        f"backend {servHost}:{backend_port(servPort)}"
```

with

```python
        f"started {server_key}: frontend {servHost}:{servPort}"
        f"{' (TLS)' if tls else ''}, backend {backend_bind}:{backend_port(servPort)}"
```

Replace (in `_parent_died`)

```python
                f"so it does not hold {servHost}:{servPort} and "
                f"{servHost}:{backend_port(servPort)}"
```

with

```python
                f"so it does not hold {servHost}:{servPort} and "
                f"{backend_bind}:{backend_port(servPort)}"
```

- [ ] **Step 8: Run the tests to verify they pass**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_reflex_launcher.py helao/core/tests/test_reflex_tls_relay.py -q`
Expected: all pass.

- [ ] **Step 9: Format and commit**

```bash
.helao-env/.pixi/envs/default/bin/black reflex_launcher.py helao/core/tests/test_reflex_launcher.py
git -C /mnt/STORAGE/repos/helao/helao-async add reflex_launcher.py helao/core/tests/test_reflex_launcher.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(tls): Reflex backend binds loopback in TLS mode; https URL env; refuse same-domain hosts"
```

---

### Task 4: Local callers reach the loopback backend (runner feed, hot-reload probe)

**Files:**
- Modify: `helao/core/runners/micro_orch.py:60` (import) and `:535-543` (`feed_urls`)
- Modify: `launch.py:77` (import), `:2007-2045` (`server_is_idle`), `:2771` (caller)
- Test: `helao/core/tests/test_micro_orch_group_state.py` (append), `helao/core/tests/test_hot_reload_runners_busy.py` (append)

**Interfaces:**
- Consumes: `helao.helpers.reflex_urls.local_backend_url(host, port, tls)` (Task 1).
- Produces: `MicroOrch.feed_urls()` returns `http://127.0.0.1:<port+1>` per Reflex entry when `world_cfg["tls"]` is set. `launch.server_is_idle(group, server_entry, tls: bool = False)`.
- `runner_feed.RunnerGraphFeed` needs no change: it posts to whatever `feed_urls()` returns.

TLS is read from the config's `tls:` key here, not `tls_enabled()`. Both `launch.py` and a runner process now install the global config that `tls_enabled()` reads when the config sets `tls:`; this code still reads the `tls:` key directly so it does not depend on that install.

- [ ] **Step 1: Write the failing tests**

Append to `helao/core/tests/test_micro_orch_group_state.py`:

```python
def test_feed_urls_target_loopback_when_the_group_runs_tls(tmp_path):
    """In TLS mode the Reflex backend listens on 127.0.0.1 only; runners are
    local processes and post there over plain HTTP."""
    orch = _make_orch(
        str(tmp_path),
        {"UI": {"host": "10.0.0.5", "port": 8100, "reflex": "helao_ui"}},
    )
    orch.world_cfg["tls"] = {"ca": "ca.pem", "cert": "host.pem", "key": "host.key"}
    assert orch.feed_urls() == ["http://127.0.0.1:8101"]
```

Append to `helao/core/tests/test_hot_reload_runners_busy.py`:

```python
def test_reflex_busy_probe_uses_loopback_when_tls_is_on(monkeypatch):
    """A refused probe reads as idle, so probing host:port+1 in TLS mode would
    restart a Reflex server mid-run and kill its runners."""
    urls = []

    def get(url, timeout, **kwargs):
        urls.append(url)
        return Resp(200, {"busy": True})

    monkeypatch.setattr(launch.requests, "get", get)
    assert launch.server_is_idle("visualizer", ENTRY, tls=True) is False
    assert urls == ["http://127.0.0.1:8101/runners_busy"]


def test_hot_reload_passes_the_config_tls_mode():
    import inspect

    assert 'server_is_idle(group, entry, tls=bool(config.get("tls")))' in (
        inspect.getsource(launch)
    )
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_micro_orch_group_state.py helao/core/tests/test_hot_reload_runners_busy.py -q`
Expected: `test_feed_urls_target_loopback_when_the_group_runs_tls` fails (`['http://10.0.0.5:8101']`), `test_reflex_busy_probe_uses_loopback_when_tls_is_on` fails with `TypeError: server_is_idle() got an unexpected keyword argument 'tls'`, and the source test fails.

- [ ] **Step 3: `micro_orch.feed_urls` goes through `local_backend_url`**

In `helao/core/runners/micro_orch.py`, after `from helao.helpers.premodels import Action, Experiment, Sequence`, add:

```python
from helao.helpers.reflex_urls import local_backend_url
```

Replace

```python
        servers = self.world_cfg.get("servers") or {}
        return [
            f"http://{c['host']}:{int(c['port']) + 1}"
            for c in servers.values()
            if isinstance(c, dict) and c.get("reflex")
        ]
```

with

```python
        servers = self.world_cfg.get("servers") or {}
        # The config's tls: key, not tls_enabled(): a runner never installs the
        # global config that tls_enabled() reads.
        tls = bool(self.world_cfg.get("tls"))
        return [
            local_backend_url(c["host"], c["port"], tls)
            for c in servers.values()
            if isinstance(c, dict) and c.get("reflex")
        ]
```

- [ ] **Step 4: `launch.server_is_idle` probes the backend's real bind**

In `launch.py`, before `from helao.helpers.time_utils import get_ntp_time`, add:

```python
from helao.helpers.reflex_urls import local_backend_url
```

Change the signature `def server_is_idle(group, server_entry):` to:

```python
def server_is_idle(group, server_entry, tls=False):
```

In its docstring, change the reflex bullet's first line from

```
    - reflex (any group): not idle only on ``{"busy": true}`` from
      ``/runners_busy`` (backend port + 1), a timeout, or an unreadable reply;
```

to

```
    - reflex (any group): not idle only on ``{"busy": true}`` from
      ``/runners_busy`` (backend port + 1; on 127.0.0.1 when ``tls``, where
      the backend binds loopback only), a timeout, or an unreadable reply;
```

In the `if "reflex" in server_entry:` branch, replace the URL argument

```python
                f"http://{host}:{int(port) + 1}/runners_busy", timeout=5
```

with

```python
                f"{local_backend_url(host, port, tls)}/runners_busy", timeout=5
```

If phase 2 added `**requests_kwargs()` to this call, keep it. It is `{}` with TLS off and has no effect on a plain-HTTP URL.

At the hot-reload caller, replace

```python
                    if server_is_idle(group, entry):
```

with

```python
                    if server_is_idle(group, entry, tls=bool(config.get("tls"))):
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_micro_orch_group_state.py helao/core/tests/test_hot_reload_runners_busy.py helao/core/tests/test_runner_feed.py -q`
Expected: all pass. The existing `test_feed_urls_from_reflex_entries_and_override` and `test_reflex_server_idle_only_when_no_runner_busy` still pass unchanged, so TLS-off targets are unchanged.

- [ ] **Step 6: Format and commit**

```bash
.helao-env/.pixi/envs/default/bin/black helao/core/runners/micro_orch.py launch.py helao/core/tests/test_micro_orch_group_state.py helao/core/tests/test_hot_reload_runners_busy.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/core/runners/micro_orch.py launch.py helao/core/tests/test_micro_orch_group_state.py helao/core/tests/test_hot_reload_runners_busy.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(tls): runner feed and hot-reload runners_busy target the loopback Reflex backend in TLS mode"
```

---

### Task 5: Plaintext-URL guard entries, Reflex docs, sweep

**Files:**
- Modify: phase 2's AST guard test (the `helao/core/tests/test_*.py` that sweeps for `http://`/`ws://`/`tcp://` literals)
- Modify: `helao/ui/reflex/CLAUDE.md` (line 7 paragraph; line 17 stamp sentence)

**Interfaces:**
- Consumes: everything above. Produces nothing new in code.

- [ ] **Step 1: Run phase 2's plaintext-URL guard**

Run: `grep -rlE "\"tcp://\"|'tcp://'" helao/core/tests/test_*.py`
Expected: one file, the guard. Run it: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest <that file> -q`.
Expected: it fails on exactly these new literals:
- `helao/helpers/reflex_urls.py`: `http://` in `local_backend_url` and `api_url_for`
- `reflex_launcher.py`: `"http://"`/`"ws://"` in `BackendRelay._websocket`

If it reports anything else, stop and report it: something outside this plan regressed. If no guard file exists, phase 2 is not merged, so skip to Step 3 and report that.

- [ ] **Step 2: Add the allow-list entries**

Add one entry per file to the guard's allow-list, in the format its existing entries use, with these reasons:
- `helao/helpers/reflex_urls.py`: "Reflex backend: loopback-only in TLS mode (spec non-goal); TLS off keeps today's plaintext port + 1; `api_url_for` returns https in TLS mode"
- `reflex_launcher.py`: "frontend relay to the loopback-only Reflex backend (spec section 4.3)"

Remove any allow-list entries whose literal this plan deleted, if the guard fails on stale entries: `reflex_bundle.py` (`api_url_for` moved), `helao/core/runners/micro_orch.py` (`feed_urls`), and the `launch.py` `/runners_busy` line. Re-run the guard. Expected: PASS.

- [ ] **Step 3: Document the TLS relay in `helao/ui/reflex/CLAUDE.md`**

Replace

```
The frontend server proxies `/xy/buffers/*` through to the backend, because the chart-buffer route is registered on the backend while the browser resolves the payload's relative URL against the page origin.
```

with

```
The frontend server proxies `/xy/buffers/*` through to the backend, because the chart-buffer route is registered on the backend while the browser resolves the payload's relative URL against the page origin.

**In TLS mode (`tls:` in the config) the frontend is the only listener on the LAN.** The backend gets `--backend-host 127.0.0.1`, and `reflex_launcher.BackendRelay` relays every backend route to it: Reflex's `Endpoint` constants as prefixes (`/_event` as a bidirectional WebSocket relay), and helao's backend routes method-exactly, so a reload of the `/runners` *page* still reaches the static bundle. `HELAO_REFLEX_API_URL` and `REFLEX_DEPLOY_URL` are both `https://host:port`; all URL rules live in `helao/helpers/reflex_urls.py`. Four things fail silently if changed. A new route on the backend (`app.build_app`'s `api_transformer`) must be added to `relay_routes`, and `test_reflex_relay_routes.py` fails until it is. The WebSocket relay must echo the backend's subprotocol, because Reflex's client offers its version as one. The relay's httpx client (`trust_env=False`) and websockets client (`proxy=None`) must ignore a station's proxy env. A TLS Reflex host may not be `localhost`/`0.0.0.0`/`::`, because Reflex's `getBackendURL` drops the port of an https backend URL there, and the launcher refuses such a host. Runners and hot-reload's `/runners_busy` reach the backend at `http://127.0.0.1:<port+1>` (`local_backend_url`), reading TLS from the config's `tls:` key because they never install the global config.
```

Replace in the stamp paragraph

```
Every launch computes a stamp (baked `api_url`;
```

with

```
Every launch computes a stamp (baked `api_url`, which in TLS mode is the frontend's `https://host:port`, so switching TLS rebuilds the bundle;
```

- [ ] **Step 4: Run every touched test file and the Reflex sweep**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_reflex_urls.py helao/core/tests/test_reflex_tls_relay.py helao/core/tests/test_reflex_relay_routes.py helao/core/tests/test_reflex_launcher.py helao/core/tests/test_reflex_bundle.py helao/core/tests/test_micro_orch_group_state.py helao/core/tests/test_hot_reload_runners_busy.py helao/core/tests/test_runner_feed.py -q`
Expected: all pass.

Then run the broader sweep in the background with a marker file (see the background-sweep rule; never `pgrep -f`):
`PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python run_tests.py --filter reflex > "$CLAUDE_JOB_DIR/phase4_reflex.log" 2>&1; echo $? > "$CLAUDE_JOB_DIR/phase4_reflex.done"`
Expected: the failing set equals the pre-change baseline for the same filter. Record the baseline before Task 1 with the same command into `phase4_reflex_base.log`.

- [ ] **Step 5: Pyright on the changed files**

Run: `.helao-env/.pixi/envs/default/bin/python -m pyright reflex_launcher.py reflex_bundle.py build_reflex_bundle.py helao/helpers/reflex_urls.py helao/core/runners/micro_orch.py launch.py`
Expected: no new errors compared with the same command on `unstable` before Task 1. In a `.claude/worktrees/` checkout pyright checks 0 files; run it from the main checkout.

- [ ] **Step 6: Format and commit**

```bash
.helao-env/.pixi/envs/default/bin/black helao/core/tests/test_plaintext_url_guard.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/ui/reflex/CLAUDE.md helao/core/tests/test_plaintext_url_guard.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "docs(tls): Reflex TLS relay notes; plaintext-URL guard entries for loopback Reflex hops"
```
