"""Launch the HELAO Reflex UI app for one config entry.

Sibling of ``bokeh_launcher.py``. A Reflex server occupies two consecutive
ports: the prebuilt static frontend is served on ``port`` by a small uvicorn +
StaticFiles app defined here, and the Reflex backend runs on ``port + 1``.

The bundle is per ``(config, reflex server)`` and lives under the server root
(``<root>/STATES/reflex-bundles/``), because a Reflex export bakes in both the
backend URL and this config's panel selection. Each launch compares a freshly
computed stamp against the one recorded beside the installed bundle; a
difference rebuilds it in place when that is cheap, and refuses to serve when
it is not. See ``reflex_bundle.py``.

Usage:
    python reflex_launcher.py <config_file> <server_key>

To build the bundle ahead of a launch (or on a machine that has no warm
``.web/node_modules`` yet)::

    python build_reflex_bundle.py <config_prefix_or_path> [--server KEY]
"""

__all__ = [
    "APP_NAME",
    "BUNDLE_DIRNAME",
    "BackendRelay",
    "backend_port",
    "backend_args",
    "build_env",
    "frontend_app",
    "may_build_at_launch",
    "may_build_locally",
    "parent_is_gone",
    "parent_watch_target",
    "port_holder",
    "process_start_time",
    "relay_routes",
    "relayed",
    "resolve_bundle",
    "signal_group",
    "terminate_tree",
    "usable_bundle",
    "wait_for_backend",
    "watch_parent",
]

import asyncio
import contextlib
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time

import colorama
import httpx
import psutil

# The server key names this process in every log record, including the ones
# module-level loggers emit while the imports below run (helao_logging reads it
# at import); children, e.g. the Reflex backend, inherit it. Must stay above
# the first helao import.
if __name__ == "__main__" and len(sys.argv) > 2:
    os.environ["HELAO_SERVER_KEY"] = sys.argv[2]

from reflex_bundle import (
    APP_DIR,
    APP_NAME,
    ASSETS_DIR,
    BUNDLE_DIRNAME,
    api_url_for,
    backend_port,
    resolve_bundle,
    usable_bundle,
)
from helao.helpers.reflex_urls import (
    LOOPBACK,
    backend_host,
    deploy_url_for,
    hub_api_url,
    local_backend_url,
    tls_host_problem,
)

#: Seconds allowed for the backend to exit on SIGTERM before escalating, and
#: for the killed process to be reaped. These must add up to comfortably less
#: than ``Pidd.GRACEFUL_WAIT`` (7.0s, launch.py) -- that is the window before
#: the orchestrator SIGKILLs *this* launcher. Overrunning it means the launcher
#: dies mid-cleanup and leaves an untracked backend holding ``port + 1``, so the
#: next launch of the same config cannot bind.
BACKEND_TERM_WAIT = 3.0
BACKEND_KILL_WAIT = 1.0

#: How often the parent-liveness watchdog checks that ``launch.py`` is still
#: there. Short enough that the next launch of the same config is not blocked
#: for long, long enough to be free.
PARENT_POLL_SECONDS = 2.0

#: Seconds to wait for the backend to begin listening before giving up. A
#: backend that dies at startup leaves the frontend serving a page that can only
#: report "websocket error", with nothing in the logs to say why.
BACKEND_START_TIMEOUT = 30.0

#: Bound the frontend's own graceful shutdown. uvicorn defaults to waiting
#: indefinitely for open connections, which would blow the same budget: a single
#: browser tab left open on the panel page is enough.
FRONTEND_SHUTDOWN_TIMEOUT = 2

# --- Dying with the group ---------------------------------------------------
#
# `launch.py` tears a group down by signalling each server's own pid. Nothing
# covers the two cases where that signal is never sent or never reaches the
# whole tree, and both were observed repeatedly:
#
#   * `launch.py` itself dies without cleaning up -- SIGKILL, a closed
#     terminal, a crash -- and this launcher just keeps running, holding
#     `port` and `port + 1` until someone finds it by hand.
#   * this launcher is SIGKILLed (launch.py escalates after GRACEFUL_WAIT),
#     so the `finally` never runs and the Reflex backend it spawned survives
#     holding `port + 1`.
#
# Either way the next launch of the same config cannot bind. The preflight
# added earlier names the squatter; these functions stop it existing.


