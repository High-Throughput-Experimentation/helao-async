"""mTLS forwarding core of the helao hub proxy.

Runs under the JupyterHub env's python: stdlib and tornado only, no helao.* imports.
Authentication is a hook (``get_user``); this module only forwards.
"""

import asyncio
import inspect
import logging
import ssl
import time
from urllib.parse import unquote

import tornado
from tornado import httputil, queues, routing, web, websocket
from tornado.httpclient import HTTPRequest
from tornado.simple_httpclient import HTTPStreamClosedError, SimpleAsyncHTTPClient, _HTTPConnection

log = logging.getLogger("helao.hub")

_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "trailers", "transfer-encoding", "upgrade",
}  # fmt: skip
# shortcut: one-week cap stands in for "no timeout" (tornado treats None as its 20 s default).
_NO_TIMEOUT = 7 * 24 * 3600


def split_route(path: str) -> tuple[str, str, str]:
    """``/dep/SERVER/rest`` -> (dep, SERVER, "/rest"); ``rest`` is kept percent-encoded."""
    dep, _, tail = path.removeprefix("/").partition("/")
    server, _, rest = tail.partition("/")
    rest = "/" + rest
    if not dep or not server:
        raise ValueError(f"bad route: {path!r}")
    if ".." in unquote(rest).replace("\\", "/").split("/"):
        raise ValueError(f"path traversal: {path!r}")
    return dep, server, rest


def forward_headers(headers: dict, *, ui: bool, origin: str) -> dict:
    """Drop credentials, hop-by-hop and spoofable headers; on UI routes add the proxy marker and Origin."""
    out = {}
    for k, v in headers.items():
        low = k.lower()
        if low == "cookie":
            v = "; ".join(
                c.strip() for c in v.split(";") if c.strip() and not c.strip().lower().startswith("jupyterhub-")
            )
            if not v:
                continue
        elif (
            low in _HOP
            or low in ("authorization", "host", "x-helao-proxy")
            or low.startswith("sec-websocket-")
            or (ui and low == "origin")
        ):
            continue
        out[k] = v
    if ui:
        out["X-Helao-Proxy"] = "1"
        out["Origin"] = origin
    return out


def strip_token(query: str) -> str:
    """Remove the ``token`` parameter, leaving the other pairs byte-identical."""
    return "&".join(
        p for p in query.split("&") if unquote(p.partition("=")[0].replace("+", " ")) != "token"
    )


def upstream_ssl_context(ca: str, cert: str, key: str) -> ssl.SSLContext:
    ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=ca)
    ctx.load_cert_chain(cert, key)
    return ctx


def _check_tornado():
    # _Conn/_Client lean on tornado's private simple_httpclient internals (tested in 6.6.x).
    if tornado.version_info[:2] != (6, 6):
        log.warning(
            "tornado %s: helao hub proxy abort-on-disconnect was written for 6.6; re-run its tests",
            tornado.version,
        )


_check_tornado()


class _Conn(_HTTPConnection):
    """Records itself on the request so a client disconnect can abort the upstream fetch."""

    def __init__(self, client, request, *args):
        holder = getattr(request, "conn_holder", None)
        if holder is not None:
            holder["conn"] = self
        self._dead = bool(holder and holder.get("closed"))  # client left while we were queued
        super().__init__(client, request, *args)
        if self._dead:
            # deferred: a synchronous abort frees the slot and starts the next queued request,
            # recursing once per abandoned request (RecursionError, leaked slot, lost callbacks)
            self.io_loop.add_callback(self.abort)

    async def run(self):
        if not self._dead:  # never even connect for an abandoned request
            await super().run()

    def abort(self):
        if getattr(self, "stream", None) is not None:
            self.stream.close()  # on_connection_close ends the fetch and frees the slot
        else:  # queued or still connecting: end the fetch now; run() closes any late stream
            err = HTTPStreamClosedError("client disconnected")
            self._handle_exception(type(err), err, None)


