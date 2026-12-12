"""Hot-reload must not restart a Reflex server that is running runners (spec D4)."""

import launch


class Resp:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body or {}
        self.ok = status < 400

    def json(self):
        return self._body


ENTRY = {"host": "h", "port": 8100, "reflex": "reflex_app"}


def test_reflex_server_idle_only_when_no_runner_busy(monkeypatch):
    urls = []

    def get(url, timeout, **kw):
        urls.append(url)
        return Resp(200, {"busy": busy[0]})

    busy = [True]
    monkeypatch.setattr(launch.requests, "get", get)
    assert launch.server_is_idle("visualizer", ENTRY) is False
    busy[0] = False
    assert launch.server_is_idle("visualizer", ENTRY) is True
    assert urls == ["http://h:8101/runners_busy"] * 2  # backend is port + 1


def _raising(exc):
    def f(url, timeout, **kw):
        raise exc

    return f


def test_reflex_timeout_is_not_idle(monkeypatch):
    monkeypatch.setattr(
        launch.requests, "get", _raising(launch.requests.exceptions.ReadTimeout())
    )
    assert launch.server_is_idle("visualizer", ENTRY) is False


def test_reflex_refused_connection_is_idle(monkeypatch):
    monkeypatch.setattr(
        launch.requests, "get", _raising(launch.requests.exceptions.ConnectionError())
    )
    assert launch.server_is_idle("visualizer", ENTRY) is True


def test_reflex_non_2xx_is_idle(monkeypatch):
    for status in (404, 500):
        monkeypatch.setattr(
            launch.requests, "get", lambda url, timeout, s=status, **kw: Resp(s)
        )
        assert launch.server_is_idle("visualizer", ENTRY) is True


def test_bokeh_visualizer_is_still_always_idle():
    assert launch.server_is_idle("visualizer", {"host": "h", "port": 1}) is True


def test_reflex_unreadable_reply_is_not_idle(monkeypatch):
    class Bad(Resp):
        def json(self):
            raise ValueError("not json")

    monkeypatch.setattr(launch.requests, "get", lambda url, timeout, **kw: Bad(200))
    assert launch.server_is_idle("visualizer", ENTRY) is False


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

    assert 'server_is_idle(group, entry, tls="tls" in config)' in (
        inspect.getsource(launch)
    )


def test_busy_probe_ignores_env_proxies(monkeypatch):
    """A dead env proxy must not turn a busy backend into an idle one."""
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"busy": true}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            monkeypatch.setenv(k, "http://127.0.0.1:9")
            monkeypatch.setenv(k.lower(), "http://127.0.0.1:9")
        for k in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(k, raising=False)
        entry = {"host": "127.0.0.1", "port": srv.server_port - 1, "reflex": "x"}
        assert launch.server_is_idle("visualizer", entry) is False
    finally:
        srv.shutdown()
