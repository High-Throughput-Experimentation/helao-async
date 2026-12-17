"""Tests for helao.hub.proxy: mTLS forwarding core. Self-contained (no root conftest)."""

import asyncio
import hashlib
import http.client
import json
import logging
import pathlib
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request

import pytest
from tornado import httpserver, netutil, web, websocket
from tornado.httpclient import HTTPClientError, HTTPRequest

from helao.helpers import helao_ca
from helao.hub.proxy import (
    forward_headers,
    make_app,
    rewrite_bokeh_html,
    split_route,
    strip_token,
    upstream_ssl_context,
)
from helao.hub.registry import Target

PREFIX = "/services/helao"
FIXTURE = (
    pathlib.Path(__file__).parent / "data" / "bokeh_3_10_server_page.html"
).read_bytes()
MOUNT = f"{PREFIX}/x/BK"


def test_split_route():
    assert split_route("/eche10/UI/_event/x") == ("eche10", "UI", "/_event/x")
    assert split_route("/eche10/ORCH") == ("eche10", "ORCH", "/")


@pytest.mark.parametrize(
    "path",
    ["/eche10/UI/%2e%2e/x", "/eche10/UI/a/../../b", "//UI/x", "/eche10//x", "/eche10"],
)
def test_split_route_rejects(path):
    with pytest.raises(ValueError):
        split_route(path)


def test_forward_headers_strips_credentials():
    out = forward_headers(
        {
            "Cookie": "jupyterhub-hub-login=a; keep=1; jupyterhub-services=b",
            "Authorization": "token t",
            "Host": "hte-note-01.caltech.edu",
            "Connection": "keep-alive",
            "Transfer-Encoding": "chunked",
            "X-Helao-Proxy": "spoofed",
            "Accept": "x",
        },
        kind="orch",
        origin="https://h:1",
    )
    low = {k.lower(): v for k, v in out.items()}
    assert low == {"accept": "x"}  # every cookie is dropped


def test_forward_headers_ui():
    out = forward_headers(
        {"origin": "https://evil", "Accept": "x"}, kind="ui", origin="https://h:1"
    )
    assert out["X-Helao-Proxy"] == "1" and out["Origin"] == "https://h:1"
    assert [k for k in out if k.lower() == "origin"] == ["Origin"]


def test_strip_token():
    assert strip_token("token=abc&a=1&b=%20x") == "a=1&b=%20x"
    assert strip_token("a=1&%74oken=z&token") == "a=1"
    assert strip_token("") == ""


# ---- end-to-end fixture: fake mTLS upstream + proxy, one background loop ----


class Echo(web.RequestHandler):
    def _go(self, *args):
        body = self.request.body
        self.write(
            {
                "method": self.request.method,
                "path": self.request.path,
                "query": self.request.query,
                "headers": {k.lower(): v for k, v in self.request.headers.get_all()},
                "len": len(body),
                "sha": hashlib.sha256(body).hexdigest(),
            }
        )

    get = post = put = delete = _go


class Slow(web.RequestHandler):
    async def get(self):
        await asyncio.sleep(25)
        self.write("slow-done")


class Hang(web.RequestHandler):
    async def get(self):
        await asyncio.sleep(3600)


async def _co(value):
    return value


def auth_stub(h):
    """Mode from X-Mode: sync or async user lookups, valid and invalid results."""
    mode = h.request.headers.get("X-Mode", "")
    value = {"none": None, "empty": "", "dict": {"n": "a"}, "alice": "alice"}[
        mode.split("-")[1]
    ]
    return value if mode.startswith("sync") else _co(value)


class EchoWS(websocket.WebSocketHandler):
    events: list = []

    def on_message(self, message):
        if message == "bye":
            self.close(4001, "up-bye")
        else:
            self.write_message(message, binary=isinstance(message, bytes))

    def on_close(self):
        EchoWS.events.append(("closed", self.close_code))


class WsHeaders(websocket.WebSocketHandler):
    def open(self):
        self.write_message({k.lower(): v for k, v in self.request.headers.get_all()})


class Leaky(web.RequestHandler):
    def get(self):
        self.add_header("Set-Cookie", "jupyterhub-session-id=x; Path=/")
        self.add_header("Set-Cookie", "other=1")
        self.add_header("Service-Worker-Allowed", "/")
        self.add_header("Clear-Site-Data", '"cookies"')
        self.set_header("Content-Security-Policy", "default-src *")
        self.set_header("X-Content-Type-Options", "sniff-please")
        self.write("ok")


class Redir(web.RequestHandler):
    def get(self, kind):
        self.set_status(307)
        self.set_header(
            "Location",
            {
                "abs": f"https://{self.request.host}/dir/?a=1",
                "bare": f"https://{self.request.host}",
                "path": "/dir/",
                "other": "https://example.org/dir/",
                "lookalike": f"https://{self.request.host}9/dir/",
            }[kind],
        )


