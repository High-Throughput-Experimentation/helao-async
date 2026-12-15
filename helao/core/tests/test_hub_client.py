"""Tests for the notebook-side JupyterHub proxy client."""

import httpx
import pytest

from helao.core.error import ErrorCodes
from helao.helpers import hub_client
from helao.ui.shared.operator import helao_operator


def _patch_client(monkeypatch, handler):
    real = httpx.Client

    def factory(*a, **kw):
        return real(*a, transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(hub_client.httpx, "Client", factory)


def test_hub_dispatcher_url_and_header(monkeypatch):
    seen = {}

    def handler(req):
        seen["req"] = req
        return httpx.Response(200, json={"ok": 1})

    _patch_client(monkeypatch, handler)
    resp, code = hub_client.hub_dispatcher(
        "https://h/services/helao/", "t", "eche10", "ORCH", "start", {"a": True}, {"b": 2}
    )
    req = seen["req"]
    assert str(req.url) == "https://h/services/helao/eche10/ORCH/start?a=true"
    assert req.headers["authorization"] == "token t"
    assert req.content == b'{"b":2}' or req.content == b'{"b": 2}'
    assert (resp, code) == ({"ok": 1}, ErrorCodes.none)


def test_hub_dispatcher_error_status(monkeypatch):
    _patch_client(monkeypatch, lambda r: httpx.Response(403, json={"msg": "no"}))
    assert hub_client.hub_dispatcher("https://h/s", "t", "d", "ORCH", "x") == (
        {"msg": "no"},
        ErrorCodes.http,
    )


def test_hub_dispatcher_undecodable(monkeypatch):
    _patch_client(monkeypatch, lambda r: httpx.Response(200, text="<html>"))
    assert hub_client.hub_dispatcher("https://h/s", "t", "d", "ORCH", "x") == (
        None,
        ErrorCodes.http,
    )


def test_hub_settings_unset_returns_none(monkeypatch):
    monkeypatch.delenv("HELAO_HUB_PROXY", raising=False)
    monkeypatch.setenv("JUPYTERHUB_API_TOKEN", "t")
    assert hub_client.hub_settings() is None


def test_hub_settings_missing_token_raises(monkeypatch):
    monkeypatch.setenv("HELAO_HUB_PROXY", "https://h/services/helao")
    monkeypatch.delenv("JUPYTERHUB_API_TOKEN", raising=False)
    with pytest.raises(RuntimeError):
        hub_client.hub_settings()


def test_hub_settings_set(monkeypatch):
    monkeypatch.setenv("HELAO_HUB_PROXY", "https://h/services/helao")
    monkeypatch.setenv("JUPYTERHUB_API_TOKEN", "t")
    assert hub_client.hub_settings() == ("https://h/services/helao", "t")


def _operator(monkeypatch, tmp_path):
    cfg = {
        "loaded_config_path": str(tmp_path / "eche10.py"),
        "servers": {"ORCH": {"host": "x", "port": 1}},
    }
    monkeypatch.setattr(helao_operator, "read_config", lambda *a, **k: cfg)
    return helao_operator.HelaoOperator("eche10")


def test_operator_uses_hub_when_set(monkeypatch, tmp_path):
    monkeypatch.setenv("HELAO_HUB_PROXY", "https://h/services/helao")
    monkeypatch.setenv("JUPYTERHUB_API_TOKEN", "tok-secret")
    calls = []
    monkeypatch.setattr(
        helao_operator,
        "hub_dispatcher",
        lambda *a, **k: calls.append(a) or ({"hub": 1}, ErrorCodes.none),
    )
    monkeypatch.setattr(
        helao_operator,
        "private_dispatcher",
        lambda *a, **k: pytest.fail("private_dispatcher called"),
    )
    op = _operator(monkeypatch, tmp_path)
    assert op.deployment == "eche10"
    assert "tok-secret" not in repr(vars(op))  # token is read per request, not kept
    assert op.request("start", {"p": 1}, {"j": 2}) == {"hub": 1}
    assert calls == [
        (
            "https://h/services/helao",
            "tok-secret",
            "eche10",
            "ORCH",
            "start",
            {"p": 1},
            {"j": 2},
        )
    ]


def test_operator_unchanged_when_unset(monkeypatch, tmp_path):
    monkeypatch.delenv("HELAO_HUB_PROXY", raising=False)
    monkeypatch.setattr(
        helao_operator,
        "hub_dispatcher",
        lambda *a, **k: pytest.fail("hub_dispatcher called"),
    )
    monkeypatch.setattr(
        helao_operator,
        "private_dispatcher",
        lambda *a, **k: ({"priv": 1}, ErrorCodes.none),
    )
    op = _operator(monkeypatch, tmp_path)
    assert op.hub_base is None
    assert op.request("start") == {"priv": 1}