def process_start_time(pid: int):
    """Return a process's creation time, or ``None`` if it is not running.

    The creation time is what makes a pid safe to compare against later: pids
    are recycled, so "a process with this pid exists" is not the same question
    as "my parent is still alive".

    Args:
        pid: Process id to probe.

    Returns:
        float | None: Creation timestamp, or ``None`` when no such process.
    """
    try:
        return psutil.Process(pid).create_time()
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
        return None


def parent_watch_target(ppid: int, probe=process_start_time):
    """Identify the parent to watch, or ``None`` when there is nothing to watch.

    Args:
        ppid: This process's parent pid at startup.
        probe: Callable returning a pid's creation time.

    Returns:
        tuple[int, float] | None: ``(pid, create_time)``, or ``None`` when the
        launcher was started directly from a shell rather than by ``launch.py``
        (pid 1 or already reparented), where dying with the parent is wrong.
    """
    if ppid is None or ppid <= 1:
        return None
    created = probe(ppid)
    if created is None:
        return None
    return (ppid, created)


def parent_is_gone(watch, probe=process_start_time) -> bool:
    """Whether the watched parent has exited.

    Pure apart from ``probe``, so the pid-reuse case is testable without
    orchestrating real process deaths.

    Args:
        watch: The :func:`parent_watch_target` result, or ``None``.
        probe: Callable returning a pid's creation time.

    Returns:
        bool: ``True`` when the parent is gone, including when its pid has been
        recycled by an unrelated process. ``False`` when there is no parent to
        watch -- a launcher run by hand must not shut itself down.
    """
    if watch is None:
        return False
    pid, created = watch
    return probe(pid) != created


def watch_parent(
    watch,
    on_gone,
    poll: float = PARENT_POLL_SECONDS,
    sleep=time.sleep,
    probe=process_start_time,
):
    """Block until the watched parent exits, then call ``on_gone``.

    Returns immediately when there is nothing to watch.

    ``probe`` is threaded through to :func:`parent_is_gone` rather than left to
    that function's own default: a default argument binds at definition time,
    so a test replacing the module-level probe would have no effect here and
    would silently exercise the real one.

    Args:
        watch: The :func:`parent_watch_target` result, or ``None``.
        on_gone: Called once, when the parent is gone.
        poll: Seconds between checks.
        sleep: Injected for tests.
        probe: Callable returning a pid's creation time.
    """
    if watch is None:
        return
    while not parent_is_gone(watch, probe=probe):
        sleep(poll)
    on_gone()


def signal_group(pgid: int, sig) -> None:
    """Signal a whole process group, ignoring one that is already gone.

    A tree walk finds only processes that are still descendants. ``reflex run``
    starts its server through ``multiprocessing``, and the moment the CLI dies
    those workers are reparented to init -- at which point no walk can reach
    them, while they still hold the backend port. They keep their process
    group, so the group is the only handle that survives.

    Args:
        pgid: Process group id.
        sig: Signal to deliver.
    """
    if os.name != "posix":
        return
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _is_zombie(proc) -> bool:
    """True if ``proc`` has exited (zombie or already reaped)."""
    try:
        return proc.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def terminate_tree(
    pid: int, term_wait: float, kill_wait: float, logger=None, pgid=None
) -> bool:
    """Terminate a process, every descendant, and its process group.

    Signalling only the direct child is not enough: ``reflex run`` is a
    supervisor whose worker is what actually holds the backend port, and that
    worker outlives the CLI as a reparented orphan.

    Args:
        pid: Root of the tree to terminate.
        term_wait: Seconds to allow for cooperative exit before SIGKILL.
        kill_wait: Seconds to wait after SIGKILL, so nothing is left unreaped.
        logger: Optional logger for survivors.
        pgid: Process group to sweep as well. POSIX only.

    Returns:
        bool: ``True`` if the whole tree is gone.
    """
    try:
        root = psutil.Process(pid)
        procs = root.children(recursive=True) + [root]
    except psutil.NoSuchProcess:
        procs = []

    for proc in procs:
        try:
            proc.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    if pgid is not None:
        signal_group(pgid, signal.SIGTERM)

    _, alive = psutil.wait_procs(procs, timeout=term_wait)
    for proc in alive:
        try:
            proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    if pgid is not None:
        signal_group(pgid, signal.SIGKILL)

    _, still_alive = psutil.wait_procs(alive, timeout=kill_wait)
    # A killed grandchild is reparented to init, which reaps it on its own
    # schedule; until then it is a zombie: gone for every purpose but the pid.
    still_alive = [p for p in still_alive if not _is_zombie(p)]
    if still_alive and logger is not None:
        pids = ", ".join(str(p.pid) for p in still_alive)
        logger.warning(f"reflex backend pids {pids} did not exit after kill")
    return not still_alive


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