class ProtoWS(websocket.WebSocketHandler):
    """Like Reflex's backend: echo the first offered subprotocol, report what it got."""

    def select_subprotocol(self, subprotocols):
        return subprotocols[0] if subprotocols else None

    def open(self):
        self.write_message(self.selected_subprotocol or "")


class ProtoListWS(websocket.WebSocketHandler):
    """Like Bokeh's server: echo 'bokeh', report every offered subprotocol (the token rides there)."""

    def select_subprotocol(self, subprotocols):
        self.offered = list(subprotocols)
        return subprotocols[0] if subprotocols else None

    def open(self):
        self.write_message(json.dumps(self.offered))


class BkPage(web.RequestHandler):
    def get(self):
        self.set_header("Content-Type", "text/html; charset=utf-8")
        self.write(FIXTURE)

    def head(self):
        self.set_header("Content-Type", "text/html; charset=utf-8")
        self.set_header("Content-Length", str(len(FIXTURE)))


class BkPageUpper(web.RequestHandler):
    def get(self):
        self.set_header("Content-Type", "Text/HTML; Charset=UTF-8")
        self.write(FIXTURE)


class BkBig(web.RequestHandler):
    def get(self):
        self.set_header("Content-Type", "text/html")
        self.write(b'<script src="/static/a.js"></script>' + b"x" * (1 << 20))


class BkGz(web.RequestHandler):
    def get(self):
        self.set_header("Content-Type", "text/html")
        self.set_header("Content-Encoding", "gzip")
        self.write(b"\x1f\x8bnot-really-gzip")


class BkJs(web.RequestHandler):
    def get(self):
        self.set_header("Content-Type", "application/javascript")
        self.write(b"const t = '<script src=\"/static/x.js\">';")


class BkStream(web.RequestHandler):
    """A broken station: text/html that never ends."""

    async def get(self):
        self.set_header("Content-Type", "text/html")
        for _ in range(40):
            self.write(b"z" * 65536)
            await self.flush()
        await asyncio.sleep(3600)


class BkCut(web.RequestHandler):
    async def get(self):
        self.set_header("Content-Type", "text/html")
        self.set_header("Content-Length", "100000")
        self.write(b"<html>" + b"y" * 1000)
        await self.flush()
        self.request.connection.close()


class RecWS(websocket.WebSocketHandler):
    """Reports what the station received, then sends a namespaced socket.io packet."""

    def on_message(self, message):
        self.write_message("got:" + message)
        self.write_message('44/_event,"Unable to connect"')


class SlowWS(websocket.WebSocketHandler):
    events: list = []

    async def prepare(self):
        await asyncio.sleep(1.5)

    def open(self):
        SlowWS.events.append("opened")

    def on_close(self):
        SlowWS.events.append("closed")


class Hit(web.RequestHandler):
    hits: list = []

    def get(self, *a):
        Hit.hits.append(self.request.path)
        self.write("hit")


