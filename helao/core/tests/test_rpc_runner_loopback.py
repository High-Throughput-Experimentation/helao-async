"""Runners under TLS: plaintext RPC on 127.0.0.1 only (TLS phase 3)."""

import collections
import socket

import pytest
import zmq

from helao.core.error import ErrorCodes
from helao.core.models.machine import MachineModel
from helao.core.rpc import curve, derive_rpc_port
from helao.core.runners.micro_orch import MicroOrch
from helao.core.tests.test_rpc_curve_enroll import (
    _free_http_port,
    _reset_curve_state,
    _tls_off,
)
from helao.core.tests.tls_fixtures import (
    make_pki,
    serve_uvicorn,
    stop_uvicorn,
    tls_env,
)
from helao.core.tests.unit_test_micro_orch import _free_port
from helao.helpers.dispatcher import aclose_all_rpc_clients
from helao.helpers.premodels import Action
from helao.helpers.server_api import HelaoFastAPI
from helao.helpers.tls import uvicorn_kwargs
from helao.hexagon.tests.test_action_middleware import _host
from helao.ui.reflex.runner_registry import PushIngest

#: Only its presence matters to MicroOrch; the process TLS comes from tls_env.
TLS_BLOCK = {"ca": "ca.pem", "cert": "host.pem", "key": "host.key"}


@pytest.fixture(autouse=True)
def _fresh_curve_state():
    yield
    _reset_curve_state()


def _orch(root: str, host: str, tls: bool, servers: dict | None = None) -> MicroOrch:
    world_cfg: dict = {"root": root, "servers": servers or {}}
    if tls:
        world_cfg["tls"] = dict(TLS_BLOCK)
    orch = MicroOrch(
        server_key="micro",
        host=host,
        port=_free_port(),
        world_cfg=world_cfg,
        default_timeout=3.0,
    )
    orch.group_urls = []  # no /group feed in these tests
    return orch


def _no_enroll(monkeypatch) -> None:
    async def boom(*args):
        raise AssertionError("a runner client tried to enroll")

    monkeypatch.setattr(curve, "ensure_enrolled", boom)


class _FakeSock:
    def __init__(self):
        self.connected: list = []

    def connect(self, endpoint: str) -> None:
        self.connected.append(endpoint)


def test_loopback_connect_keeps_the_host_when_tls_off(monkeypatch):
    _tls_off(monkeypatch)
    sock = _FakeSock()
    curve.rpc_connect(sock, "10.1.2.3", 45999, loopback=True)  # type: ignore[arg-type]
    assert sock.connected == ["tcp://10.1.2.3:45999"]


def test_loopback_connect_is_plain_127_0_0_1_in_tls_mode(tmp_path, monkeypatch):
    """Never off-host: a non-loopback host is rewritten, not sent plaintext."""
    tls_env(monkeypatch, make_pki(tmp_path))
    sock = _FakeSock()
    curve.rpc_connect(sock, "10.1.2.3", 45999, loopback=True)  # type: ignore[arg-type]
    assert sock.connected == ["tcp://127.0.0.1:45999"]
    assert not hasattr(sock, "curve_serverkey")


def test_runner_keeps_its_host_when_tls_off(tmp_path):
    orch = _orch(str(tmp_path), "192.0.2.10", tls=False)
    assert orch.host == "192.0.2.10"


def test_is_runner_needs_a_non_config_key_and_a_loopback_host(tmp_path):
    host = _host()  # config has only "SIM"
    assert host._is_runner("micro", "127.0.0.1")
    assert host._is_runner("micro", "localhost")
    assert host._is_runner("micro", "::1")
    assert not host._is_runner("micro", "10.1.2.3")  # cross-config, LAN host
    assert not host._is_runner("micro", "not-an-ip.example")
    assert not host._is_runner("SIM", "127.0.0.1")  # a config server


@pytest.mark.asyncio
async def test_runner_rpc_binds_only_loopback_plaintext_in_tls_mode(
    tmp_path, monkeypatch
):
    tls_env(monkeypatch, make_pki(tmp_path))
    orch = _orch(str(tmp_path / "root"), "0.0.0.0", tls=True)
    await orch.start()
    try:
        assert orch.host == "127.0.0.1"
        rpc_port = derive_rpc_port(orch.port)
        assert orch.dispatcher._endpoint == f"tcp://127.0.0.1:{rpc_port}"
        assert orch.dispatcher.curve_public is None
        assert orch.dispatcher._socket is not None
        assert orch.dispatcher._socket.getsockopt(zmq.MECHANISM) == zmq.NULL
        assert orch.feed_config()["host"] == "127.0.0.1"
    finally:
        await orch.stop()


