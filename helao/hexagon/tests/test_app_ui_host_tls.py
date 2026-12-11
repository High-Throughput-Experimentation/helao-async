"""mTLS on Bokeh servers (TLS spec sections 2 and 6).

BokehServerUiHost hosts the plate aligner; bokeh_launcher builds visualizers
with the same bokeh_tls_kwargs(). Three clients: no certificate, a foreign-CA
certificate, a good certificate.
"""

import ssl

import pytest
from tornado.httpclient import AsyncHTTPClient, HTTPClientError

from helao.core.tests.tls_fixtures import free_port, make_pki, tls_env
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
    port = free_port()
    handle = host.start_document_host({"/Aligner": _doc}, host="127.0.0.1", port=port)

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