class Env:
    pass


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    d = tmp_path_factory.mktemp("pki")
    helao_ca.init_ca(d)
    ca = str(d / helao_ca.CA_CERT)
    srv_cert, srv_key = helao_ca.issue_server(d, "upstream", ["127.0.0.1"])
    cli_cert, cli_key = helao_ca.issue_client(d, "proxy")

    e = Env()
    e.ca = ca
    e.loop = asyncio.new_event_loop()
    threading.Thread(target=e.loop.run_forever, daemon=True).start()

    async def black_hole():  # accepts TCP, never speaks TLS: the connect hangs
        held = []
        srv = await asyncio.start_server(lambda r, w: held.append(w), "127.0.0.1", 0)
        return srv, srv.sockets[0].getsockname()[1]

    e.hole_port = asyncio.run_coroutine_threadsafe(black_hole(), e.loop).result(10)[1]

    up_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    up_ctx.load_cert_chain(str(srv_cert), str(srv_key))
    up_ctx.load_verify_locations(ca)
    up_ctx.verify_mode = ssl.CERT_REQUIRED

    def serve(app, ctx=None):
        async def start():
            socks = netutil.bind_sockets(0, "127.0.0.1")
            srv = httpserver.HTTPServer(app, ssl_options=ctx)
            srv.add_sockets(socks)
            return srv, socks[0].getsockname()[1]

        srv, port = asyncio.run_coroutine_threadsafe(start(), e.loop).result(10)
        return port

    up_app = web.Application(
        [
            (r"/slow", Slow),
            (r"/hang", Hang),
            (r"/ws", EchoWS),
            (r"/wshdr", WsHeaders),
            (r"/wsproto", ProtoWS),
            (r"/wsrec", RecWS),
            (r"/slowws", SlowWS),
            (r"/wsprotolist", ProtoListWS),
            (r"/bkpage", BkPage),
            (r"/bkpage_upper", BkPageUpper),
            (r"/bkbig", BkBig),
            (r"/bkgz", BkGz),
            (r"/bkjs", BkJs),
            (r"/bkcut", BkCut),
            (r"/bkstream", BkStream),
            (r"/leak", Leaky),
            (r"/redir/(.*)", Redir),
            (r"/.*", Echo),
        ]
    )
    e.up_port = serve(up_app, up_ctx)
    e.down_port = _free_port()
    # stations whose cert the proxy must refuse: signed by a foreign CA, and wrong SAN
    rd = tmp_path_factory.mktemp("rogue")
    helao_ca.init_ca(rd)
    rc, rk = helao_ca.issue_server(rd, "rogue", ["127.0.0.1"])
    # issue_server always adds 127.0.0.1 to the SANs, so use the private signer for a wrong-SAN leaf
    bc, bk, _, _ = helao_ca._issue(
        d,
        "badsan",
        days=30,
        ekus=[helao_ca.ExtendedKeyUsageOID.SERVER_AUTH],
        sans=["10.9.9.9"],
    )
    hit_app = web.Application([(r"/.*", Hit)])
    plain = {}
    for name, (c, k) in {"rogue": (rc, rk), "badsan": (bc, bk)}.items():
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(c), str(k))
        plain[name] = serve(hit_app, ctx)
    registry = {
        "x": {
            "UI": Target("127.0.0.1", e.up_port, "ui"),
            "BK": Target("127.0.0.1", e.up_port, "bokeh"),
            "ODD": Target(
                "127.0.0.1", e.up_port, "Bokeh"
            ),  # unknown kind: must fail closed
            "ORCH": Target("127.0.0.1", e.up_port),
            "DOWN": Target("127.0.0.1", e.down_port),
            "ROGUE": Target("127.0.0.1", plain["rogue"]),
            "BADSAN": Target("127.0.0.1", plain["badsan"]),
        }
    }
    e.ssl_ctx = upstream_ssl_context(ca, str(cli_cert), str(cli_key))
    proxy_app = make_app(
        registry,
        e.ssl_ctx,
        prefix=PREFIX,
        get_user=lambda h: h.request.headers.get("X-User"),
    )
    e.proxy_port = serve(proxy_app)
    e.auth_port = serve(
        make_app(registry, e.ssl_ctx, prefix=PREFIX, get_user=auth_stub)
    )
    e.serve = serve
    e.apps = []
    e.canon_port = serve(
        make_app(
            registry,
            e.ssl_ctx,
            prefix=PREFIX,
            get_user=lambda h: "u",
            canonical_host="hub.example",
        )
    )
    yield e
    for a in e.apps:
        e.loop.call_soon_threadsafe(a.close_clients)
    e.loop.call_soon_threadsafe(e.loop.stop)


def call(
    env,
    path,
    *,
    method="GET",
    headers=None,
    data=None,
    user="alice",
    timeout=60,
    port=None,
):
    h = dict(headers or {})
    if user:
        h["X-User"] = user
    r = urllib.request.Request(
        f"http://127.0.0.1:{port or env.proxy_port}{PREFIX}{path}",
        method=method,
        headers=h,
        data=data,
    )
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()


def echo(env, path, **kw):
    status, body = call(env, path, **kw)
    assert status == 200, body
    return json.loads(body)


def test_encoded_traversal_rejected_via_app(env):
    assert call(env, "/x/UI/%2e%2e/x")[0] == 404
    assert call(env, "/x/UI/a/../../b")[0] == 404


def test_ui_route_adds_proxy_header_and_origin(env):
    ui = echo(env, "/x/UI/_event/y", headers={"Origin": "https://evil.example"})
    assert ui["headers"]["x-helao-proxy"] == "1"
    assert ui["headers"]["origin"] == f"https://127.0.0.1:{env.up_port}"
    assert ui["path"] == "/_event/y"
    orch = echo(env, "/x/ORCH/start", headers={"X-Helao-Proxy": "spoof"})
    assert "x-helao-proxy" not in orch["headers"] and "origin" not in orch["headers"]


def test_credentials_stripped_end_to_end(env):
    got = echo(
        env,
        "/x/ORCH/a",
        headers={
            "Cookie": "jupyterhub-hub-login=s; keep=1",
            "Authorization": "token t",
        },
    )
    assert "cookie" not in got["headers"]
    assert "authorization" not in got["headers"]


