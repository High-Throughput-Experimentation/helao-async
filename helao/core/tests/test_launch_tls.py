"""launch.py: HELAO_TLS_* is stripped before anything; a bad tls: block aborts;
TLS shows in the banner.

Spec: docs/superpowers/specs/2026-12-11-tls-encryption-design.md, "Launch checks".
Servers take TLS only from the config's checked tls: block; the env vars are
for off-host clients and Jupyter kernels sharing the env.
"""

import asyncio
import pathlib
import subprocess
import sys

import pytest

import launch
from fastapi import FastAPI

from helao.core.tests.tls_fixtures import (
    free_port,
    make_pki,
    serve_uvicorn,
    stop_uvicorn,
)
from helao.helpers import config_loader, tls

ENV = ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY")


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for var in ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(config_loader, "CONFIG", None)
    tls.reset_tls_cache()
    yield
    tls.reset_tls_cache()


def _cfg(pki, **tls_over):
    block = {
        "ca": str(pki["ca"]),
        "cert": str(pki["server_cert"]),
        "key": str(pki["server_key"]),
    }
    block.update(tls_over)
    return {
        "root": str(pki["dir"]),
        "tls": block,
        "servers": {"a": {"host": "127.0.0.1", "port": 8001, "group": "action"}},
    }


