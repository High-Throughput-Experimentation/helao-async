"""Bokeh through the hub proxy, end to end: a real Bokeh 3.10 server with mTLS
behind the proxy app (hub auth stubbed). Opt-in:

    HELAO_TLS_E2E=1 python -m pytest helao/deploy/test/tests/test_hub_bokeh_e2e.py -q
"""

import asyncio
import os
import re
import socket
import ssl

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("HELAO_TLS_E2E") != "1",
    reason="set HELAO_TLS_E2E=1 to run the hub Bokeh e2e",
)

from bokeh.models import Div  # noqa: E402
from bokeh.server.server import Server  # noqa: E402
from tornado import httpserver, websocket  # noqa: E402
from tornado.httpclient import AsyncHTTPClient, HTTPRequest  # noqa: E402

from helao.helpers import helao_ca  # noqa: E402
from helao.hub.proxy import make_app, upstream_ssl_context  # noqa: E402
from helao.hub.registry import Target  # noqa: E402
from helao.ui.shared.peer_identity import (  # noqa: E402
    HUB_CN,
    holder_label,
    peer_cn_from_cert,
)

PREFIX = "/services/helao"
SEEN: list = []


def _port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _app(doc):
    sock = doc.session_context.request.connection.stream.socket
    SEEN.append(peer_cn_from_cert(sock.getpeercert()))
    doc.add_root(Div(text="hub-e2e"))


def test_bokeh_page_static_and_ws_through_proxy(tmp_path):
    helao_ca.init_ca(tmp_path)
    ca = str(tmp_path / helao_ca.CA_CERT)
    srv_cert, srv_key = helao_ca.issue_server(tmp_path, "station", ["127.0.0.1"])
    cli_cert, cli_key = helao_ca.issue_client(tmp_path, HUB_CN)
    st_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    st_ctx.load_cert_chain(str(srv_cert), str(srv_key))
    st_ctx.load_verify_locations(ca)
    st_ctx.verify_mode = ssl.CERT_REQUIRED
    bk_port, px_port = _port(), _port()
    base = f"http://127.0.0.1:{px_port}{PREFIX}/e2e/VIS"

    async def run():
        bk = Server(
            {"/live_visualizer": _app},
            port=bk_port,
            address="127.0.0.1",
            allow_websocket_origin=[f"127.0.0.1:{bk_port}"],
            http_server_kwargs={"ssl_options": st_ctx},
        )
        bk.start()
        proxy = make_app(
            {"e2e": {"VIS": Target("127.0.0.1", bk_port, "bokeh")}},
            upstream_ssl_context(ca, str(cli_cert), str(cli_key)),
            prefix=PREFIX,
            get_user=lambda h: "e2e",
        )
        hs = httpserver.HTTPServer(proxy)
        hs.listen(px_port, "127.0.0.1")
        client = AsyncHTTPClient(force_instance=True)
        try:
            page = await client.fetch(f"{base}/live_visualizer")
            html = page.body.decode()
            srcs = re.findall(r'src="([^"]+)"', html)
            assert len(srcs) == 5
            assert all(s.startswith(f"{PREFIX}/e2e/VIS/static/") for s in srcs)
            for s in srcs:
                js = await client.fetch(f"http://127.0.0.1:{px_port}{s}")
                assert js.code == 200
            m = re.search(r'"token":\s*"([^"]+)"', html)
            assert m, "no session token in the Bokeh page"
            token = m.group(1)
            ws = await websocket.websocket_connect(
                HTTPRequest(
                    f"ws://127.0.0.1:{px_port}{PREFIX}/e2e/VIS/live_visualizer/ws"
                ),
                subprotocols=["bokeh", token],
            )
            first = await asyncio.wait_for(ws.read_message(), 10)
            ws.close()
            return first
        finally:
            client.close()
            hs.stop()
            bk.stop()

    first = asyncio.run(run())
    assert isinstance(first, str), first
    assert '"msgtype":"ACK"' in first.replace(" ", "")
    assert SEEN and SEEN[0] == HUB_CN
    assert holder_label(SEEN[0], "station", HUB_CN) == "remote (hub)"
