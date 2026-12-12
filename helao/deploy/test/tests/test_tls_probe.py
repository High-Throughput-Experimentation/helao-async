"""tls_group: the probe tells a locked port from an open one, and the config
copy it writes launches from outside the tree.

These run in every sweep. They start only in-process listeners on 127.0.0.1
and never launch a group; test_goldentls_e2e.py does that, opt-in.
"""

import http.server
import ipaddress
import logging
import socket
import ssl
import subprocess
import sys
import threading

import psutil
import pytest
import zmq

from helao.core.tests.tls_fixtures import make_pki, tls_env
from helao.deploy.test.tests import tls_group
from helao.deploy.test.tests.tls_group import make_station_pki
from helao.helpers import tls
from helao.helpers.config_loader import read_validated_config
from helao.helpers.launcher_bootstrap import app_module_path, resolve_app_deployment


class _Ok(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


def _serve(ctx=None, host="127.0.0.1"):
    """A threaded HTTP server on ``host``, TLS-wrapped when ``ctx`` is given."""
    srv = http.server.ThreadingHTTPServer((host, 0), _Ok)
    if ctx is not None:
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture
def pki(tmp_path, monkeypatch):
    p = make_pki(tmp_path)
    tls_env(monkeypatch, p)
    yield p
    tls.reset_tls_cache()


def _probe(port, pki):
    return tls_group.probe_port(
        "127.0.0.1",
        port,
        pki["ca"],
        pki["foreign_client_cert"],
        pki["foreign_client_key"],
    )


def test_mtls_server_is_refused(pki):
    srv = _serve(tls.server_context())
    try:
        assert _probe(srv.server_address[1], pki) == "refused"
    finally:
        srv.shutdown()


def test_plaintext_server_is_reported(pki):
    srv = _serve()
    try:
        result = _probe(srv.server_address[1], pki)
    finally:
        srv.shutdown()
    assert result.startswith("answered"), result
    assert "plaintext HTTP" in result


@pytest.mark.parametrize("mode", [ssl.CERT_NONE, ssl.CERT_OPTIONAL])
def test_tls_without_client_cert_requirement_is_reported(pki, mode):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.verify_mode = mode
    if mode == ssl.CERT_OPTIONAL:
        ctx.load_verify_locations(str(pki["ca"]))
    ctx.load_cert_chain(str(pki["server_cert"]), str(pki["server_key"]))
    srv = _serve(ctx)
    try:
        result = _probe(srv.server_address[1], pki)
    finally:
        srv.shutdown()
    assert "TLS without client cert" in result, result
    assert "plaintext HTTP" not in result


def test_plain_zmq_rpc_is_reported(pki):
    router = zmq.Context.instance().socket(zmq.ROUTER)
    router.setsockopt(zmq.LINGER, 0)
    port = router.bind_to_random_port("tcp://127.0.0.1")

    def answer():
        # The HTTP and TLS probes' bytes reach this port first and libzmq reads
        # them as ZMTP/1.0 messages; answer only a real RPC request.
        while router.poll(15000):
            frames = router.recv_multipart()
            if len(frames) == 3 and frames[2].startswith(b"\x82\xa2id"):
                router.send_multipart([frames[0], frames[1], b"x"])
                return

    worker = threading.Thread(target=answer, daemon=True)
    worker.start()
    try:
        result = _probe(port, pki)
    finally:
        worker.join(20)
        router.close(linger=0)
    assert "plain ZMQ RPC" in result, result


def test_unbound_port_is_unbound(pki):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert _probe(port, pki) == "unbound"


def test_config_copy_resolves_out_of_tree(tmp_path, pki):
    station = {"ca": pki["ca"], "cert": pki["server_cert"], "key": pki["server_key"]}
    path = tls_group.write_config(
        tmp_path / "cfg", root=tmp_path / "root", host="127.0.0.1", pki=station
    )
    cfg, _ = read_validated_config(str(path))
    assert cfg["tls"] == {k: str(v) for k, v in station.items()}
    assert cfg["root"] == str(tmp_path / "root")
    log = logging.getLogger("test_tls_probe")
    checked = 0
    for server in cfg["servers"].values():
        for code in ("fast", "bokeh"):
            if code in server:
                deployment = resolve_app_deployment(
                    server, server[code], str(path), log
                )
                app_module_path(deployment, server[code])  # raises if absent
                checked += 1
    assert checked == 3  # ORCH, SIM, LIVE


def test_tls_off_copy_drops_the_block_and_unwanted_servers(tmp_path):
    path = tls_group.write_config(
        tmp_path,
        root=tmp_path / "root",
        host="127.0.0.1",
        pki=None,
        servers=("ORCH", "SIM"),
    )
    cfg, _ = read_validated_config(str(path))
    assert "tls" not in cfg
    assert set(cfg["servers"]) == {"ORCH", "SIM"}


def test_implied_ports_cover_every_offset():
    cfg = {"log_port": 8190, "servers": {"A": {"port": 8101}, "B": {"port": 5110}}}
    assert tls_group.implied_ports(cfg) == sorted(
        {8190, 8101, 8102, 9101, 18101, 5110, 5111, 6110, 15110}
    )


def test_launch_group_refuses_when_a_group_port_is_bound(tmp_path, monkeypatch):
    def no_popen(*a, **k):
        raise AssertionError("Popen called")

    monkeypatch.setattr(subprocess, "Popen", no_popen)
    for _ in range(50):  # port + 10000 must stay a valid port
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        if port < 50000:
            break
        s.close()
    s.listen()
    try:
        path = tmp_path / "g.yml"
        path.write_text(
            tls_group.yml_dumps(
                {
                    "log_port": 1,
                    "servers": {"A": {"host": "127.0.0.1", "port": port - 1}},
                }
            ),
            encoding="utf-8",
        )  # port - 1 implies port as the Reflex-style +1 listener
        with pytest.raises(RuntimeError, match=f"port {port} already bound"):
            tls_group.launch_group(path, tmp_path / "log")
    finally:
        s.close()


def test_child_env_strips_tls_and_applies_extra(monkeypatch):
    for var in tls_group.TLS_ENV:
        monkeypatch.setenv(var, "/test/client/cert")
    env = tls_group.child_env({"HELAO_TLS_CA": "/deliberate"})
    assert env["HELAO_TLS_CA"] == "/deliberate"
    assert "HELAO_TLS_CERT" not in env and "HELAO_TLS_KEY" not in env
    assert env["PYTHONPATH"] == str(tls_group.REPO)


def test_lan_address_skips_debian_loopback_alias(monkeypatch):
    monkeypatch.setattr(socket, "gethostbyname", lambda name: "127.0.1.1")
    try:  # the address the default route would give, asked independently
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            routed = s.getsockname()[0]
    except OSError:
        routed = "127.0.1.1"
    if ipaddress.ip_address(routed).is_loopback:
        pytest.skip("this host has no default route to read an address from")
    addr = tls_group.lan_address()
    assert addr == routed
    assert not ipaddress.ip_address(addr).is_loopback


def test_server_cert_not_covering_host_is_not_refused(tmp_path, pki):
    """A cert lacking the probed host must not read as a locked port.

    issue_server always adds 127.0.0.1, so the server listens on 127.0.0.2.
    """
    other = make_station_pki(tmp_path / "other", ["not-this-host.invalid"])
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(other["cert"]), str(other["key"]))
    srv = _serve(ctx, "127.0.0.2")
    try:
        result = tls_group.probe_port(
            "127.0.0.2",
            srv.server_address[1],
            other["ca"],
            other["foreign_cert"],
            other["foreign_key"],
        )
    finally:
        srv.shutdown()
    assert result.startswith("bad-server-cert"), result


def test_stop_group_kills_surviving_children():
    code = (
        "import subprocess,sys,time;"
        "c=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
        "print(c.pid,flush=True);time.sleep(60)"
    )
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
    assert proc.stdout is not None
    child = psutil.Process(int(proc.stdout.readline()))
    tls_group.stop_group(proc, timeout_s=10)
    assert not child.is_running() or child.status() == psutil.STATUS_ZOMBIE


def test_lan_address_survives_unresolvable_hostname(monkeypatch):
    def boom(name):
        raise socket.gaierror("no")

    monkeypatch.setattr(socket, "gethostbyname", boom)
    assert tls_group.lan_address()