def may_build_locally() -> bool:
    """Whether a *cold* frontend build is permitted in this environment.

    Requires both the ``REFLEX_ALLOW_LOCAL_BUILD=1`` opt-in and a JavaScript
    runtime on ``PATH``. A cold build downloads ~270 MB of npm packages, which
    must never happen unasked while an operator waits for an instrument UI.
    """
    if os.environ.get("REFLEX_ALLOW_LOCAL_BUILD") != "1":
        return False
    return bool(shutil.which("bun") or shutil.which("node"))


def may_build_at_launch(repo_root: str) -> bool:
    """Whether this launch may (re)build the bundle itself.

    Two branches, split by what a build actually costs here:

    * ``.web/node_modules`` already populated — an export takes 4-5 seconds, so
      it happens silently at launch. That is the whole point: a station tracks
      its own code and its bundle follows without anyone remembering to rebuild.
    * not populated — the same command fetches ~270 MB before it starts, which
      needs the ``REFLEX_ALLOW_LOCAL_BUILD=1`` opt-in.

    Either branch still needs ``bun`` or ``node`` on ``PATH``.
    """
    from reflex_bundle import node_modules_present

    if not (shutil.which("bun") or shutil.which("node")):
        return False
    if node_modules_present(repo_root):
        return True
    return may_build_locally()


def port_holder(host: str, port: int) -> str:
    """Describe what already listens on ``host:port``, if anything.

    Args:
        host: Host to probe.
        port: Port to probe.

    Returns:
        str: ``""`` when the port is free, otherwise a message naming the
        holding process where it can be identified.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        if probe.connect_ex((host, port)) != 0:
            return ""
    holder = ""
    try:
        import psutil

        for conn in psutil.net_connections(kind="inet"):
            laddr = getattr(conn, "laddr", None)
            if not laddr or laddr.port != port or conn.status != "LISTEN":
                continue
            if conn.pid:
                proc = psutil.Process(conn.pid)
                holder = f" (pid {conn.pid}: {' '.join(proc.cmdline())[:90]})"
            break
    except Exception:  # psutil optional/racy; the address is the useful part
        pass
    return f"{host}:{port} is already in use{holder}"


def wait_for_backend(process, host: str, port: int, timeout: float) -> str:
    """Wait for the backend to listen, or explain why it will not.

    Args:
        process: The spawned backend ``Popen``.
        host: Host it should bind.
        port: Port it should bind.
        timeout: Seconds to wait before giving up.

    Returns:
        str: ``""`` once the port accepts a connection, otherwise a message
        naming the reason -- the process exited, or it never bound in time.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return (
                f"the Reflex backend exited immediately with code "
                f"{process.returncode} and never bound {host}:{port}"
            )
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.5)
            if probe.connect_ex((host, port)) == 0:
                return ""
        time.sleep(0.25)
    return (
        f"the Reflex backend did not begin listening on {host}:{port} in {timeout:.0f}s"
    )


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
        # Set by the relay from the peer cert; a browser-sent value is a spoof.
        "x-helao-client-cn",
    }
)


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

    helao_routes = [(f"{BUFFER_ROUTE_PREFIX}/{{panel_id}}", {"GET", "HEAD"})]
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


#: Response headers uvicorn adds itself; relaying the backend's too would send each twice.
_DROP_RESPONSE_HEADERS = _DROP_HEADERS | {"date", "server"}


def unsafe_path(path: str, raw_path: bytes = b"") -> bool:
    """Whether a request path could name a different route once the backend
    (or httpx) resolves it.

    ``path`` is the percent-decoded ASGI path. A ``.``/``..`` segment (also
    from ``%2e%2e``), a backslash, or an empty segment between slashes is
    resolved by httpx before sending, so ``/_upload/../docs`` would reach a
    route the list never matched. ``raw_path`` still carries encoded slashes
    and backslashes, which decoding hides.
    """
    segments = path.split("/")
    if any(seg in (".", "..") for seg in segments) or "\\" in path:
        return True
    if any(seg == "" for seg in segments[1:-1]):
        return True
    raw = raw_path.split(b"?", 1)[0].lower()
    return b"%2f" in raw or b"%5c" in raw


def relayed(routes, path: str, method: str) -> bool:
    """Whether a request for ``path`` is relayed (``method="WEBSOCKET"`` for an upgrade)."""
    return any(
        regex.match(path) and (methods is None or method in methods)
        for regex, methods in routes
    )


