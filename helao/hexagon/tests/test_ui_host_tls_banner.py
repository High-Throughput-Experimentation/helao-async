"""The Bokeh UI host (plate aligner) logs the TLS banner once at startup."""

from helao.core.tests.tls_fixtures import free_port, make_pki, tls_env
from helao.helpers import helao_logging
from helao.helpers.tls import reset_tls_cache
from helao.hexagon.app.ui_host import BokehServerUiHost


def _doc(doc):
    from bokeh.models import Div

    doc.add_root(Div(text="banner"))


def test_aligner_host_logs_the_banner_once(tmp_path, monkeypatch):
    reset_tls_cache()
    tls_env(monkeypatch, make_pki(tmp_path))
    lines: list[str] = []

    class _Logger:
        def info(self, msg, *a, **kw):
            lines.append(msg)

    # conftest.py restores helao_logging.LOGGER after the test.
    monkeypatch.setattr(helao_logging, "LOGGER", _Logger())
    host = BokehServerUiHost()
    handle = host.start_document_host(
        {"/Aligner": _doc}, host="127.0.0.1", port=free_port()
    )
    host.stop(handle)
    reset_tls_cache()
    assert len([m for m in lines if "TLS: mTLS required" in m]) == 1, lines


def test_aligner_host_logs_nothing_with_tls_off(monkeypatch):
    for var in ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY"):
        monkeypatch.delenv(var, raising=False)
    reset_tls_cache()
    lines: list[str] = []

    class _Logger:
        def info(self, msg, *a, **kw):
            lines.append(msg)

    monkeypatch.setattr(helao_logging, "LOGGER", _Logger())
    host = BokehServerUiHost()
    handle = host.start_document_host(
        {"/Aligner": _doc}, host="127.0.0.1", port=free_port()
    )
    host.stop(handle)
    assert lines == []
