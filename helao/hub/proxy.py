"""mTLS forwarding core of the helao hub proxy.

Runs under the JupyterHub env's python: stdlib, tornado, yaml and jupyterhub only, no
helao.* imports. Authentication is a hook (``get_user``); ``hub_get_user`` is the JupyterHub one.
"""

import argparse
import asyncio
import inspect
import logging
import re
import secrets
import signal
import ssl
import sys
import time
from urllib.parse import unquote, urlsplit

import tornado
from tornado import httputil, queues, routing, web, websocket
from tornado.httpclient import HTTPRequest
from tornado.simple_httpclient import (
    HTTPStreamClosedError,
    SimpleAsyncHTTPClient,
    _HTTPConnection,
)

from helao.hub.registry import load_registry

log = logging.getLogger("helao.hub")

_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "trailers", "transfer-encoding", "upgrade",
}  # fmt: skip
# upstream response headers that must not reach the browser on the hub origin
_DROP_RESP = {"set-cookie", "service-worker-allowed", "clear-site-data"}
# replaced on orch and bokeh routes
_SET_RESP = {"content-security-policy", "x-content-type-options"}
_HTML_CAP = 1 << 20  # a Bokeh server page is ~3 KB; anything bigger is not one
_BOKEH_STATIC = re.compile(rb'\b(src|href)="/static/')
# shortcut: one-week cap stands in for "no timeout" (tornado treats None as its 20 s default).
_NO_TIMEOUT = 7 * 24 * 3600


def rewrite_bokeh_html(body: bytes, mount: str) -> bytes:
    """Point a Bokeh page's path-absolute ``/static/`` assets at the proxy mount.

    Bokeh 3.10 server pages hold no other absolute path: BokehJS derives its
    websocket URL from ``location.pathname``, so it follows the mount by itself.
    """
    prefix = mount.encode()
    return _BOKEH_STATIC.sub(lambda m: m.group(1) + b'="' + prefix + b"/static/", body)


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


def forward_headers(headers: dict, *, kind: str, origin: str) -> dict:
    """Drop every cookie, credentials, hop-by-hop and spoofable headers.

    ``ui`` and ``bokeh`` routes get ``Origin`` rewritten to the station (both check
    their websocket Origin against their own host:port); ``ui`` adds the proxy marker
    that selects the prefixed Reflex bundle; ``bokeh`` asks for an uncompressed body,
    because its HTML pages are rewritten.
    """
    own_origin = kind in ("ui", "bokeh")
    out = {}
    for k, v in headers.items():
        low = k.lower()
        if (
            low in _HOP
            # cookie: HubOAuth's session cookie embeds the user's hub token; helao uses no cookies
            or low in ("cookie", "authorization", "host", "x-helao-proxy")
            or low.startswith("sec-websocket-")
            or (own_origin and low == "origin")
            or (kind == "bokeh" and low == "accept-encoding")
        ):
            continue
        out[k] = v
    if kind == "ui":
        out["X-Helao-Proxy"] = "1"
    if own_origin:
        out["Origin"] = origin
    if kind == "bokeh":
        out["Accept-Encoding"] = "identity"
    return out


_UUID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I
)


def strip_token(query: str, keep_uuid: bool = False) -> str:
    """Remove the ``token`` parameter, leaving the other pairs byte-identical.

    ``keep_uuid`` (UI routes) keeps a UUID-shaped value: that is Reflex's own client token
    (``/_event?token=<uuid>``), which the station needs to link the session. A hub API token
    is 32 hex characters without dashes, so it never matches and is always removed.
    """

    def keep(p: str) -> bool:
        name, _, value = p.partition("=")
        if unquote(name.replace("+", " ")) != "token":
            return True
        return keep_uuid and bool(_UUID.fullmatch(unquote(value)))

    return "&".join(p for p in query.split("&") if keep(p))


# socket.io packet inside an engine.io message frame: 4, packet type 0-6, optional
# binary-attachment count "N-", then an explicit namespace terminated by ",".
_SIO_NSP = re.compile(r"(4[0-6])(\d+-)?(/[^,]*),")


def nsp_to_station(msg: str, mount: str) -> str:
    """Strip the proxy mount from a client socket.io namespace (``<mount>/_event`` -> ``/_event``).

    The prefixed Reflex bundle derives its namespace from the URL path, the station serves
    the bare one. Packets without an explicit namespace under the mount are left alone.
    """
    m = _SIO_NSP.match(msg)
    if not m or not m.group(3).startswith(mount + "/"):
        return msg
    return f"{m.group(1)}{m.group(2) or ''}{m.group(3)[len(mount):]},{msg[m.end():]}"


