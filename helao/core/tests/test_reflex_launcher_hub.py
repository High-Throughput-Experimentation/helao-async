"""Hub bundle selection by ``X-Helao-Proxy`` and its launch-time resolution."""

import contextlib

import pytest

import reflex_bundle
import reflex_launcher as rl

HUB = {"X-Helao-Proxy": "1"}
PROXY = "https://hub.example.org/services/helao"


@pytest.fixture
def front(tmp_path):
    from fastapi.testclient import TestClient

    local, hub = tmp_path / "local", tmp_path / "hub"
    for d, text in ((local, "LOCAL"), (hub, "HUB")):
        d.mkdir()
        (d / "index.html").write_text(text)

    def make(hub_dir=str(hub)):
        # a dead backend: a relayed route answers 502, a static one never does
        return TestClient(
            rl.frontend_app(str(local), "http://127.0.0.1:1", False, hub_dir)
        )

    return make


def test_header_selects_hub_bundle(front):
    client = front()
    assert client.get("/index.html", headers=HUB).text == "HUB"
    assert client.get("/index.html").text == "LOCAL"


def test_no_hub_bundle_503(front):
    client = front("")
    assert client.get("/index.html", headers=HUB).status_code == 503
    assert client.get("/index.html").text == "LOCAL"


def test_relays_shared(front):
    from helao.ui.reflex.xy_component import BUFFER_ROUTE_PREFIX

    for client in (front(), front("")):
        resp = client.get(f"{BUFFER_ROUTE_PREFIX}/p?v=1", headers=HUB)
        assert resp.status_code == 502 and "backend unreachable" in resp.text


class _Log:
    def __init__(self):
        self.lines = []

    def info(self, msg):
        self.lines.append(msg)

    warning = error = info


def _resolve(logger, hub_proxy=PROXY):
    return rl.resolve_hub_bundle("/repo", None, "conf", "UI", hub_proxy, "conf", logger)


@pytest.mark.parametrize(
    "failure",
    [
        SystemExit("npm run export failed (exit 1)"),  # build_bundle's real contract
        RuntimeError("npm exploded"),
        reflex_bundle.BuildLockBusy("lock held"),
    ],
    ids=["SystemExit", "RuntimeError", "BuildLockBusy"],
)
def test_hub_build_failure_does_not_exit(monkeypatch, failure):
    monkeypatch.setattr(
        reflex_bundle, "resolve_bundle", lambda *a, **k: reflex_bundle.BundleChoice("", None, "no bundle installed")
    )
    monkeypatch.setattr(reflex_bundle, "compute_stamp", lambda *a, **k: {})
    monkeypatch.setattr(rl, "may_build_at_launch", lambda repo: True)
    monkeypatch.setattr(reflex_bundle, "build_lock", lambda *a, **k: contextlib.nullcontext())

    def boom(**kw):
        assert kw["variant"] == "hub"
        assert kw["api_url"] == f"{PROXY}/conf/UI"
        raise failure

    monkeypatch.setattr(reflex_bundle, "build_bundle", boom)
    log = _Log()
    assert _resolve(log) == ""
    text = "\n".join(log.lines)
    assert "build_reflex_bundle.py conf --server UI --hub" in text


def test_unset_hub_proxy_no_change(monkeypatch):
    def fail(**kw):
        raise AssertionError("build_bundle must not run")

    monkeypatch.setattr(reflex_bundle, "build_bundle", fail)
    assert _resolve(_Log(), None) == ""