class _Client(SimpleAsyncHTTPClient):
    def _connection_class(self):
        return _Conn


def _station_client(clients, target, max_clients):
    """One client per (host, port): a hung station cannot starve the others.
    force_instance: AsyncHTTPClient would otherwise share one instance per IOLoop."""
    if target not in clients:
        clients[target] = _Client(force_instance=True, max_clients=max_clients, max_body_size=1 << 40)
    return clients[target]


class _Route:
    """Shared auth + routing; subclasses mix this into a tornado handler."""

    async def prepare(self):
        self._t0 = time.monotonic()
        self.user, self.dep, self.server, self.rest, self.target = "-", "-", "-", "-", None
        s = self.settings
        canon = s["canonical_host"]
        if canon and self.request.host != canon:
            return self.redirect(f"https://{canon}{self.request.uri}")
        user = s["get_user"](self) if s["get_user"] else None
        if inspect.isawaitable(user):
            user = await user
        if not (isinstance(user, str) and user):
            self.set_status(403)
            return self.finish("forbidden")
        self.user = user
        try:
            self.dep, self.server, self.rest = split_route(self.request.path[len(s["prefix"]):])
            self.target = s["registry"][self.dep][self.server]
        except (ValueError, KeyError):
            self.set_status(404)
            return self.finish("not found")
        self._upstream = (
            f"{self.target.host}:{self.target.port}",
            self.rest + ("?" + q if (q := strip_token(self.request.query)) else ""),
        )
        self._headers_out = forward_headers(
            self._flat_headers(),
            ui=self.server == "UI",
            origin=f"https://{self.target.host}:{self.target.port}",
        )

    def _flat_headers(self):
        h = self.request.headers
        d = dict(h)  # repeated headers are comma-joined, valid for all but Cookie
        if "Cookie" in d:
            d["Cookie"] = "; ".join(h.get_list("Cookie"))
        return d

    def _access_log(self, status):
        log.info(
            "%s %s %s %s %s %s %dms", self.user, self.dep, self.server,
            self.request.method, self.rest, status, (time.monotonic() - self._t0) * 1000,
        )  # fmt: skip

    def on_finish(self):
        if self.get_status() != 101:
            self._access_log(self.get_status())


@web.stream_request_body
class _Http(_Route, web.RequestHandler):
    async def prepare(self):
        self._task = None
        self._queue = queues.Queue(maxsize=8)
        self._got_headers = False
        self._closed = False
        self._conn_holder = {}
        await super().prepare()
        if not self._finished:
            self.request.connection.set_max_body_size(1 << 40)

    def compute_etag(self):
        return None

    def _client(self):
        return _station_client(self.settings["_clients"], self.target, self.settings["max_clients"])

    def _has_body(self):
        h = self.request.headers
        return int(h.get("Content-Length") or 0) > 0 or "Transfer-Encoding" in h

    def _start(self):
        if self._task is None:
            self._task = asyncio.ensure_future(self._forward())

    async def data_received(self, chunk):
        self._start()
        await self._queue.put(chunk)

    async def _handle(self, *args):
        self._start()
        if self._has_body():
            await self._queue.put(None)
        await self._task

    get = head = post = put = patch = delete = options = _handle

    def on_connection_close(self):
        self._closed = True
        self._conn_holder["closed"] = True  # a still-queued request aborts when it gets its slot
        conn = self._conn_holder.get("conn")
        if conn is not None:
            conn.abort()
        if not self._queue.full():
            self._queue.put_nowait(None)  # unblock a body_producer

    def _on_header(self, line):
        if line.startswith("HTTP/"):
            _, code, *reason = line.split(None, 2)
            self.clear()
            for h in ("Content-Type", "Server", "Date"):
                self.clear_header(h)
            self.set_status(int(code), reason[0].strip() if reason else None)
            self._got_headers = True
        elif ":" in line:
            k, _, v = line.partition(":")
            if k.strip().lower() not in _HOP:
                self.add_header(k.strip(), v.strip())

    def _on_chunk(self, chunk):
        self.write(chunk)
        self.flush()

    async def _forward(self):
        async def producer(write):
            while (chunk := await self._queue.get()) is not None:
                await write(chunk)

        hostport, path = self._upstream
        body = {"body_producer": producer} if self._has_body() else {}
        req = HTTPRequest(
            f"https://{hostport}{path}",
            method=self.request.method,
            headers=self._headers_out,
            ssl_options=self.settings["ssl_ctx"],
            connect_timeout=10,
            request_timeout=_NO_TIMEOUT,
            follow_redirects=False,
            decompress_response=False,
            allow_nonstandard_methods=True,
            streaming_callback=self._on_chunk,
            header_callback=self._on_header,
            **body,
        )
        req.conn_holder = self._conn_holder
        try:
            resp = await self._client().fetch(req, raise_error=False)
            err = resp.error if resp.code == 599 else None
        except Exception as e:
            err = e
        if self._closed:
            return
        if err is None:
            return self.finish()
        log.warning("upstream %s/%s failed: %r", self.dep, self.server, err)
        if self._got_headers:  # response already partly sent
            return self.request.connection.close()
        self.clear()
        self.set_status(502)
        self.finish(f"upstream unavailable: deployment {self.dep!r} server {self.server!r}")


