"""Tests for helao.hub.proxy hub auth, XSRF override, canonical host and entry point.

Hub-env only (needs jupyterhub); self-contained, no root conftest.
"""

import asyncio
import http.client
import logging
import os
import signal
import socket
import subprocess
import sys
import time

import pytest

pytest.importorskip("jupyterhub")

import yaml  # noqa: E402
from tornado import websocket  # noqa: E402
from tornado.httpclient import HTTPClientError, HTTPRequest  # noqa: E402
from tornado.web import create_signed_value  # noqa: E402
from jupyterhub.services.auth import HubAuth, HubOAuth  # noqa: E402

from helao.core.tests.test_hub_proxy import PREFIX, env  # noqa: E402,F401  (env: fixture)
from helao.helpers import helao_ca  # noqa: E402
from helao.hub.proxy import hub_get_user, make_app  # noqa: E402
from helao.hub.registry import Target  # noqa: E402

CANON = "hte-note-01.caltech.edu"
COOKIE: dict = {}
NOSCOPE_COOKIE: dict = {}
SCOPE = "access:services!service=helao"


async def _co(v):
    return v


@pytest.fixture(scope="module")
def hub(env):
    """A proxy app guarded by the real hub_get_user, with the hub API calls faked."""
    mp = pytest.MonkeyPatch()
    for k, v in {
        "JUPYTERHUB_API_TOKEN": "service-secret",
        "JUPYTERHUB_API_URL": "http://127.0.0.1:1/hub/api",
        "JUPYTERHUB_SERVICE_NAME": "helao",
        "JUPYTERHUB_SERVICE_PREFIX": PREFIX + "/",
        "JUPYTERHUB_CLIENT_ID": "service-helao",
        "JUPYTERHUB_BASE_URL": "/",
        "JUPYTERHUB_OAUTH_CALLBACK_URL": PREFIX + "/oauth_callback",
    }.items():
        mp.setenv(k, v)
    HubOAuth.clear_instance()

    def user_for_token(self, token, use_cache=True, session_id="", *, sync=True):
        scopes = {"t": [SCOPE], "cookie-token": [SCOPE], "noscope": ["read:users"], "cookie-noscope": []}
        model = {"name": "alice", "scopes": scopes[token]} if token in scopes else None
        return model if sync else _co(model)

    mp.setattr(HubAuth, "user_for_token", user_for_token)
    reg = {"x": {"UI": Target("127.0.0.1", env.up_port)}}
    app = make_app(reg, env.ssl_ctx, prefix=PREFIX, get_user=hub_get_user, canonical_host=CANON)
    env.apps.append(app)
    env.hub_port = env.serve(app)
    # real signed HubOAuth session cookies; only the hub API call is faked
    name = HubOAuth.instance().cookie_name
    for d, tok in ((COOKIE, "cookie-token"), (NOSCOPE_COOKIE, "cookie-noscope")):
        v = create_signed_value(app.settings["cookie_secret"], name, tok).decode()
        d["Cookie"] = f"{name}={v}; _xsrf=z; jupyterhub-session-id=s"
    yield env
    mp.undo()
    HubOAuth.clear_instance()


def req(hub, path="/x/UI/a?b=1", *, method="GET", headers=None, host=CANON, body=None):
    c = http.client.HTTPConnection("127.0.0.1", hub.hub_port, timeout=30)
    h = {"Host": host, **(headers or {})}
    c.request(method, PREFIX + path, body=body, headers=h)
    r = c.getresponse()
    out = r.status, dict(r.getheaders()), r.read()
    c.close()
    return out





def test_token_auth_accepts_valid_token(hub, caplog):
    with caplog.at_level(logging.INFO, logger="helao.hub"):
        status, _, _ = req(hub, headers={"Authorization": "token t"})
        time.sleep(0.2)
    assert status == 200
    assert any("alice" in r.getMessage() and "GET" in r.getMessage() for r in caplog.records)


def test_token_without_service_scope_403(hub):
    assert req(hub, headers={"Authorization": "token noscope"})[0] == 403


def test_cookie_without_service_scope_not_forwarded(hub):
    for accept in ("application/json", "text/html"):
        status, h, _ = req(hub, headers={**NOSCOPE_COOKIE, "Accept": accept})
        assert status == 403 and "Location" not in h


def test_bad_token_403(hub):
    assert req(hub, headers={"Authorization": "token nope"})[0] == 403


def test_browser_without_session_redirects_to_login(hub):
    status, h, _ = req(hub, headers={"Accept": "text/html"})
    assert status == 302
    assert "/hub/api/oauth2/authorize" in h["Location"]
    assert "state=" in h["Location"]