def nsp_to_client(msg: str, mount: str) -> str:
    """Put the proxy mount back on a station socket.io namespace (``/_event`` -> ``<mount>/_event``)."""
    m = _SIO_NSP.match(msg)
    if not m:
        return msg
    return f"{m.group(1)}{m.group(2) or ''}{mount}{m.group(3)},{msg[m.end():]}"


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
        self._dead = bool(
            holder and holder.get("closed")
        )  # client left while we were queued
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
        clients[target] = _Client(
            force_instance=True, max_clients=max_clients, max_body_size=1 << 40
        )
    return clients[target]


class _Route:
    """Shared auth + routing; subclasses mix this into a tornado handler."""

    async def prepare(self):
        self._t0 = time.monotonic()
        self.user, self.dep, self.server, self.rest, self.target = (
            "-",
            "-",
            "-",
            "-",
            None,
        )
        s = self.settings
        canon = s["canonical_host"]
        if canon and self.request.host != canon:
            return self.redirect(f"https://{canon}{self.request.uri}", permanent=True)
        user = s["get_user"](self) if s["get_user"] else None
        if inspect.isawaitable(user):
            user = await user
        if self._finished:  # the hook answered itself (login redirect)
            return
        if not (isinstance(user, str) and user):
            self.set_status(403)
            return self.finish("forbidden")
        self.user = user
        try:
            self.dep, self.server, self.rest = split_route(
                self.request.path[len(s["prefix"]) :]
            )
            self.target = s["registry"][self.dep][self.server]
        except (ValueError, KeyError):
            self.set_status(404)
            return self.finish("not found")
        kind = self.target.kind
        self._upstream = (
            f"{self.target.host}:{self.target.port}",
            self.rest
            + (
                "?" + q
                if (q := strip_token(self.request.query, keep_uuid=kind == "ui"))
                else ""
            ),
        )
        self._headers_out = forward_headers(
            self._flat_headers(),
            kind=kind,
            origin=f"https://{self.target.host}:{self.target.port}",
        )

    def check_xsrf_cookie(self):
        """Hub XSRF check (HubOAuth calls this for cookie auth), exempting same-origin read-only requests.
        Read-only only: on path-based TLJH every hub page shares the origin, so same-origin
        is not "our page" and POST/DELETE keep the hub's check (spec F4)."""
        if self.request.method not in ("GET", "HEAD", "OPTIONS"):
            return super().check_xsrf_cookie()
        h = self.request.headers
        site = h.get("Sec-Fetch-Site")
        if site is not None:
            if site == "same-origin":
                return
        else:  # browsers without Fetch Metadata
            o = urlsplit(h.get("Origin", ""))
            if o.scheme == "https" and o.netloc.lower() == self.request.host.lower():
                return
        return super().check_xsrf_cookie()

    def _flat_headers(self):
        return dict(
            self.request.headers
        )  # repeated headers are comma-joined (Cookie is dropped anyway)

    def _request_summary(self):
        # tornado uses request.uri, whose query can carry ``?token=``
        return f"{self.request.method} {self.request.path} ({self.request.remote_ip})"

    def log_exception(self, typ, value, tb):
        # tornado's default also logs ``%r`` of the request (uri included) for uncaught exceptions
        if isinstance(value, web.HTTPError):
            return super().log_exception(typ, value, tb)  # uses _request_summary only
        log.error(
            "Uncaught exception %s", self._request_summary(), exc_info=(typ, value, tb)
        )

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
        self._html = None  # bytearray while buffering a Bokeh HTML page for rewrite
        self._html_over = False
        self._html_enc = ""
        self._html_ctype = ""
        await super().prepare()
        if not self._finished:
            self.request.connection.set_max_body_size(1 << 40)

    def compute_etag(self):
        return None

    def _client(self):
        return _station_client(
            self.settings["_clients"], self.target, self.settings["max_clients"]
        )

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
        # a still-queued request aborts when it gets its slot
        self._conn_holder["closed"] = True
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
            kind = self.target.kind
            if kind != "ui":  # station-served content shares the hub origin
                # sandbox all but bokeh pages (they need script): an unknown kind fails closed
                if kind != "bokeh":
                    self.set_header("Content-Security-Policy", "sandbox")
                self.set_header("X-Content-Type-Options", "nosniff")
        elif ":" in line:
            k, _, v = line.partition(":")
            k, v = k.strip(), v.strip()
            low = k.lower()
            if self.target.kind == "bokeh":
                if low == "content-type":
                    self._html_ctype = v.split(";", 1)[0].strip().lower()
                elif low == "content-encoding":
                    self._html_enc = v.lower()
                elif low == "content-length" and self.request.method == "GET":
                    return  # tornado sets it for a rewritten page, or chunks a stream
            if (
                low in _HOP
                or low in _DROP_RESP
                or (self.target.kind != "ui" and low in _SET_RESP)
            ):
                return
            self.add_header(k, self._rewrite_location(v) if low == "location" else v)
        elif (
            not line.strip()
        ):  # end of headers: buffer a Bokeh page instead of streaming it
            if (
                self.target.kind == "bokeh"
                and self.request.method == "GET"
                and self._html_ctype == "text/html"
            ):
                self._html = bytearray()

    def _rewrite_location(self, loc):
        """Keep a station redirect on the proxy: path-absolute ``{prefix}/{dep}/{server}/...``."""
        base = f"https://{self.target.host}:{self.target.port}"
        if loc.startswith(base) and loc[len(base) : len(base) + 1] in (
            "",
            "/",
            "?",
            "#",
        ):
            loc = loc[len(base) :]
        elif not loc.startswith("/") or loc.startswith("//"):
            return loc  # another host (or protocol-relative): not ours to rewrite
        return f"{self.settings['prefix']}/{self.dep}/{self.server}{loc}"

    def _on_chunk(self, chunk):
        if self._html is not None:
            if self._html_over:
                return
            if len(self._html) + len(chunk) > _HTML_CAP:
                self._html_over = True
                self._html.clear()
                conn = self._conn_holder.get("conn")
                if conn is not None:  # stop reading now: _forward answers 502
                    conn.abort()
            else:
                self._html += chunk
            return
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
        if self._html is not None and (err is None or self._html_over):
            return self._finish_html()
        if err is None:
            return self.finish()
        log.warning("upstream %s/%s failed: %r", self.dep, self.server, err)
        if self._got_headers and self._html is None:  # response already partly sent
            return self.request.connection.close()
        self.clear()
        self.set_status(502)
        self.finish(
            f"upstream unavailable: deployment {self.dep!r} server {self.server!r}"
        )

    def _finish_html(self):
        if self._html_over or self._html_enc not in ("", "identity"):
            why = (
                "too large to rewrite"
                if self._html_over
                else "compressed; cannot rewrite"
            )
            self.clear()
            self.set_status(502)
            return self.finish(
                f"Bokeh page {why}: deployment {self.dep!r} server {self.server!r}"
            )
        mount = f"{self.settings['prefix']}/{self.dep}/{self.server}"
        self.finish(rewrite_bokeh_html(bytes(self._html), mount))