class _Ws(_Route, websocket.WebSocketHandler):
    # check_origin is deliberately not overridden: tornado's default (Origin must match
    # Host) is the proxy's cross-site websocket protection.
    async def prepare(self):
        self.up = None
        self._pump = None
        await super().prepare()

    async def open(self, *args):
        hostport, path = self._upstream
        try:
            self.up = await websocket.websocket_connect(
                HTTPRequest(
                    f"wss://{hostport}{path}",
                    headers=self._headers_out,
                    ssl_options=self.settings["ssl_ctx"],
                    connect_timeout=10,
                    request_timeout=30,
                )
            )
        except Exception as e:
            log.warning("upstream ws %s/%s failed: %r", self.dep, self.server, e)
            self.close(1011, "upstream unavailable")
            return
        self._pump = asyncio.ensure_future(self._relay())

    async def _relay(self):
        try:
            while (msg := await self.up.read_message()) is not None:
                await self.write_message(msg, binary=isinstance(msg, bytes))
        except websocket.WebSocketClosedError:
            pass
        finally:
            self.close(self.up.close_code, self.up.close_reason)

    async def on_message(self, message):
        if self.up is None:
            return
        try:
            await self.up.write_message(message, binary=isinstance(message, bytes))
        except websocket.WebSocketClosedError:
            self.close()

    def on_close(self):
        if self._pump:
            self._pump.cancel()
        if self.up:
            self.up.close(self.close_code, self.close_reason)
        self._access_log(101)


class _Upgrade(routing.Matcher):
    def __init__(self, prefix):
        self.prefix = prefix + "/"

    def match(self, request):
        if (
            request.headers.get("Upgrade", "").lower() == "websocket"
            and request.path.startswith(self.prefix)
        ):
            return {}


def make_app(
    registry, ssl_ctx, *, prefix="/services/helao", get_user=None, canonical_host=None, max_clients=100
):
    """``get_user(handler) -> str | None`` (sync or async); anything but a non-empty str
    (or no hook) means unauthenticated: 403. ``max_clients`` caps concurrent fetches per station."""
    app = web.Application(
        [
            routing.Rule(_Upgrade(prefix), _Ws),
            (rf"{prefix}/.*", _Http),
        ],
        registry=registry,
        ssl_ctx=ssl_ctx,
        prefix=prefix,
        get_user=get_user,
        canonical_host=canonical_host,
        max_clients=max_clients,
        _clients={},
    )
    app.close_clients = lambda: [c.close() for c in app.settings["_clients"].values()]
    return app