def _client_cn_headers(scope) -> list:
    """``[(x-helao-client-cn, CN)]`` from the TLS peer cert behind ``scope``, else ``[]``.

    The backend trusts the header only because it binds loopback.
    """
    from helao.ui.shared.peer_identity import CLIENT_CN_HEADER, peer_cn

    cn = peer_cn(scope)
    return [(CLIENT_CN_HEADER, cn)] if cn else []


class BackendRelay:
    """ASGI wrapper that relays matching requests to the Reflex backend.

    Everything else goes to ``app``, the static bundle. Because it wraps the
    whole app, the static mount at ``/`` (which swallows every path) is always
    tried last.

    Args:
        app: The ASGI app serving the exported bundle.
        backend_url: ``http://host:port`` of the backend.
        routes: :func:`relay_routes` output.
        hub_app: The ASGI app serving the hub bundle, or ``None``. Requests
            carrying ``X-Helao-Proxy: 1`` (set by the JupyterHub proxy, which
            strips any client value) get it instead of ``app``; with none
            they get 503. Relayed routes are shared and ignore the header.
    """

    def __init__(self, app, backend_url: str, routes, hub_app=None):
        self.app = app
        self.hub_app = hub_app
        self.backend_url = backend_url
        self.routes = routes

    async def __call__(self, scope, receive, send):
        kind = scope["type"]
        if kind not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        path = scope["path"]
        # Match and forward the same, validated path (see unsafe_path). Only a
        # relayed route is refused; anything else goes to StaticFiles, which
        # resolves its own paths safely.
        bad = unsafe_path(path, scope.get("raw_path") or b"")
        if kind == "http" and relayed(self.routes, path, scope["method"]):
            from starlette.requests import Request
            from starlette.responses import Response

            response = (
                Response("not found", 404)
                if bad
                else await self._http(Request(scope, receive))
            )
            await response(scope, receive, send)
        elif kind == "websocket" and relayed(self.routes, path, "WEBSOCKET"):
            from starlette.websockets import WebSocket

            socket = WebSocket(scope, receive, send)
            if bad:
                await socket.close(code=1008)
            else:
                await self._websocket(socket)
        elif kind == "http" and (b"x-helao-proxy", b"1") in scope["headers"]:
            if self.hub_app is None:
                from starlette.responses import Response

                await Response("no hub bundle installed", 503)(scope, receive, send)
            else:
                await self.hub_app(scope, receive, send)
        else:
            await self.app(scope, receive, send)

    async def _http(self, request):
        """Forward method, path, query, headers and body; return the backend's answer."""
        from starlette.requests import ClientDisconnect
        from starlette.responses import Response

        from helao.helpers.dispatcher import get_http_client

        query = request.url.query
        url = f"{self.backend_url}{request.url.path}" + (f"?{query}" if query else "")
        headers = [
            (key, value)
            for key, value in request.headers.items()
            if key not in _DROP_HEADERS
        ] + _client_cn_headers(request.scope)
        try:
            body = await request.body()
        except ClientDisconnect:
            # The browser left mid-upload: nobody to answer, nothing to forward.
            return Response(status_code=499)
        try:
            # The pooled inter-server client: trust_env=False (a station's
            # HTTP_PROXY must never capture this loopback hop) and a keepalive
            # shorter than uvicorn's. Never ``async with`` it: that closes the pool.
            client = await get_http_client(httpx.Timeout(RELAY_TIMEOUT, connect=5.0))
            upstream = await client.request(
                request.method, url, headers=headers, content=body
            )
        except httpx.HTTPError as exc:
            # The chart keeps its last good frame on a non-200, so a backend
            # blip degrades to a stale chart rather than a blank one.
            return Response(f"backend unreachable: {exc}", 502)
        response = Response(upstream.content, upstream.status_code)
        response.raw_headers += [
            (key, value)
            for key, value in upstream.headers.raw
            if key.decode("latin-1").lower() not in _DROP_RESPONSE_HEADERS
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
                ]
                + _client_cn_headers(browser.scope),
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

        tasks: list = []
        try:
            await browser.accept(subprotocol=backend.subprotocol)
            tasks.extend(
                (
                    asyncio.create_task(browser_to_backend()),
                    asyncio.create_task(backend_to_browser()),
                )
            )
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await backend.close()
            with contextlib.suppress(Exception):  # already closed by the browser
                await browser.close()