class _Ws(_Route, websocket.WebSocketHandler):
    # check_origin is deliberately not overridden: tornado's default (Origin must match
    # Host) is the proxy's cross-site websocket protection.
    async def prepare(self):
        self.up = None
        self._pump = None
        self._offered = []
        self._mount = ""
        await super().prepare()
        if (
            self.target is not None and self.target.kind == "ui"
        ):  # the prefixed Reflex bundle puts this mount into socket.io namespaces
            self._mount = f"{self.settings['prefix']}/{self.dep}/{self.server}"

    def select_subprotocol(self, subprotocols):
        # Browsers fail a websocket whose handshake does not echo a requested subprotocol, and
        # Reflex's client always requests one (its version). The station's backend echoes the
        # first one, so echo that here too and offer the same list upstream.
        self._offered = list(subprotocols)
        return subprotocols[0] if subprotocols else None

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
                ),
                subprotocols=self._offered or None,
            )
        except Exception as e:
            log.warning("upstream ws %s/%s failed: %r", self.dep, self.server, e)
            self.close(1011, "upstream unavailable")
            return
        if (
            self.ws_connection is None
        ):  # client left while the upstream connect was in flight
            self.up.close()
            return
        self._pump = asyncio.ensure_future(self._relay())

    async def _relay(self):
        try:
            while (msg := await self.up.read_message()) is not None:
                if self._mount and isinstance(msg, str):
                    msg = nsp_to_client(msg, self._mount)
                await self.write_message(msg, binary=isinstance(msg, bytes))
        except websocket.WebSocketClosedError:
            pass
        finally:
            self.close(self.up.close_code, self.up.close_reason)

    async def on_message(self, message):
        if self.up is None:
            return
        if self._mount and isinstance(message, str):
            message = nsp_to_station(message, self._mount)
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
        if request.headers.get(
            "Upgrade", ""
        ).lower() == "websocket" and request.path.startswith(self.prefix):
            return {}