def _child_tls_vars() -> str:
    """The HELAO_TLS_* names a child of this process sees. launch.py's children
    inherit os.environ, directly or through ConsoleMux.child_env."""
    code = (
        "import os; print(sorted(k for k in os.environ if k.startswith('HELAO_TLS_')))"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return done.stdout.strip()


def test_strip_removes_every_tls_var_from_children(monkeypatch):
    for var in (*ENV, "HELAO_TLS_EXTRA"):
        monkeypatch.setenv(var, "/x")
    assert _child_tls_vars() != "[]"
    assert launch.strip_tls_env() == sorted([*ENV, "HELAO_TLS_EXTRA"])
    assert _child_tls_vars() == "[]"


def test_strip_with_nothing_set():
    assert launch.strip_tls_env() == []


def test_env_and_config_block_settings_come_from_config(tmp_path, monkeypatch):
    pki = make_pki(tmp_path)
    monkeypatch.setenv("HELAO_TLS_CA", str(pki["ca"]))
    monkeypatch.setenv("HELAO_TLS_CERT", str(pki["foreign_client_cert"]))
    monkeypatch.setenv("HELAO_TLS_KEY", str(pki["foreign_client_key"]))
    launch.strip_tls_env()
    monkeypatch.setattr(config_loader, "CONFIG", _cfg(pki))
    assert tls.tls_settings() == tls.TlsSettings(
        pki["ca"], pki["server_cert"], pki["server_key"]
    )


def test_env_without_config_block_leaves_servers_off(tmp_path, monkeypatch):
    pki = make_pki(tmp_path)
    monkeypatch.setenv("HELAO_TLS_CA", str(pki["ca"]))
    monkeypatch.setenv("HELAO_TLS_CERT", str(pki["server_cert"]))
    monkeypatch.setenv("HELAO_TLS_KEY", str(pki["server_key"]))
    launch.strip_tls_env()
    monkeypatch.setattr(config_loader, "CONFIG", {"root": "/r", "servers": {}})
    assert tls.tls_settings() is None


def test_partial_env_is_stripped_not_fatal(monkeypatch):
    monkeypatch.setenv("HELAO_TLS_CA", "/x")
    assert launch.strip_tls_env() == ["HELAO_TLS_CA"]
    monkeypatch.setattr(config_loader, "CONFIG", {"root": "/r", "servers": {}})
    assert tls.tls_settings() is None


def test_no_tls_block_does_not_abort():
    assert launch.abort_on_tls_errors({"root": "/r", "servers": {}}) is None


def test_good_tls_block_does_not_abort(tmp_path):
    assert launch.abort_on_tls_errors(_cfg(make_pki(tmp_path))) is None


def test_libzmq_without_curve_is_a_launch_error(tmp_path, monkeypatch):
    import zmq

    monkeypatch.setattr(zmq, "has", lambda cap: False)
    errors = tls.check_launch(_cfg(make_pki(tmp_path)))
    assert any("CURVE" in e for e in errors)


def test_bad_tls_block_exits_1_naming_the_file(tmp_path, capsys):
    pki = make_pki(tmp_path)
    gone = pki["dir"] / "gone.key"
    with pytest.raises(SystemExit) as exc:
        launch.abort_on_tls_errors(_cfg(pki, key=str(gone)))
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "TLS launch check failed" in out and str(gone) in out


def test_reflex_server_on_a_same_domain_host_is_a_launch_error(tmp_path):
    cfg = _cfg(make_pki(tmp_path))
    cfg["servers"]["ui"] = {"host": "localhost", "port": 5010, "reflex": "x"}
    errors = tls.check_launch(cfg)
    assert any("'localhost'" in e and "Reflex" in e for e in errors)
    cfg["servers"]["ui"]["host"] = "127.0.0.1"
    assert not any("Reflex" in e for e in tls.check_launch(cfg))


def test_broken_cert_does_not_hide_the_reflex_host_problem(tmp_path):
    pki = make_pki(tmp_path)
    cfg = _cfg(pki, cert=str(pki["dir"] / "gone.pem"))
    cfg["servers"]["ui"] = {"host": "localhost", "port": 5010, "reflex": "x"}
    errors = tls.check_launch(cfg)
    assert any("gone.pem" in e for e in errors)
    assert any("'localhost'" in e and "Reflex" in e for e in errors)


def test_malformed_servers_block_is_not_a_crash(tmp_path):
    pki = make_pki(tmp_path)
    for bad in (["x"], "x", None):
        cfg = _cfg(pki)
        cfg["servers"] = bad
        assert isinstance(tls.check_launch(cfg), list)


def test_banner_off_prints_nothing(capsys):
    launch.print_tls_banner({"root": "/r", "servers": {}})
    assert capsys.readouterr().out == ""


def test_banner_on_shows_the_tag(tmp_path, capsys):
    launch.print_tls_banner(_cfg(make_pki(tmp_path)))
    out = capsys.readouterr().out
    assert "TLS: mTLS required on every server" in out
    assert "WARNING" not in out


def test_banner_shows_the_expiry_warning(tmp_path, monkeypatch, capsys):
    msg = "tls cert /p/h.pem expires on 2027-01-01, within 30 days"
    monkeypatch.setattr(tls, "expiry_warning", lambda cfg: msg)
    launch.print_tls_banner(_cfg(make_pki(tmp_path)))
    assert f"WARNING: {msg}" in capsys.readouterr().out


def test_banner_returns_the_warning_for_main_to_log(tmp_path, monkeypatch):
    """main() logs it through LAUNCH_LOGGER.warning once the logger exists."""
    msg = "tls cert /p/h.pem expires on 2027-01-01, within 30 days"
    monkeypatch.setattr(tls, "expiry_warning", lambda cfg: msg)
    assert launch.print_tls_banner(_cfg(make_pki(tmp_path))) == msg
    assert launch.print_tls_banner({"root": "/r", "servers": {}}) is None


def test_main_logs_the_warning_after_the_logger_is_made():
    """The banner prints before LAUNCH_LOGGER exists, so main logs it later."""
    src = pathlib.Path(launch.__file__).read_text(encoding="utf-8")
    body = src[src.index("def main():") :]
    assert body.index("LAUNCH_LOGGER = logging.make_logger") < body.index(
        "LAUNCH_LOGGER.warning(tls_warning)"
    )


def test_strip_tls_env_runs_before_config_and_launcher():
    body = pathlib.Path(launch.__file__).read_text(encoding="utf-8")
    body = body[body.index("def main():") :]
    assert body.index("strip_tls_env()") < body.index("read_config(confArg)")
    assert body.index("strip_tls_env()") < body.index("launcher(")


def test_present_empty_tls_aborts_the_launch():
    with pytest.raises(SystemExit):
        launch.abort_on_tls_errors({"root": "/r", "tls": None})


def test_main_installs_the_config_after_the_tls_check():
    body = pathlib.Path(launch.__file__).read_text(encoding="utf-8")
    body = body[body.index("def main():") :]
    assert body.index("abort_on_tls_errors(config)") < body.index(
        "install_global_config(config)"
    )


def test_main_installs_the_config_after_the_unit_test_gate():
    body = pathlib.Path(launch.__file__).read_text(encoding="utf-8")
    body = body[body.index("def main():") :]
    assert body.index("run_all_unit_tests()") < body.index(
        "install_global_config(config)"
    )


def _app() -> FastAPI:
    app = FastAPI()

    @app.post("/get_status")
    async def get_status():
        return {"endpoints": {}}

    @app.post("/hotreload_busy")
    async def hotreload_busy():
        return {"busy": False}

    return app


@pytest.mark.asyncio
@pytest.mark.parametrize("tls_on", [False, True])
async def test_ready_and_idle_probes_reach_the_station(tls_on, tmp_path, monkeypatch):
    """TLS reaches control calls only via CONFIG (launch strips the env)."""
    if tls_on:
        monkeypatch.setattr(config_loader, "CONFIG", _cfg(make_pki(tmp_path)))
        tls.reset_tls_cache()
    port = free_port()
    server, task = await serve_uvicorn(_app(), port, **tls.uvicorn_kwargs())
    entry = {"host": "127.0.0.1", "port": port, "fast": "sim_server"}
    try:
        ready = await asyncio.to_thread(
            launch.wait_for_server_ready, "127.0.0.1", port, 10.0
        )
        idle = await asyncio.to_thread(launch.server_is_idle, "action", entry)
    finally:
        await stop_uvicorn(server, task)
    assert ready is True
    assert idle is True