def frontend_app(
    bundle_dir: str, backend_url: str, tls: bool, hub_bundle_dir: str = ""
) -> BackendRelay:
    """Build the frontend ASGI app: the static bundle behind the backend relay.

    ``hub_bundle_dir`` is served instead to requests with ``X-Helao-Proxy: 1``.
    """
    import asyncio
    import contextlib

    from fastapi import FastAPI
    from fastapi.staticfiles import StaticFiles

    from helao.helpers.quiet_connection_reset import quiet_connection_reset

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        # A closed browser tab resets its socket; on Windows that prints a
        # harmless traceback per connection (see quiet_connection_reset).
        quiet_connection_reset(asyncio.get_running_loop())
        yield

    def static(directory: str):
        app = FastAPI(lifespan=lifespan)
        # StaticFiles at "/" swallows every path below it; the relay wrapping
        # this app is checked first, so the mount is in effect mounted last.
        app.mount("/", StaticFiles(directory=directory, html=True), name="frontend")
        return app

    return BackendRelay(
        static(bundle_dir),
        backend_url,
        relay_routes(tls),
        static(hub_bundle_dir) if hub_bundle_dir else None,
    )


def resolve_hub_bundle(
    repo_root, root, config_prefix, server_key, hub_proxy, conf_arg, logger
) -> str:
    """Return the hub bundle dir (built now if stale/absent and buildable), or ``""``.

    ``""`` when ``tls.hub_proxy`` is unset or on any failure, which is logged
    with the build command: the hub bundle never stops the local server.
    """
    if not hub_proxy:
        return ""
    import reflex_bundle

    build_cmd = f"python build_reflex_bundle.py {conf_arg} --server {server_key} --hub"
    try:
        api_url = hub_api_url(hub_proxy, config_prefix, server_key)
        stamp = reflex_bundle.compute_stamp(
            repo_root, api_url, config_prefix, server_key
        )
        choice = reflex_bundle.resolve_bundle(
            repo_root, root, config_prefix, server_key, stamp, variant="hub"
        )
        if choice.source == "config":
            return choice.path
        if not may_build_at_launch(repo_root):
            logger.error(
                f"no usable hub bundle ({choice.reason}) and this machine cannot "
                f"build one now; hub requests get 503. Build it with:\n    {build_cmd}"
            )
            return ""
        logger.info(f"rebuilding the hub Reflex bundle: {choice.reason}")
        with reflex_bundle.build_lock(repo_root, logger=logger):
            return reflex_bundle.build_bundle(
                repo_root=repo_root,
                config_arg=conf_arg,
                server_key=server_key,
                api_url=api_url,
                root=root,
                config_prefix=config_prefix,
                logger=logger,
                variant="hub",
            )
    # Catching SystemExit is safe only because the SIGTERM -> sys.exit handler is installed
    # later (serve_frontend_then): a stop signal cannot arrive here as SystemExit.
    except (Exception, SystemExit) as exc:  # build_bundle exits on failure
        logger.error(
            f"the hub Reflex bundle is unavailable; hub requests get 503. Build "
            f"it by hand to see the full output:\n    {build_cmd}\n{exc}"
        )
        return ""


def _peer_cert_kwargs() -> dict:
    """uvicorn kwargs that let the relay read the TLS peer cert.

    uvicorn hands the app no peer cert, so its protocol classes are wrapped to
    remember it by ``scope["client"]``. ``proxy_headers=False`` is required: the
    default rewrites that address from a forged X-Forwarded-For.
    """
    from uvicorn.config import HTTP_PROTOCOLS, WS_PROTOCOLS
    from uvicorn.importer import import_from_string

    from helao.ui.shared.peer_identity import track_peer_certs

    ws = import_from_string(WS_PROTOCOLS["auto"])
    return {
        "http": track_peer_certs(import_from_string(HTTP_PROTOCOLS["auto"])),
        "ws": track_peer_certs(ws) if ws else "auto",
        "proxy_headers": False,
    }


def _serve_frontend(bundle_dir: str, host: str, port: int, hub_bundle_dir: str = ""):
    """Serve the exported static frontend. Blocks until interrupted.

    In TLS mode this is the server's only TLS origin (spec section 4.2): uvicorn
    gets the mTLS settings, and the relay carries every backend route to the
    loopback-only backend.
    """
    import uvicorn

    from helao.helpers.tls import tls_enabled, uvicorn_kwargs

    tls = tls_enabled()
    uvicorn.run(
        frontend_app(
            bundle_dir, local_backend_url(host, port, tls), tls, hub_bundle_dir
        ),
        host=host,
        port=port,
        log_level="warning",
        **_peer_cert_kwargs(),
        timeout_graceful_shutdown=FRONTEND_SHUTDOWN_TIMEOUT,
        **uvicorn_kwargs(),
    )