def test_post_body_and_query_forwarded(env):
    body = b"0123456789abcdef" * (10 * 1024 * 1024 // 16)
    got = echo(env, "/x/ORCH/start?token=abc&a=1", method="POST", data=body)
    assert got["method"] == "POST" and got["path"] == "/start"
    assert got["query"] == "a=1"
    assert got["len"] == len(body) and got["sha"] == hashlib.sha256(body).hexdigest()


def test_unknown_deployment_or_server_404(env):
    assert call(env, "/nope/UI/x")[0] == 404
    assert call(env, "/x/NOPE/x")[0] == 404


def test_unauthenticated_403(env):
    assert call(env, "/x/ORCH/start", user=None)[0] == 403


def test_canonical_host_redirect(env):
    r = urllib.request.Request(
        f"http://127.0.0.1:{env.canon_port}{PREFIX}/x/ORCH/a?b=1"
    )

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    with pytest.raises(urllib.error.HTTPError) as ei:
        urllib.request.build_opener(NoRedirect).open(r)
    assert ei.value.code == 301
    assert ei.value.headers["Location"] == f"https://hub.example{PREFIX}/x/ORCH/a?b=1"


def test_client_cert_presented(env):
    bare = ssl.create_default_context(cafile=env.ca)
    with pytest.raises(OSError):
        with urllib.request.urlopen(
            f"https://127.0.0.1:{env.up_port}/x", context=bare, timeout=10
        ) as r:
            r.read()
    assert echo(env, "/x/ORCH/x")["path"] == "/x"


def test_upstream_down_502(env):
    status, body = call(env, "/x/DOWN/start")
    assert status == 502 and b"x" in body and b"DOWN" in body
    assert b"deployment 'x'" in body and b"server 'DOWN'" in body


def test_slow_upstream_completes(env):
    assert call(env, "/x/ORCH/slow", timeout=60) == (200, b"slow-done")


def _ws(env, path="/x/ORCH/ws", headers=None):
    h = {"X-User": "alice", **(headers or {})}
    return websocket.websocket_connect(
        HTTPRequest(f"ws://127.0.0.1:{env.proxy_port}{PREFIX}{path}", headers=h)
    )


def test_ws_relay_idle_and_close(env):
    async def run():
        c = await _ws(env)
        await c.write_message("hi")
        assert await c.read_message() == "hi"
        await asyncio.sleep(30)
        await c.write_message(b"\x00\x01", binary=True)
        assert await c.read_message() == b"\x00\x01"
        await c.write_message("again")
        assert await c.read_message() == "again"
        # upstream closes -> client side closes
        await c.write_message("bye")
        assert await c.read_message() is None
        assert c.close_code == 4001
        # client closes -> upstream side closes
        EchoWS.events.clear()
        c2 = await _ws(env)
        await c2.write_message("ping")
        assert await c2.read_message() == "ping"
        c2.close(4002, "client-bye")
        for _ in range(50):
            if EchoWS.events:
                break
            await asyncio.sleep(0.1)
        assert EchoWS.events == [("closed", 4002)]

    asyncio.run(run())


def test_ws_ui_origin_rewrite_and_foreign_origin_refused(env):
    async def run():
        c = await _ws(env, "/x/UI/ws", {"Origin": f"http://127.0.0.1:{env.proxy_port}"})
        await c.write_message("ok")
        assert await c.read_message() == "ok"
        c.close()
        with pytest.raises(HTTPClientError) as ei:
            await _ws(env, headers={"Origin": "http://evil.example"})
        assert ei.value.code == 403

    asyncio.run(run())


def test_ws_unauthenticated_refused(env):
    async def run():
        with pytest.raises(HTTPClientError) as ei:
            await websocket.websocket_connect(
                f"ws://127.0.0.1:{env.proxy_port}{PREFIX}/x/ORCH/ws"
            )
        assert ei.value.code == 403

    asyncio.run(run())


def test_multiple_cookie_lines_do_not_leak_hub_cookie(env):
    c = http.client.HTTPConnection("127.0.0.1", env.proxy_port, timeout=30)
    c.putrequest("GET", f"{PREFIX}/x/ORCH/a")
    c.putheader("X-User", "alice")
    c.putheader("Cookie", "keep=1")
    c.putheader("Cookie", "jupyterhub-hub-login=SECRET")
    c.putheader("Cookie", "also=2; jupyterhub-services=S2")
    c.endheaders()
    r = c.getresponse()
    got = json.loads(r.read())
    assert r.status == 200
    assert "cookie" not in got["headers"]


@pytest.mark.parametrize(
    "mode", ["async-none", "sync-empty", "async-empty", "sync-dict", "sync-none"]
)
def test_auth_gate_rejects_non_str_users(env, mode):
    assert (
        call(env, "/x/ORCH/a", user=None, port=env.auth_port, headers={"X-Mode": mode})[
            0
        ]
        == 403
    )


def test_async_get_user_forwarded(env):
    got = echo(
        env,
        "/x/ORCH/a",
        user=None,
        port=env.auth_port,
        headers={"X-Mode": "async-alice"},
    )
    assert got["path"] == "/a"


def test_ws_refused_when_async_user_is_none(env):
    async def run():
        with pytest.raises(HTTPClientError) as ei:
            await websocket.websocket_connect(
                HTTPRequest(
                    f"ws://127.0.0.1:{env.auth_port}{PREFIX}/x/ORCH/ws",
                    headers={"X-Mode": "async-none"},
                )
            )
        assert ei.value.code == 403

    asyncio.run(run())


def _raiser(exc):
    def get_user(h):
        raise exc

    return get_user


@pytest.mark.parametrize(
    "exc",
    [
        web.HTTPError(500, "x"),
        web.HTTPError(502, "Failed to connect"),
        RuntimeError("boom"),
    ],
)
@pytest.mark.parametrize("ws", [False, True])
def test_no_token_in_error_logs(env, caplog, exc, ws):
    """tornado's log_exception logs method+uri(+query) and %r of the request: ?token= must not reach any log."""
    app = make_app(
        {"x": {"ORCH": Target("127.0.0.1", env.up_port)}},
        env.ssl_ctx,
        prefix=PREFIX,
        get_user=_raiser(exc),
    )
    env.apps.append(app)
    port = env.serve(app)
    url = f"{PREFIX}/x/ORCH/ws?token=SECRET&a=1"
    with caplog.at_level(logging.DEBUG):
        if ws:

            async def run():
                with pytest.raises(HTTPClientError):
                    await websocket.websocket_connect(f"ws://127.0.0.1:{port}{url}")

            asyncio.run(run())
        else:
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request("GET", url)
            assert c.getresponse().status == getattr(exc, "status_code", 500)
            c.close()
        time.sleep(0.3)
    if not isinstance(exc, RuntimeError):
        assert any(
            r.name.startswith("tornado") for r in caplog.records
        )  # the error path did log
    for r in caplog.records:
        assert "SECRET" not in r.getMessage()
        assert "SECRET" not in (caplog.handler.formatter or logging.Formatter()).format(
            r
        )
    if isinstance(exc, RuntimeError):
        assert any(r.exc_info for r in caplog.records)  # traceback kept


def small_app(env):
    """Fresh app (fresh per-station clients), one slot per station.
    Stations: x/ORCH = A (127.0.0.1), y/ORCH = B (localhost, same upstream), x/HOLE = black hole.
    """
    reg = {
        "x": {
            "ORCH": Target("127.0.0.1", env.up_port),
            "HOLE": Target("127.0.0.1", env.hole_port),
        },
        "y": {"ORCH": Target("localhost", env.up_port)},
    }
    app = make_app(
        reg, env.ssl_ctx, prefix=PREFIX, get_user=lambda h: "u", max_clients=1
    )
    env.apps.append(app)
    return app, env.serve(app)


def _raw_get(port, path):
    s = socket.create_connection(("127.0.0.1", port))
    s.sendall(f"GET {PREFIX}{path} HTTP/1.1\r\nHost: h\r\nX-User: u\r\n\r\n".encode())
    time.sleep(1)  # let the proxy reach the upstream
    return s


def _ok(env, port, path):
    t0 = time.monotonic()
    assert call(env, path, user="u", port=port, timeout=8)[0] == 200
    assert time.monotonic() - t0 < 5


def test_station_clients_are_distinct_with_configured_slots():
    from helao.hub.proxy import _station_client

    async def run():
        clients = {}
        a = _station_client(clients, Target("a", 1), 2)
        b = _station_client(clients, Target("b", 1), 2)
        try:
            assert a is not b and a.max_clients == b.max_clients == 2
            assert _station_client(clients, Target("a", 1), 2) is a
        finally:
            a.close()
            b.close()

    asyncio.run(run())


def test_hung_station_does_not_starve_another(env):
    _, port = small_app(env)
    s = _raw_get(port, "/x/ORCH/hang")  # occupies station A's only slot
    try:
        _ok(env, port, "/y/ORCH/a")
    finally:
        s.close()


def test_client_disconnect_frees_station_slot(env):
    _, port = small_app(env)
    _raw_get(port, "/x/ORCH/hang").close()
    time.sleep(0.5)
    _ok(env, port, "/x/ORCH/a")


def test_abandoned_queued_request_never_holds_slot(env):
    _, port = small_app(env)
    s1 = _raw_get(port, "/x/ORCH/hang")  # holds A's slot
    _raw_get(port, "/x/ORCH/hang").close()  # queued behind it, then abandoned
    s1.close()  # slot released: the abandoned one must not take it
    time.sleep(0.5)
    _ok(env, port, "/x/ORCH/a")


def test_disconnect_during_connect_frees_slot(env):
    app, port = small_app(env)
    _raw_get(
        port, "/x/HOLE/a"
    ).close()  # TLS handshake to the black hole never completes
    time.sleep(0.5)
    (client,) = app.settings["_clients"].values()
    assert (
        not client.active
    )  # without abort the slot is held until connect_timeout (10 s)


def test_tornado_internals_guard():
    import inspect
    import logging

    import tornado
    from tornado.simple_httpclient import SimpleAsyncHTTPClient

    from helao.hub import proxy

    async def run():
        c = proxy._Client(force_instance=True)
        try:
            assert c._connection_class() is proxy._Conn
        finally:
            c.close()

    asyncio.run(run())
    assert "self._connection_class()(" in inspect.getsource(
        SimpleAsyncHTTPClient._handle_request
    )
    assert "_handle_exception" in inspect.getsource(proxy._Conn.abort)
    assert tornado.version_info[:2] == (
        6,
        6,
    ), "re-verify abort-on-disconnect on this tornado"


def test_tornado_version_warning(monkeypatch, caplog):
    import tornado

    from helao.hub import proxy

    monkeypatch.setattr(tornado, "version_info", (6, 7, 0, 0))
    with caplog.at_level("WARNING", logger="helao.hub"):
        proxy._check_tornado()
    assert "tornado" in caplog.text and "6.6" in caplog.text


def test_many_abandoned_queued_requests_do_not_recurse_or_leak(env):
    from helao.hub.proxy import _Client

    async def run():
        c = _Client(force_instance=True, max_clients=1)

        def req(port, holder, path="/x"):
            r = HTTPRequest(
                f"https://127.0.0.1:{port}{path}",
                ssl_options=env.ssl_ctx,
                connect_timeout=10,
                request_timeout=120,
            )
            r.conn_holder = holder
            return c.fetch(r, raise_error=False)

        try:
            first = {}
            f0 = asyncio.ensure_future(req(env.hole_port, first))  # holds the only slot
            queued = [
                asyncio.ensure_future(req(env.hole_port, {"closed": True}))
                for _ in range(400)
            ]
            await asyncio.sleep(0.5)
            first["conn"].abort()  # release: the abandoned chain now drains
            done = await asyncio.wait_for(
                asyncio.gather(f0, *queued, return_exceptions=True), 20
            )
            # every fetch resolved (none lost): non-HTTP errors surface as exceptions
            assert len(done) == 401 and all(isinstance(r, Exception) for r in done)
            assert not c.active and not c.queue
            ok = await asyncio.wait_for(req(env.up_port, {}), 5)
            assert ok.code == 200
        finally:
            c.close()

    asyncio.run(run())


HUB_COOKIES = (
    "jupyterhub-session-id=s; service-helao=2|1:0|10:1|8:dG9rZW4=|sig; "
    "__Host-service-helao=x; service-helao-oauth-state=y; _xsrf=z"
)


def test_hub_session_cookies_never_reach_upstream_http(env):
    got = echo(env, "/x/ORCH/a", headers={"Cookie": HUB_COOKIES})
    assert "cookie" not in got["headers"]


def test_hub_session_cookies_never_reach_upstream_ws(env):
    async def run():
        c = await _ws(env, "/x/ORCH/wshdr", {"Cookie": HUB_COOKIES})
        got = json.loads(await c.read_message())
        c.close()
        return got

    got = asyncio.run(run())
    assert (
        "x-user" in got and "cookie" not in got
    )  # x-user proves headers were relayed at all


# ---- final-review fixes ----


def raw(env, path, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", env.proxy_port, timeout=30)
    c.request("GET", f"{PREFIX}{path}", headers={"X-User": "alice", **(headers or {})})
    r = c.getresponse()
    body = r.read()
    return r, body


@pytest.mark.parametrize("server", ["UI", "ORCH", "BK"])
def test_upstream_cookie_and_sw_headers_dropped(env, server):
    r, _ = raw(env, f"/x/{server}/leak")
    assert r.status == 200
    names = {k.lower() for k, _ in r.getheaders()}
    assert not names & {"set-cookie", "service-worker-allowed", "clear-site-data"}


@pytest.mark.parametrize(
    "kind,loc",
    [
        ("abs", "/services/helao/x/ORCH/dir/?a=1"),
        ("bare", "/services/helao/x/ORCH"),
        ("path", "/services/helao/x/ORCH/dir/"),
        ("other", "https://example.org/dir/"),
        ("lookalike", None),  # host:port9 is a different authority: untouched
    ],
)
def test_upstream_location_rewritten_to_proxy_path(env, kind, loc):
    r, _ = raw(env, f"/x/ORCH/redir/{kind}")
    assert r.status == 307
    got = r.getheader("Location")
    if loc is None:
        assert got == f"https://127.0.0.1:{env.up_port}9/dir/"
    else:
        assert got == loc


def test_non_ui_routes_get_csp_sandbox_ui_keeps_upstream(env):
    r, _ = raw(env, "/x/ORCH/leak")
    assert r.getheader("Content-Security-Policy") == "sandbox"
    assert r.getheader("X-Content-Type-Options") == "nosniff"
    r, _ = raw(env, "/x/UI/leak")
    assert r.getheader("Content-Security-Policy") == "default-src *"
    assert r.getheader("X-Content-Type-Options") == "sniff-please"


def test_query_token_never_logged(env, caplog):
    with caplog.at_level("INFO"):
        assert call(env, "/x/NOPE/a?token=secretvalue&b=1")[0] == 404
        time.sleep(0.3)
    assert "secretvalue" not in caplog.text
    assert "/services/helao/x/NOPE/a" in caplog.text  # path and status are logged


def test_ws_client_gone_during_upstream_connect_closes_upstream(env):
    SlowWS.events.clear()
    s = socket.create_connection(("127.0.0.1", env.proxy_port))
    s.sendall(
        (
            f"GET {PREFIX}/x/ORCH/slowws HTTP/1.1\r\nHost: h\r\nX-User: alice\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n"
        ).encode()
    )
    time.sleep(0.5)  # proxy is now waiting for the upstream handshake
    s.close()
    for _ in range(80):
        if "closed" in SlowWS.events:
            break
        time.sleep(0.1)
    assert SlowWS.events == ["opened", "closed"]


@pytest.mark.parametrize("server", ["ROGUE", "BADSAN"])
def test_untrusted_station_cert_refused_502(env, server):
    Hit.hits.clear()
    status, body = call(env, f"/x/{server}/secret")
    assert status == 502 and server.encode() in body
    assert Hit.hits == []  # handshake failed: the request was never relayed


def test_ws_subprotocol_is_negotiated_end_to_end(env):
    """Browsers fail a websocket whose server does not echo a requested subprotocol;
    Reflex's client always requests one (its version)."""

    async def run():
        c = await websocket.websocket_connect(
            HTTPRequest(
                f"ws://127.0.0.1:{env.proxy_port}{PREFIX}/x/ORCH/wsproto",
                headers={"X-User": "alice"},
            ),
            subprotocols=["0.11.0", "other"],
        )
        assert c.selected_subprotocol == "0.11.0"  # proxy echoed it to the client
        assert await c.read_message() == "0.11.0"  # and the station was offered it
        c.close()
        plain = await _ws(
            env, "/x/ORCH/wsproto"
        )  # no subprotocol offered: none selected
        assert plain.selected_subprotocol is None
        assert await plain.read_message() == ""
        plain.close()

    asyncio.run(run())


UUID = "c447e378-e9e0-4d25-b5ea-8b614a69ea0f"


def test_strip_token_keeps_reflex_uuid_token_only_when_asked():
    from helao.hub.proxy import strip_token

    assert strip_token(f"token={UUID}&EIO=4", keep_uuid=True) == f"token={UUID}&EIO=4"
    assert strip_token(f"token={UUID}&EIO=4") == "EIO=4"
    hub = "0123456789abcdef0123456789abcdef"  # hub API token shape: never forwarded
    assert strip_token(f"token={hub}&EIO=4", keep_uuid=True) == "EIO=4"
    assert strip_token(f"token={UUID}x&a=1", keep_uuid=True) == "a=1"


def test_socketio_namespace_rewrite():
    from helao.hub.proxy import nsp_to_client, nsp_to_station

    m = "/services/helao/x/UI"
    assert nsp_to_station(f'40{m}/_event,{{"a":1}}', m) == '40/_event,{"a":1}'
    assert nsp_to_station(f'451-{m}/_event,["e"]', m) == '451-/_event,["e"]'
    assert nsp_to_station(f'42{m}/xy,["sub",1]', m) == '42/xy,["sub",1]'
    for untouched in [
        '0{"sid":"a"}',
        "2",
        "3",
        '42["no-nsp"]',
        "40/other,{}",
        f"40{m},{{}}",
        f"40{m}x/_event,{{}}",
    ]:
        assert nsp_to_station(untouched, m) == untouched
    assert (
        nsp_to_client('44/_event,"Unable to connect"', m)
        == f'44{m}/_event,"Unable to connect"'
    )
    assert nsp_to_client('452-/_event,["e"]', m) == f'452-{m}/_event,["e"]'
    for untouched in ['0{"sid":"a"}', "3", '42["no-nsp"]']:
        assert nsp_to_client(untouched, m) == untouched


def test_ui_ws_rewrites_socketio_namespace_and_keeps_reflex_token(env):
    async def run():
        c = await _ws(env, f"/x/UI/wsrec?token={UUID}&EIO=4")
        await c.write_message(f'40{PREFIX}/x/UI/_event,{{"a":1}}')
        assert (
            await c.read_message() == 'got:40/_event,{"a":1}'
        )  # station saw its own namespace
        assert (
            await c.read_message() == f'44{PREFIX}/x/UI/_event,"Unable to connect"'
        )  # re-prefixed
        c.close()
        o = await _ws(env, "/x/ORCH/wsrec")  # non-UI routes are relayed verbatim
        await o.write_message(f"40{PREFIX}/x/UI/_event,{{}}")
        assert await o.read_message() == f"got:40{PREFIX}/x/UI/_event,{{}}"
        assert await o.read_message() == '44/_event,"Unable to connect"'
        o.close()

    asyncio.run(run())
    st, body = call(env, f"/x/UI/q?token={UUID}&a=1")
    assert st == 200 and json.loads(body)["query"] == f"token={UUID}&a=1"
    st, body = call(env, f"/x/ORCH/q?token={UUID}&a=1")
    assert json.loads(body)["query"] == "a=1"


# ---- Bokeh servers (kind "bokeh") ----


def test_forward_headers_bokeh():
    out = forward_headers(
        {
            "Origin": "https://hub",
            "X-Helao-Proxy": "1",
            "Accept-Encoding": "gzip, br",
            "Accept": "x",
        },
        kind="bokeh",
        origin="https://h:1",
    )
    low = {k.lower(): v for k, v in out.items()}
    assert low["origin"] == "https://h:1"
    assert low["accept-encoding"] == "identity"
    assert "x-helao-proxy" not in low
    assert low["accept"] == "x"


def test_bokeh_route_rewrites_origin_without_marker(env):
    got = echo(
        env,
        "/x/BK/live_visualizer",
        headers={
            "Origin": "https://evil.example",
            "X-Helao-Proxy": "spoof",
            "Accept-Encoding": "gzip",
        },
    )
    assert got["headers"]["origin"] == f"https://127.0.0.1:{env.up_port}"
    assert "x-helao-proxy" not in got["headers"]
    assert got["headers"]["accept-encoding"] == "identity"


def test_bokeh_route_drops_uuid_token(env):
    uuid = "123e4567-e89b-12d3-a456-426614174000"
    assert echo(env, f"/x/BK/a?token={uuid}&b=1")["query"] == "b=1"


def test_bokeh_routes_get_nosniff_but_no_sandbox(env):
    r, _ = raw(env, "/x/BK/leak")
    assert r.getheader("Content-Security-Policy") is None
    assert r.getheader("X-Content-Type-Options") == "nosniff"


def test_ws_bokeh_subprotocol_list_reaches_station(env):
    async def run():
        c = await websocket.websocket_connect(
            HTTPRequest(
                f"ws://127.0.0.1:{env.proxy_port}{PREFIX}/x/BK/wsprotolist",
                headers={"X-User": "alice"},
            ),
            subprotocols=["bokeh", "tok-123"],
        )
        got = json.loads(await c.read_message())
        sel = c.selected_subprotocol
        c.close()
        return got, sel

    got, sel = asyncio.run(run())
    assert got == ["bokeh", "tok-123"]
    assert sel == "bokeh"


def test_rewrite_bokeh_html_fixture():
    out = rewrite_bokeh_html(FIXTURE, MOUNT)
    assert out.count(f'src="{MOUNT}/static/'.encode()) == 5
    assert b'"/static/' not in out
    assert (
        out.replace(f"{MOUNT}/static/".encode(), b"/static/") == FIXTURE
    )  # nothing else changed


def test_rewrite_bokeh_html_href_and_untouched_text():
    body = (
        b'<link href="/static/a.css"><a href="/other">x</a> text /static/ src=/static/y'
    )
    out = rewrite_bokeh_html(body, "/m")
    assert (
        out
        == b'<link href="/m/static/a.css"><a href="/other">x</a> text /static/ src=/static/y'
    )


@pytest.mark.parametrize("path", ["/x/BK/bkpage", "/x/BK/bkpage_upper"])
def test_bokeh_page_rewritten_through_proxy(env, path):
    r, body = raw(env, path)
    assert r.status == 200
    assert body.count(f'src="{MOUNT}/static/'.encode()) == 5
    assert int(r.getheader("Content-Length")) == len(body)
    assert r.getheader("Content-Security-Policy") is None


def test_bokeh_head_not_buffered(env):
    c = http.client.HTTPConnection("127.0.0.1", env.proxy_port, timeout=30)
    c.request("HEAD", f"{PREFIX}/x/BK/bkpage", headers={"X-User": "alice"})
    r = c.getresponse()
    r.read()
    assert r.status == 200


def test_bokeh_page_over_cap_is_502(env):
    r, body = raw(env, "/x/BK/bkbig")
    assert r.status == 502 and b"too large" in body
    assert b"/static/" not in body


def test_bokeh_compressed_page_is_502(env):
    r, body = raw(env, "/x/BK/bkgz")
    assert r.status == 502 and b"compressed" in body


def test_bokeh_non_html_streams_unchanged(env):
    r, body = raw(env, "/x/BK/bkjs")
    assert r.status == 200
    assert body == b"const t = '<script src=\"/static/x.js\">';"


def test_bokeh_page_cut_midway_is_502(env):
    r, body = raw(env, "/x/BK/bkcut")
    assert r.status == 502


def test_orch_html_not_rewritten(env):
    r, body = raw(env, "/x/ORCH/bkpage")
    assert body == FIXTURE
    assert r.getheader("Content-Security-Policy") == "sandbox"


def test_unknown_kind_fails_closed_with_sandbox(env):
    r, _ = raw(env, "/x/ODD/leak")
    assert r.getheader("Content-Security-Policy") == "sandbox"


def test_bokeh_endless_page_502_at_cap_without_waiting(env):
    t0 = time.monotonic()
    r, body = raw(env, "/x/BK/bkstream")
    assert r.status == 502 and b"too large" in body
    assert time.monotonic() - t0 < 15