def test_api_without_auth_403(hub):
    assert req(hub, headers={"Accept": "application/json"})[0] == 403
    assert req(hub, headers={"Accept": "text/html"}, method="POST", body=b"x")[0] == 403


def test_same_origin_cors_get_with_cookie_passes(hub):
    h = {**COOKIE, "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors", "Accept": "*/*"}
    assert req(hub, headers=h)[0] == 200


def test_same_origin_post_with_cookie_without_xsrf_403(hub):
    h = {**COOKIE, "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors"}
    assert req(hub, method="POST", headers=h, body=b"x")[0] == 403
    assert req(hub, method="DELETE", headers=h)[0] == 403


def test_cross_site_get_with_cookie_rejected(hub):
    h = {**COOKIE, "Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "cors", "Accept": "*/*"}
    assert req(hub, headers=h)[0] == 403
    h["Sec-Fetch-Site"] = "same-site"
    assert req(hub, headers=h)[0] == 403


def test_origin_fallback_without_sec_fetch_site(hub):
    ok = {**COOKIE, "Sec-Fetch-Mode": "cors", "Accept": "*/*", "Origin": f"https://{CANON.upper()}"}
    assert req(hub, headers=ok)[0] == 200
    for origin in (f"http://{CANON}", "https://evil.example"):
        assert req(hub, headers={**ok, "Origin": origin})[0] == 403


def test_token_post_not_subject_to_xsrf(hub):
    h = {"Authorization": "token t", "Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "cors"}
    assert req(hub, method="POST", headers=h, body=b"x")[0] == 200


def test_non_canonical_host_redirects(hub):
    status, h, _ = req(hub, host="10.231.100.179")
    assert status == 301
    assert h["Location"] == f"https://{CANON}{PREFIX}/x/UI/a?b=1"


def _ws(hub, headers):
    h = {"Host": CANON, "Origin": f"https://{CANON}", "Sec-Fetch-Mode": "websocket", **headers}
    return websocket.websocket_connect(HTTPRequest(f"ws://127.0.0.1:{hub.hub_port}{PREFIX}/x/UI/ws", headers=h))


def test_ws_upgrade_with_real_session_cookie(hub):
    async def run():
        c = await _ws(hub, COOKIE)
        await c.write_message("hi")
        assert await c.read_message() == "hi"
        c.close()
        for h in (NOSCOPE_COOKIE, {}):
            with pytest.raises(HTTPClientError) as ei:
                await _ws(hub, h)
            assert ei.value.code == 403

    asyncio.run(run())


def test_main_serves_and_stops_on_sigterm(tmp_path):
    d = tmp_path
    helao_ca.init_ca(d)
    cert, key = helao_ca.issue_client(d, "proxy")
    (d / "x.yml").write_text(yaml.safe_dump({"tls": {}, "servers": {"UI": {"host": "h.example", "port": 1}}}))
    (d / "deployments.yml").write_text(
        yaml.safe_dump({"checkout": str(d), "deployments": {"x": "x.yml"}})
    )
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    e = {
        **os.environ,
        "JUPYTERHUB_API_TOKEN": "service-secret",
        "JUPYTERHUB_API_URL": "http://127.0.0.1:1/hub/api",
        "JUPYTERHUB_SERVICE_PREFIX": PREFIX + "/",
        "JUPYTERHUB_CLIENT_ID": "service-helao",
    }
    p = subprocess.Popen(
        [
            sys.executable, "-m", "helao.hub", "--registry", str(d / "deployments.yml"),
            "--ca", str(d / helao_ca.CA_CERT), "--cert", str(cert), "--key", str(key),
            "--port", str(port), "--canonical-host", CANON,
        ],
        env=e, cwd=os.getcwd(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )  # fmt: skip
    try:
        for _ in range(100):
            try:
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("GET", PREFIX + "/x/UI/", headers={"Host": "other.example"})
                assert c.getresponse().status == 301
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("GET", PREFIX + "/oauth_callback", headers={"Host": CANON})
                assert c.getresponse().status == 400  # callback route mounted
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                c.request("GET", PREFIX + "/x/UI/", headers={"Host": CANON, "Accept": "text/html"})
                r = c.getresponse()
                assert r.status == 302 and "/hub/api/oauth2/authorize" in r.getheader("Location")  # get_user wired
                break
            except OSError:
                time.sleep(0.2)
        else:
            pytest.fail("main did not start")
    finally:
        p.send_signal(signal.SIGTERM)
        out = p.communicate(timeout=20)[0]
    assert p.returncode == 0, out
