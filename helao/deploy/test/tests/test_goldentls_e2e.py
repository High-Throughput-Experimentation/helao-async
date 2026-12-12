"""goldentls end to end: launch with mutual TLS on the LAN address, probe every
implied port, and run one sequence through the orchestrator.

Opt-in: set HELAO_TLS_E2E=1. It launches a whole orchestration group (the
first run also builds the Reflex bundle) and takes minutes. Nothing else may
be running on goldentls's ports (8101-8102, 5102, 5110-5111, 8190, 18101-18102).

    source activate_helao.sh    # activate_helao.bat on Windows
    HELAO_TLS_E2E=1 python -m pytest helao/deploy/test/tests/test_goldentls_e2e.py -q

The test process acts as an off-host client: HELAO_TLS_* carry the operator
cert, while the group's own TLS comes from its config. The launcher is
deliberately started with HELAO_TLS_* pointing at a FOREIGN CA's certs:
launch.py strips them from every server, so the group must still serve the
config's certs.

Do not run under run_tests.py: its per-file timeout kills pytest before
teardown and can orphan the group; run it directly.
"""

import ipaddress
import os
import ssl
import tempfile
import time
from pathlib import Path

import httpx
import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("HELAO_TLS_E2E") != "1",
    reason=(
        "set HELAO_TLS_E2E=1 to launch the goldentls group "
        "(source activate_helao.sh first)"
    ),
)

from helao.core.error import ErrorCodes  # noqa: E402
from helao.deploy.test.tests import tls_group  # noqa: E402
from helao.helpers import dispatcher, tls  # noqa: E402
from helao.helpers.meta_io import meta_glob, read_meta  # noqa: E402
from helao.helpers.premodels import ExperimentPlanMaker, Sequence  # noqa: E402
from helao.helpers.time_utils import gen_uuid  # noqa: E402
from helao.helpers.yml_tools import yml_load  # noqa: E402

#: Fixed (not per-run) so the Reflex bundle built on the first run is reused.
ROOT = Path(tempfile.gettempdir()) / "helao-goldentls-e2e"
SEQUENCE_TIMEOUT_S = 300.0


@pytest.fixture(scope="module")
def group(tmp_path_factory):
    host = tls_group.lan_address()
    if ipaddress.ip_address(host).is_loopback:
        pytest.skip(f"no LAN address on this host (got {host})")
    tmp = tmp_path_factory.mktemp("goldentls")
    pki = tls_group.make_station_pki(tmp / "pki", [host])
    path = tls_group.write_config(tmp / "cfg", root=ROOT, host=host, pki=pki)
    cfg = yml_load(path)
    log = tmp / "launch.log"
    with pytest.MonkeyPatch.context() as mp:
        for var, k in zip(tls_group.TLS_ENV, ("ca", "client_cert", "client_key")):
            mp.setenv(var, str(pki[k]))
        tls.reset_tls_cache()
        foreign_env = {
            "HELAO_TLS_CA": str(pki["foreign_ca"]),
            "HELAO_TLS_CERT": str(pki["foreign_cert"]),
            "HELAO_TLS_KEY": str(pki["foreign_key"]),
        }
        proc = tls_group.launch_group(path, log, extra_env=foreign_env)
        try:
            tls_group.wait_ready(cfg, proc, log)
            yield {"cfg": cfg, "host": host, "pki": pki, "path": path, "tmp": tmp}
        finally:
            dispatcher.close_all_sync_rpc_clients()
            tls_group.stop_group(proc)
            tls.reset_tls_cache()


def test_no_lan_port_answers_without_a_lab_certificate(group):
    cfg, host, pki = group["cfg"], group["host"], group["pki"]
    results = {
        port: tls_group.probe_port(
            host, port, pki["ca"], pki["foreign_cert"], pki["foreign_key"]
        )
        for port in tls_group.implied_ports(cfg)
    }
    answered = {p: r for p, r in results.items() if r not in ("refused", "unbound")}
    assert not answered, answered
    # A group that never bound the LAN address passes the check above. Every
    # declared port, and every FastAPI server's RPC port, must be listening.
    servers = cfg["servers"].values()
    declared = [s["port"] for s in servers]
    declared += [s["port"] + 10000 for s in servers if "fast" in s]
    unbound = [p for p in declared if results[p] == "unbound"]
    assert not unbound, f"declared ports not bound on {host}: {unbound}"
    # Only undeclared ports may be unbound. The Reflex backend (port + 1) is the
    # phase-4 loopback-only listener, so it must not be on the LAN address.
    for key, server in cfg["servers"].items():
        if "reflex" in server:
            got = results[server["port"] + 1]
            assert got == "unbound", f"{key} Reflex backend on {host}: {got}"
    # The log collector is a ZMQ PULL socket: no probe client gets an answer
    # from it, so a bound one would read "refused". It and the plate aligner
    # (port + 1000, absent from goldentls) must not be bound on the LAN.
    for port in [cfg["log_port"]] + [s["port"] + 1000 for s in cfg["servers"].values()]:
        assert results[port] == "unbound", f"port {port} on {host}: {results[port]}"