@pytest.mark.asyncio
async def test_status_push_to_a_runner_works_in_tls_mode(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    _no_enroll(monkeypatch)
    orch = _orch(str(tmp_path / "root"), "0.0.0.0", tls=True)
    await orch.start()
    host = _host()  # an ActionHost whose config has only "SIM"
    try:
        assert host._is_runner("micro", orch.host) and not host._is_runner(
            "SIM", orch.host
        )
        response, error_code = await host.send_statuspackage(
            client_servkey="micro", client_host=orch.host, client_port=orch.port
        )
        assert (response, error_code) == (True, ErrorCodes.none)
        assert "SIM" in orch.server_estop  # _on_update_status ran
    finally:
        await orch.stop()
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_status_push_to_a_runner_tls_off_is_unchanged(tmp_path, monkeypatch):
    _tls_off(monkeypatch)
    _no_enroll(monkeypatch)
    orch = _orch(str(tmp_path / "root"), "127.0.0.1", tls=False)
    await orch.start()
    host = _host()
    try:
        response, error_code = await host.send_statuspackage(
            client_servkey="micro", client_host=orch.host, client_port=orch.port
        )
        assert (response, error_code) == (True, ErrorCodes.none)
    finally:
        await orch.stop()
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_registry_fetch_from_a_runner_works_in_tls_mode(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    _no_enroll(monkeypatch)
    orch = _orch(str(tmp_path / "root"), "0.0.0.0", tls=True)
    await orch.start()
    ingest = PushIngest("inst-1")
    try:
        cfg = orch.feed_config()
        client = ingest.rpc(cfg["host"], cfg["rpc_port"])
        assert client.loopback
        got = await client.call("get_object", kind="action", uuid="not-a-uuid")
        assert got is None
    finally:
        await ingest.aclose()
        await orch.stop()


@pytest.mark.asyncio
async def test_attach_to_a_tls_server_enrolls_once(tmp_path, monkeypatch):
    """A runner still enrolls with the config servers it dispatches to.

    A failed enrollment is cached for ENROLL_RETRY_S, which blocks runner
    dispatch to that server for that long (documented on attach_to).
    """
    tls_env(monkeypatch, make_pki(tmp_path))
    port = _free_http_port()
    cfg = {
        "root": str(tmp_path / "root"),
        "servers": {"SRV": {"host": "127.0.0.1", "port": port, "group": "action"}},
    }
    app = HelaoFastAPI("SRV", helao_cfg=cfg)
    hits: collections.Counter = collections.Counter()

    @app.middleware("http")
    async def count(request, call_next):
        hits[request.url.path] += 1
        return await call_next(request)

    @app.post("/attach_client")
    async def attach_client(client_servkey: str, client_host: str, client_port: int):
        return True

    server, task = await serve_uvicorn(app, port, **uvicorn_kwargs())
    # The runner is another process: undo the server's startup enrollment of
    # this one (fresh, unadmitted client keypair; no cached server key).
    curve._CLIENT_KEYS = zmq.curve_keypair()
    curve.forget_server_key("127.0.0.1", derive_rpc_port(port))
    orch = _orch(str(tmp_path / "root"), "0.0.0.0", tls=True, servers=cfg["servers"])
    try:
        assert await orch.attach_to("SRV") is True
        assert hits[curve.ENROLL_PATH] == 1
    finally:
        for c in orch._clients.values():
            await c.close()
        await stop_uvicorn(server, task)
        await aclose_all_rpc_clients()


@pytest.mark.asyncio
async def test_attach_to_a_remote_server_is_refused_in_tls_mode(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    servers = {"REMOTE": {"host": "10.1.2.3", "port": 8002, "group": "action"}}
    orch = _orch(str(tmp_path / "root"), "0.0.0.0", tls=True, servers=servers)
    calls: list = []

    async def fake_call(*args, **kwargs):
        calls.append(args)

    monkeypatch.setattr(orch._client_for("REMOTE"), "call", fake_call)
    assert await orch.attach_to("REMOTE") is False
    assert calls == []
    assert "REMOTE" not in orch._attach_tried


@pytest.mark.asyncio
async def test_rpc_client_cache_shares_the_client_when_tls_off(tmp_path, monkeypatch):
    from helao.helpers.dispatcher import _get_rpc_client

    _tls_off(monkeypatch)
    try:
        assert await _get_rpc_client("h", 8002, True) is await _get_rpc_client(
            "h", 8002, False
        )
        tls_env(monkeypatch, make_pki(tmp_path))
        assert await _get_rpc_client("h", 8002, True) is not await _get_rpc_client(
            "h", 8002, False
        )
    finally:
        await aclose_all_rpc_clients()


def _fake_dns(monkeypatch, hostname: str, fqdn: str, table: dict) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: hostname)
    monkeypatch.setattr(socket, "getfqdn", lambda: fqdn)

    def getaddrinfo(name, port, *a, **k):
        if name.casefold() not in table:
            raise socket.gaierror("unknown")
        return [(None, None, None, "", (ip, 0)) for ip in table[name.casefold()]]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


def _tls_orch_for(tmp_path, host: str) -> MicroOrch:
    servers = {"SRV": {"host": host, "port": 8002, "group": "action"}}
    return _orch(str(tmp_path), "0.0.0.0", tls=True, servers=servers)


@pytest.mark.asyncio
async def test_fqdn_config_host_resolving_to_this_machine_is_local(
    tmp_path, monkeypatch
):
    _fake_dns(
        monkeypatch,
        "box",
        "box",  # getfqdn() returned the short name
        {"box": ["192.0.2.7"], "box.lab.example.edu": ["192.0.2.7"]},
    )
    orch = _tls_orch_for(tmp_path, "box.lab.example.edu")
    assert await orch._tls_remote("SRV") is False


@pytest.mark.asyncio
async def test_hostname_case_is_ignored(tmp_path, monkeypatch):
    # Nothing resolves, so only the casefolded name match can say "local".
    _fake_dns(monkeypatch, "BOX", "BOX", {})
    orch = _tls_orch_for(tmp_path, "Box")
    assert await orch._tls_remote("SRV") is False


@pytest.mark.asyncio
async def test_other_hosts_stay_non_local(tmp_path, monkeypatch):
    _fake_dns(monkeypatch, "box", "box", {"box": ["192.0.2.7"]})
    assert await _tls_orch_for(tmp_path, "10.1.2.3")._tls_remote("SRV") is True
    # an unresolvable name is non-local too
    assert await _tls_orch_for(tmp_path, "nope.example")._tls_remote("SRV") is True


@pytest.mark.asyncio
async def test_interface_address_config_host_is_local(tmp_path, monkeypatch):
    import psutil
    from types import SimpleNamespace

    # gethostname/getfqdn resolve to a different address than the config host
    _fake_dns(monkeypatch, "box", "box", {"box": ["192.0.2.7"]})
    nic = SimpleNamespace(family=socket.AF_INET, address="198.51.100.9")
    v6 = SimpleNamespace(family=socket.AF_INET6, address="fe80::1%eth0")
    monkeypatch.setattr(psutil, "net_if_addrs", lambda: {"eth1": [nic, v6]})
    assert await _tls_orch_for(tmp_path, "198.51.100.9")._tls_remote("SRV") is False
    assert await _tls_orch_for(tmp_path, "fe80::1")._tls_remote("SRV") is False
    assert await _tls_orch_for(tmp_path, "198.51.100.10")._tls_remote("SRV") is True


@pytest.mark.asyncio
async def test_dispatch_to_a_remote_server_raises_in_tls_mode(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    orch = _tls_orch_for(tmp_path, "10.1.2.3")
    calls: list = []

    async def fake_call(*args, **kwargs):
        calls.append(args)

    monkeypatch.setattr(orch._client_for("SRV"), "call", fake_call)
    act = Action(action_name="x", action_server=MachineModel(server_name="SRV"))
    with pytest.raises(RuntimeError, match="SRV is on another host"):
        await orch.dispatch_action(act)
    assert calls == []
