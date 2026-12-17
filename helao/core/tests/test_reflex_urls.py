"""Where each of a Reflex server's two ports is reached from, TLS on and off."""

import contextlib
import os
import pathlib
import re

import pytest

import reflex_base

import build_reflex_bundle as brb
import reflex_bundle as rb
from helao.helpers import tls
from helao.helpers.reflex_urls import (
    SAME_DOMAIN_HOSTS,
    api_url_for,
    backend_host,
    backend_port,
    deploy_url_for,
    hub_api_url,
    validate_hub_proxy,
    local_backend_url,
    tls_host_problem,
)


def test_tls_off_urls_are_unchanged():
    assert backend_port(5010) == 5011
    assert api_url_for("station5", 5010) == "http://station5:5011"
    assert api_url_for("station5", 5010, False) == "http://station5:5011"
    assert deploy_url_for("station5", 5010, False) == "http://station5:5010"
    assert local_backend_url("station5", 5010, False) == "http://station5:5011"
    assert backend_host("station5", False) == "station5"


def test_tls_on_backend_is_reached_through_the_frontend_origin():
    assert api_url_for("station5", 5010, True) == "https://station5:5010"
    assert deploy_url_for("station5", 5010, True) == "https://station5:5010"
    # Local processes skip the relay and talk plain HTTP to the loopback bind.
    assert local_backend_url("station5", 5010, True) == "http://127.0.0.1:5011"
    assert backend_host("station5", True) == "127.0.0.1"


def test_reflex_bundle_reexports_the_same_helpers():
    assert rb.api_url_for is api_url_for
    assert rb.backend_port is backend_port


def test_tls_mode_changes_the_bundle_stamp():
    """The export bakes api_url into env.json, so a mode switch must rebuild."""
    base = {field: "same" for field in rb.COMPARED_FIELDS}
    off = {**base, "api_url": rb.api_url_for("station5", 5010, False)}
    on = {**base, "api_url": rb.api_url_for("station5", 5010, True)}
    assert rb.stamp_mismatch(on, off).startswith("api_url")
    assert rb.stamp_mismatch(off, off) == ""


def test_same_domain_hosts_match_the_reflex_client():
    state_js = (
        pathlib.Path(reflex_base.__file__).parent
        / ".templates"
        / "web"
        / "utils"
        / "state.js"
    )
    # reflex 0.12 lists "[::]" (URL.hostname spelling), so match up to "];"
    match = re.search(
        r"SAME_DOMAIN_HOSTNAMES = \[(.*?)\];", state_js.read_text(encoding="utf-8")
    )
    assert match, (
        "reflex moved SAME_DOMAIN_HOSTNAMES; re-check how getBackendURL treats "
        "an https backend URL before trusting tls_host_problem"
    )
    hostnames = re.findall(r'"([^"]*)"', match.group(1))
    assert hostnames
    # every host the client rewrites must be refused; refusing more is harmless
    assert [h for h in hostnames if not tls_host_problem(h)] == []


def test_tls_refuses_hosts_whose_port_the_browser_drops():
    for host in SAME_DOMAIN_HOSTS:
        assert repr(host) in tls_host_problem(host)
    assert tls_host_problem("[::]")  # a bracketed IPv6 spelling of "::"
    assert tls_host_problem("127.0.0.1") == ""
    assert tls_host_problem("station5.lab") == ""


def test_tls_host_check_ignores_case_like_the_browser():
    for host in ("Localhost", "LOCALHOST"):
        assert repr(host) in tls_host_problem(host)


def test_hand_run_build_decides_tls_from_the_config_only(monkeypatch):
    """HELAO_TLS_* in the shell must not turn TLS on for a hand-run build."""
    for var in ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY"):
        monkeypatch.setenv(var, "/x")
    seen = {}

    def fake_enabled():
        seen["env"] = sorted(k for k in os.environ if k.startswith("HELAO_TLS_"))
        return False

    monkeypatch.setattr(tls, "tls_enabled", fake_enabled)
    monkeypatch.setattr(brb, "read_config", lambda arg: {"root": "/r"})
    monkeypatch.setattr(
        brb, "find_reflex_server", lambda cfg, key="": ("rx", "station5", 5010)
    )
    monkeypatch.setattr(brb, "import_module", lambda name: None)
    monkeypatch.setattr(brb, "node_modules_present", lambda root: True)
    monkeypatch.setattr(brb, "install_dir", lambda *a: "/nowhere")
    monkeypatch.setattr(brb, "build_lock", lambda root: contextlib.nullcontext())
    monkeypatch.setattr(brb, "_build_bundle", lambda **kw: kw["api_url"])
    for var in (
        "HELAO_REFLEX_CONFIG",
        "HELAO_REFLEX_SERVER_KEY",
        "HELAO_REFLEX_API_URL",
    ):
        monkeypatch.setenv(var, "")  # restored on teardown
    assert brb.build_bundle("cfg") == "http://station5:5011"
    assert seen["env"] == []


def test_hub_api_url():
    want = "https://hte-note-01.caltech.edu/services/helao/eche10/UI"
    base = "https://hte-note-01.caltech.edu/services/helao"
    assert hub_api_url(base, "eche10", "UI") == want
    assert hub_api_url(base + "/", "eche10", "UI") == want
    assert validate_hub_proxy("https://h:8443/services/helao") == (
        "https://h:8443/services/helao"
    )


@pytest.mark.parametrize(
    "bad",
    [
        "hte-note-01.caltech.edu",
        "http://hub/services/helao",
        "https://hub/jhub/services/helao",
        "https://hub",
        "https://hub/services",
        "https://hub/services/helao?x=1",
        "https://h/services/helao?",
        "https://h/services/helao#",
        "https://u:p@h/services/helao",
        "https://:8443/services/helao",
    ],
)
def test_hub_proxy_rejects_bad_values(bad):
    with pytest.raises(ValueError):
        hub_api_url(bad, "eche10", "UI")