def serve_frontend_then(
    bundle_dir: str, host: str, port: int, cleanup, hub_bundle_dir: str = ""
) -> None:
    """Serve the frontend until stopped, then run ``cleanup`` (the backend
    teardown), however the stop arrives.

    uvicorn catches SIGTERM (SIGBREAK on Windows), shuts down, restores the
    handler it found and re-raises the signal. With the default handler that
    re-raise ends the process on the spot, skipping ``finally`` -- the backend
    teardown never ran and the ``reflex run`` worker kept ``port + 1``. A
    handler that raises SystemExit makes the re-raise unwind through it.
    """
    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: sys.exit(0))
    try:
        _serve_frontend(bundle_dir, host, port, hub_bundle_dir)
    finally:
        cleanup()


if __name__ == "__main__":
    # TLS comes from the config's tls: block only, as in build_reflex_bundle.py
    # (and as launch.py's strip_tls_env leaves it for children): a shell's
    # HELAO_TLS_* would make this launcher and the bundle build disagree on the
    # baked URL and rebuild each other's bundle.
    for _name in [k for k in os.environ if k.startswith("HELAO_TLS_")]:
        del os.environ[_name]

    # Same handling as fast_launcher/bokeh_launcher: launch.py sets
    # HELAO_FORCE_COLOR when it pumps our output through its own tty stdout, so
    # emit raw ANSI and let the launcher's colorama translate it (which on
    # Windows must happen against a real console handle, not our pipe) rather
    # than stripping just because our own stdout is a pipe.
    if os.environ.get("HELAO_FORCE_COLOR") == "1":
        colorama.init(strip=False, convert=False)
    else:
        colorama.init(strip=not sys.stdout.isatty())

    if sys.platform == "win32":
        # Match bokeh_launcher.py: a selector loop, so a co-located ZMQ RPC
        # socket works without the Proactor loop's missing add_reader family.
        asyncio.set_event_loop(asyncio.SelectorEventLoop())

    from helao.core.version import get_hlo_version, hlo_version
    from helao.helpers.launcher_bootstrap import launcher_bootstrap
    from helao.helpers.parent_death import (
        _set_pdeathsig,
        arm_parent_death_signal,
        monitor_detached,
    )

    # Die with launch.py rather than orphaning and holding this server's two
    # ports. Armed here, at the top, so it also covers the port-preflight and
    # backend-spawn phases below. The kernel keeps exactly one PDEATHSIG per
    # process, so this is the *only* self-arming call in this launcher -- the
    # separate _set_pdeathsig() call under the backend's Popen arms the
    # backend, which is a different process.
    arm_parent_death_signal()

    helao_repo_root = os.path.dirname(os.path.realpath(__file__))
    confArg = sys.argv[1]
    server_key = sys.argv[2]

    CONFIG, server_config, LOGGER = launcher_bootstrap(confArg, server_key)
    root = CONFIG.get("root", None)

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

    config_path = CONFIG["loaded_config_path"]
    CONFIG["deployment"] = server_config.get(
        "deployment",
        os.path.basename(os.path.dirname(os.path.dirname(config_path))),
    )
    CONFIG["hlo_version"] = hlo_version
    deploy_git_path = os.path.join(
        helao_repo_root, "helao", "deploy", CONFIG["deployment"], ".git"
    )
    deploy_worktree_path = os.path.dirname(deploy_git_path)
    if os.path.exists(deploy_git_path):
        CONFIG["deployment_version"] = get_hlo_version(deploy_worktree_path)
    else:
        CONFIG["deployment_version"] = hlo_version

    # Import the app before anything reads sys.modules. The loaded-modules map
    # is both this server's hot-reload snapshot and the bundle stamp's only
    # record of which panel modules were compiled in, and those panels are
    # resolved from config strings *inside* this import. Captured earlier the
    # map is a stub that can never mismatch -- a bundle that is never rebuilt.
    # Same reason bokeh_launcher refreshes its snapshot after mount_visualizers.
    import helao.ui.reflex.app  # noqa: F401

    import reflex_bundle

    config_prefix = os.path.splitext(os.path.basename(str(config_path)))[0]
    api_url = api_url_for(servHost, servPort, tls)
    stamp = reflex_bundle.compute_stamp(
        helao_repo_root, api_url, config_prefix, server_key
    )
    choice = resolve_bundle(helao_repo_root, root, config_prefix, server_key, stamp)
    installed = reflex_bundle.install_dir(
        helao_repo_root, root, config_prefix, server_key
    )
    build_cmd = f"python build_reflex_bundle.py {confArg} --server {server_key}"

    if choice.source == "config":
        bundle = choice.path
    elif may_build_at_launch(helao_repo_root):
        # Stale or absent, and building is cheap here. Say which field moved:
        # "the port changed" and "a panel module changed" are read very
        # differently by whoever is looking at this log.
        LOGGER.info(f"rebuilding the Reflex bundle for {config_prefix}/{server_key}")
        LOGGER.info(f"  reason: {choice.reason}")
        try:
            with reflex_bundle.build_lock(helao_repo_root, logger=LOGGER):
                bundle = reflex_bundle.build_bundle(
                    repo_root=helao_repo_root,
                    config_arg=confArg,
                    server_key=server_key,
                    api_url=api_url,
                    root=root,
                    config_prefix=config_prefix,
                    logger=LOGGER,
                )
        except Exception as exc:
            # Never fall back to whatever is installed. A bundle built for
            # another config renders a control UI that looks right and is
            # silently disconnected; not coming up at all is the safer failure,
            # and any Bokeh UIs this config declares are unaffected.
            LOGGER.error(
                f"the Reflex frontend build failed and nothing was replaced at "
                f"'{installed}'. This server will not start; run the build by "
                f"hand to see the full output:\n    {build_cmd}\n{exc}"
            )
            sys.exit(1)
        LOGGER.info(f"built and installed {bundle}")
    elif choice.source == "legacy":
        # One-release grace so upgrading a station cannot brick its UI: the
        # pre-STATES bundle at <repo>/.reflex-bundle/helao_ui is served, but
        # only when it was built for this server's backend URL. Serving one
        # baked for another port is worse than not starting -- the page renders
        # and then every WebSocket is refused, with nothing in any log.
        if choice.reason and choice.reason != api_url:
            LOGGER.error(
                f"the only bundle available is the pre-config one at "
                f"'{choice.path}', and it was built for {choice.reason} while "
                f"this server needs {api_url}. Serving it would render a page "
                f"that silently refuses every WebSocket. Build the right one "
                f"with:\n    {build_cmd}"
            )
            sys.exit(1)
        LOGGER.warning(
            f"no bundle at '{installed}'; falling back to the pre-config bundle "
            f"at '{choice.path}' (built for {choice.reason or 'an unreadable URL'}). "
            f"This fallback is removed in a later release -- build the "
            f"config-specific bundle with:\n    {build_cmd}"
        )
        bundle = choice.path
    else:
        LOGGER.error(
            f"no usable Reflex frontend bundle for {config_prefix}/{server_key} "
            f"at '{installed}' ({choice.reason}), and this machine cannot build "
            f"one now. Build it with:\n    {build_cmd}\n"
            f"A first build downloads ~270 MB of npm packages, so it is not run "
            f"unasked at launch; once "
            f"'{os.path.join(APP_DIR, '.web', 'node_modules')}' exists a rebuild "
            f"takes a few seconds and happens automatically. To allow the first "
            f"build here too, set REFLEX_ALLOW_LOCAL_BUILD=1 (bun or node must "
            f"be on PATH)."
        )
        sys.exit(1)

    LOGGER.info(f"serving Reflex frontend bundle from {bundle}")

    hub_bundle = resolve_hub_bundle(
        helao_repo_root,
        root,
        config_prefix,
        server_key,
        (CONFIG.get("tls") or {}).get("hub_proxy"),
        confArg,
        LOGGER,
    )
    if hub_bundle:
        LOGGER.info(f"serving the hub bundle from {hub_bundle} to proxied requests")

    if root is not None:
        from helao.helpers.loaded_modules import write_loaded_modules_snapshot

        snap_path = write_loaded_modules_snapshot(
            os.path.join(root, "STATES"), server_key
        )
        if snap_path is not None:
            LOGGER.info(f"wrote loaded-modules snapshot: {snap_path}")
        else:
            LOGGER.warning("failed to write loaded-modules snapshot")

        from helao.helpers.version_info import REPO_ROOT, write_versions_snapshot

        reflex_app_file = os.path.join(REPO_ROOT, "helao", "ui", "reflex", "app.py")
        if (
            write_versions_snapshot(
                os.path.join(root, "STATES"),
                server_key,
                server_config.get("group", ""),
                reflex_app_file,
            )
            is None
        ):
            LOGGER.warning("failed to write versions snapshot")

    # Preflight both ports before spawning anything. Without this the backend
    # starts, uvicorn then fails to bind the frontend deep in its own startup,
    # and the finally tears the backend down again -- leaving a browser stuck on
    # "connecting" and the real cause buried in a uvicorn traceback. A stale
    # launcher from a previous run is the usual culprit.
    backend_bind = backend_host(servHost, tls)
    for label, probe_host, probe_port in (
        ("frontend", servHost, servPort),
        ("backend", backend_bind, backend_port(servPort)),
    ):
        conflict = port_holder(probe_host, probe_port)
        if conflict:
            LOGGER.error(
                f"cannot start {server_key}: {label} port {conflict}. Stop that "
                "process first (a launcher left over from an earlier run holds "
                "the port even after the rest of the group exits)."
            )
            sys.exit(1)

    LOGGER.info(f" ---- starting  {server_key} ----")

    # Two mechanisms, because one alone leaks:
    #
    #   start_new_session gives the backend its own process group, which is the
    #   only handle that still reaches `reflex run`'s multiprocessing workers
    #   once the CLI dies and they are reparented to init.
    #
    #   pdeathsig fires when this launcher is SIGKILLed and the `finally` below
    #   never runs. It must be SIGTERM, not SIGKILL: SIGKILL gives the CLI no
    #   chance to stop its workers, which then survive holding `port + 1` --
    #   the exact orphan this is meant to prevent, observed in testing.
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
        # No stdin: nothing here reads it, and it limits how much the backend can
        # disturb the console input the launcher's hotkey reader owns.
        stdin=subprocess.DEVNULL,
        start_new_session=(os.name == "posix"),
        preexec_fn=(
            (lambda: _set_pdeathsig(signal.SIGTERM))
            if sys.platform.startswith("linux")
            else None
        ),
    )
    # With start_new_session the child leads its own group, so pgid == pid.
    backend_pgid = backend.pid if os.name == "posix" else None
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
        terminate_tree(
            backend.pid, BACKEND_TERM_WAIT, BACKEND_KILL_WAIT, LOGGER, backend_pgid
        )
        backend.poll()  # reap, so no zombie is left behind
        sys.exit(1)

    LOGGER.info(
        f"started {server_key}: frontend {servHost}:{servPort}"
        f"{' (TLS)' if tls else ''}, backend {backend_bind}:{backend_port(servPort)}"
    )

    def _shutdown_backend():
        """Take the whole backend tree down and reap it."""
        terminate_tree(
            backend.pid, BACKEND_TERM_WAIT, BACKEND_KILL_WAIT, LOGGER, backend_pgid
        )
        backend.poll()

    # prctl was armed at the top of this block (arm_parent_death_signal). This
    # watchdog is what every platform actually depends on, and it also covers
    # the race where the parent dies before prctl lands. Both run: neither alone
    # is sufficient.
    watch = parent_watch_target(os.getppid())
    if watch is None:
        LOGGER.info(f"no parent to watch; {server_key} will run until stopped directly")
    else:
        parent_pid = watch[0]

        def _parent_died():
            if monitor_detached():
                # CTRL-d: the launcher exited on purpose and left the group
                # running. Before this check, disconnecting the monitor took the
                # Reflex UI down with it while every other server survived.
                LOGGER.info(
                    f"launch.py (pid {parent_pid}) detached deliberately (CTRL-d); "
                    f"{server_key} stays up on {servHost}:{servPort}."
                )
                return
            LOGGER.warning(
                f"launch.py (pid {parent_pid}) is gone; shutting {server_key} down "
                f"so it does not hold {servHost}:{servPort} and "
                f"{backend_bind}:{backend_port(servPort)}"
            )
            _shutdown_backend()
            # os._exit, not sys.exit: this runs on a watchdog thread, where
            # SystemExit would only unwind that thread and leave uvicorn
            # serving on the main one -- exactly the orphan being fixed.
            os._exit(0)

        threading.Thread(
            target=watch_parent,
            args=(watch, _parent_died),
            name="parent-watchdog",
            daemon=True,
        ).start()

    serve_frontend_then(bundle, servHost, servPort, _shutdown_backend, hub_bundle)