def test_one_sequence_runs_to_completion(group):
    host = group["host"]
    port = group["cfg"]["servers"]["ORCH"]["port"]
    started = time.time()
    fallbacks = sum(dispatcher.HTTP_FALLBACKS.values())
    params = {"wait_time": 1.0, "data_duration": 2.0}
    epm = ExperimentPlanMaker()
    epm.add("SIM_websocket_data", params)
    seq = Sequence(
        sequence_name="SIM_websocket_data_seq",
        sequence_label="goldentls",
        sequence_params=params,
        planned_experiments=epm.planned_experiments,
        sequence_uuid=gen_uuid(),
        dummy=True,
        simulation=True,
    )
    _, err = dispatcher.private_dispatcher(
        "ORCH", host, port, "append_sequence", json_dict={"sequence": seq.as_dict()}
    )
    assert err == ErrorCodes.none, err
    _, err = dispatcher.private_dispatcher("ORCH", host, port, "start")
    assert err == ErrorCodes.none, err

    deadline = time.monotonic() + SEQUENCE_TIMEOUT_S
    while True:
        state, err = dispatcher.private_dispatcher("ORCH", host, port, "get_orch_state")
        last = (state or {}).get("last_sequence") or {}
        if (
            err == ErrorCodes.none
            and not state["active_sequence"]
            and str(last.get("sequence_uuid")) == str(seq.sequence_uuid)
        ):
            break
        assert time.monotonic() < deadline, f"ORCH state: {state}"
        time.sleep(2.0)
    assert "finished" in last["sequence_status"], last
    # This test's own RPC calls stayed on CURVE.
    assert sum(dispatcher.HTTP_FALLBACKS.values()) == fallbacks

    acquired = []
    for record in meta_glob(ROOT / "RUNS", "act", "**/*"):
        if record.stat().st_mtime < started:
            continue
        act = read_meta(record)
        if act.get("action_name") == "acquire_data":
            status = act.get("action_status")
            acquired.append([status] if isinstance(status, str) else status or [])
    assert len(acquired) == 2, acquired  # SIM_websocket_data acquires twice
    assert all("finished" in s for s in acquired), acquired


def _url(server: dict) -> tuple[str, str]:
    """(method, url) of a cheap request every server answers."""
    if "fast" in server:
        return "POST", tls.http_url(server["host"], server["port"], "/get_status")
    return "GET", tls.http_url(server["host"], server["port"], "/")


def test_servers_ignore_launcher_tls_env(group):
    """The launcher ran with HELAO_TLS_* naming a foreign CA's certs. Every
    server must still present the config's (lab CA) cert and accept a lab
    client cert, and none may present a cert the foreign CA would vouch for.

    Refusal of a foreign client cert is proven by probe_port's foreign-cert
    client; this test proves a client outside the lab CA cannot talk to the
    station. It must fail on certificate verification, not on a refused TCP
    connection."""
    pki = group["pki"]
    foreign = ssl.create_default_context(cafile=str(pki["foreign_ca"]))
    foreign.load_cert_chain(str(pki["foreign_cert"]), str(pki["foreign_key"]))
    with (
        httpx.Client(verify=tls.client_context() or True, timeout=10.0) as lab_client,
        httpx.Client(verify=foreign, timeout=10.0) as foreign_client,
    ):
        for key, server in group["cfg"]["servers"].items():
            method, url = _url(server)
            resp = lab_client.request(
                method, url, json={} if method == "POST" else None
            )
            assert resp.status_code < 500, f"{key}: {resp.status_code}"
            if method == "POST":
                assert resp.status_code == 200, f"{key}: {resp.status_code}"
            with pytest.raises(httpx.ConnectError) as exc:
                foreign_client.request(method, url)
            assert "CERTIFICATE_VERIFY_FAILED" in str(exc.value), f"{key}: {exc.value}"


def test_runner_rpc_is_loopback_only(group):
    """A runner in TLS mode serves plaintext RPC on 127.0.0.1 only: nothing it
    listens on may be reachable on the LAN address."""
    host, pki, tmp = group["host"], group["pki"], group["tmp"]
    log = tmp / "runner.log"
    runner = tls_group.start_runner(
        group["path"],
        "helao.deploy.test.runners.simulatews_runner",
        {"wait_time": 5.0, "data_duration": 5.0},
        log,
    )
    try:
        deadline = time.monotonic() + 60.0
        listening = []
        while not listening:
            assert runner.poll() is None, log.read_text(encoding="utf-8")
            assert time.monotonic() < deadline, "runner never listened"
            listening = tls_group.listening_addresses(runner.pid)
            time.sleep(0.5)
        not_loopback = [
            a for a in listening if not ipaddress.ip_address(a[0]).is_loopback
        ]
        assert not not_loopback, f"runner listens beyond loopback: {not_loopback}"
        for _, port in listening:
            result = tls_group.probe_port(
                host, port, pki["ca"], pki["foreign_cert"], pki["foreign_key"]
            )
            assert result == "unbound", f"runner port {port} on {host}: {result}"
        assert runner.wait(120) == 0, log.read_text(encoding="utf-8")
    finally:
        tls_group.stop_group(runner)