async def hub_get_user(handler):
    """Username from a hub token (Authorization header; ``?token=`` only on websockets, and
    only when the client sends ``Sec-Fetch-Mode: websocket``) or the HubOAuth cookie; None if unauthenticated. An unauthenticated browser page load (GET,
    Accept text/html) is redirected to the hub login instead."""
    import os

    from jupyterhub.services.auth import HubOAuth
    from tornado.httputil import url_concat

    auth = HubOAuth.instance()
    model = await auth.get_user(handler, sync=False)
    if model:
        # token and cookie alike must carry the service's access scope; fail closed if unset
        need = auth.access_scopes or {
            f"access:services!service={os.getenv('JUPYTERHUB_SERVICE_NAME', 'helao')}"
        }
        name = model.get("name")
        if isinstance(name, str) and name and auth.check_scopes(need, model):
            return name
        return None  # authenticated but not allowed: no login redirect (it would loop)
    r = handler.request
    if (
        r.method == "GET"
        and "text/html" in r.headers.get("Accept", "")
        and r.headers.get("Upgrade", "").lower() != "websocket"
    ):
        state = auth.set_state_cookie(handler, next_url=r.uri)
        handler.redirect(url_concat(auth.login_url, {"state": state}))
    return None


def _log_request(handler):
    """tornado's default access log prints the full URI; the query can carry ``?token=``."""
    st = handler.get_status()
    log.log(
        logging.INFO if st < 400 else logging.WARNING if st < 500 else logging.ERROR,
        "%s %s %d %.0fms", handler.request.method, handler.request.path, st,
        handler.request.request_time() * 1000,
    )  # fmt: skip


def make_app(
    registry,
    ssl_ctx,
    *,
    prefix="/services/helao",
    get_user=None,
    canonical_host=None,
    max_clients=100,
    extra_rules=(),
):
    """``get_user(handler) -> str | None`` (sync or async); anything but a non-empty str
    (or no hook) means unauthenticated: 403. ``max_clients`` caps concurrent fetches per station.
    ``extra_rules`` (e.g. the OAuth callback) match before the proxy routes."""
    app = web.Application(
        [
            *extra_rules,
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
        log_function=_log_request,
        cookie_secret=secrets.token_bytes(
            32
        ),  # HubOAuth keeps its token and state in secure cookies
    )
    app.close_clients = lambda: [c.close() for c in app.settings["_clients"].values()]
    return app


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m helao.hub")
    ap.add_argument("--registry", required=True)
    ap.add_argument("--ca", required=True)
    ap.add_argument("--cert", required=True)
    ap.add_argument("--key", required=True)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--canonical-host", required=True)
    a = ap.parse_args(argv)

    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    log.addHandler(h)
    log.setLevel(logging.INFO)

    from jupyterhub.services.auth import HubOAuth, HubOAuthCallbackHandler

    HubOAuth.instance()  # fail at start, not on the first request, if the hub env is missing

    prefix = "/services/helao"
    app = make_app(
        load_registry(a.registry),
        upstream_ssl_context(a.ca, a.cert, a.key),
        prefix=prefix,
        get_user=hub_get_user,
        canonical_host=a.canonical_host,
        extra_rules=[(rf"{prefix}/oauth_callback", HubOAuthCallbackHandler)],
    )

    async def serve():
        # shortcut: loopback only; the hub reaches the service via its configured `url`, so no --host until it must be remote.
        srv = app.listen(a.port, address="127.0.0.1")
        stop = asyncio.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        log.info(
            "helao hub proxy on 127.0.0.1:%d, canonical host %s",
            a.port,
            a.canonical_host,
        )
        await stop.wait()
        srv.stop()
        app.close_clients()

    asyncio.run(serve())
    return 0
