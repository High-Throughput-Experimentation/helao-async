"""Launch, probe and stop the goldentls group (TLS end-to-end helpers).

Not a test module: ``test_goldentls_e2e.py`` and ``tls_latency_gate.py``
import it. It writes a copy of ``configs/goldentls.yml`` with absolute TLS
paths and a chosen host, launches it by full path through ``launch.py``, and
stops it with SIGTERM, which runs the launcher's normal teardown (CTRL-x).
"""

from __future__ import annotations

import ipaddress
import json
import os
import signal
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

import httpx
import msgspec
import psutil
import zmq

from helao.core.rpc.zmq_rpc import RPCRequest
from helao.helpers import helao_ca, tls
from helao.helpers.yml_tools import yml_dumps, yml_load

REPO = Path(__file__).resolve().parents[4]
GOLDENTLS = REPO / "helao" / "deploy" / "test" / "configs" / "goldentls.yml"
TLS_ENV = ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY")
HTTP_GET = b"GET / HTTP/1.1\r\nHost: probe\r\nConnection: close\r\n\r\n"
PROBE_TIMEOUT_S = 3.0


def lan_address() -> str:
    """This host's LAN address: the hostname's, else the default route's.

    Debian-style ``/etc/hosts`` maps the hostname to 127.0.1.1, which would
    turn every LAN probe into a loopback probe. A UDP ``connect`` sends no
    packet; it only asks the kernel which source address the default route
    uses. Returns a loopback address only when there is no route at all.
    """
    try:
        addr = socket.gethostbyname(socket.gethostname())
    except OSError:
        addr = "127.0.0.1"
    if not ipaddress.ip_address(addr).is_loopback:
        return addr
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # TEST-NET-1: never routed anywhere
            return s.getsockname()[0]
    except OSError:
        return addr


def make_station_pki(pki_dir: Path, hosts: list[str]) -> dict:
    """A throwaway lab CA with one station cert, one operator cert, and a
    client cert from a second, foreign CA."""
    pki_dir.mkdir(parents=True, exist_ok=True)
    helao_ca.init_ca(pki_dir)
    cert, key = helao_ca.issue_server(pki_dir, "station", hosts)
    client_cert, client_key = helao_ca.issue_client(pki_dir, "operator")
    foreign = pki_dir.parent / f"{pki_dir.name}-foreign"
    foreign.mkdir(parents=True, exist_ok=True)
    helao_ca.init_ca(foreign)
    foreign_cert, foreign_key = helao_ca.issue_client(foreign, "intruder")
    return {
        "dir": pki_dir,
        "ca": pki_dir / "ca.pem",
        "cert": cert,
        "key": key,
        "client_cert": client_cert,
        "client_key": client_key,
        "foreign_ca": foreign / "ca.pem",
        "foreign_cert": foreign_cert,
        "foreign_key": foreign_key,
    }


def write_config(
    dest: Path,
    *,
    root: Path,
    host: str,
    pki: dict | None,
    servers: tuple[str, ...] | None = None,
) -> Path:
    """Write ``dest/goldentls.yml``: goldentls with ``root``, every server on
    ``host``, absolute ``tls:`` paths from ``pki`` (or no block when ``None``),
    and only ``servers`` when given. The file name keeps the prefix
    ``goldentls``."""
    cfg = yml_load(GOLDENTLS)
    cfg["root"] = str(root)
    if servers is not None:
        cfg["servers"] = {k: v for k, v in cfg["servers"].items() if k in servers}
    for server in cfg["servers"].values():
        server["host"] = host
    if pki is None:
        cfg.pop("tls", None)
    else:
        cfg["tls"] = {k: str(pki[k]) for k in ("ca", "cert", "key")}
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / "goldentls.yml"
    path.write_text(yml_dumps(cfg), encoding="utf-8")
    return path


def implied_ports(cfg: dict) -> list[int]:
    """Every port the config implies: each server's port, Reflex backend
    (+1), plate aligner (+1000), ZMQ RPC (+10000), and the log collector."""
    ports = {cfg["log_port"]}
    for server in cfg["servers"].values():
        p = server["port"]
        ports.update({p, p + 1, p + 1000, p + 10000})
    return sorted(ports)


def _tail(log_path: Path, n: int = 40) -> str:
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return "(no launch log)"
    return "\n".join(lines[-n:])


def child_env(extra_env: dict | None = None) -> dict:
    """Env for a launcher or runner child: this process's env minus
    ``HELAO_TLS_*`` (those carry the *test client's* cert), plus ``extra_env``.

    ``launch.py`` spawns children as ``python``, so this interpreter's
    directory goes first on PATH.
    """
    env = {k: v for k, v in os.environ.items() if k not in TLS_ENV}
    env["PYTHONPATH"] = str(REPO)
    env["PATH"] = os.pathsep.join([str(Path(sys.executable).parent), env["PATH"]])
    env.update(extra_env or {})
    return env


def _bound(host: str, port: int) -> bool:
    try:
        socket.create_connection((host, port), timeout=PROBE_TIMEOUT_S).close()
    except OSError:
        return False
    return True


def check_ports_free(cfg: dict) -> None:
    """Raise if any port the group needs is already bound, on the config host
    or 127.0.0.1. A foreign listener would be measured or relayed to."""
    ports = set(implied_ports(cfg))
    ports.update(s["port"] + 1 for s in cfg["servers"].values() if "reflex" in s)
    ports.add(cfg["log_port"])
    hosts = {"127.0.0.1"} | {s["host"] for s in cfg["servers"].values()}
    for host in sorted(hosts):
        for port in sorted(ports):
            if _bound(host, port):
                raise RuntimeError(
                    f"port {port} already bound on {host}: stop the other group first"
                )


def launch_group(
    config_path: Path, log_path: Path, extra_env: dict | None = None
) -> subprocess.Popen:
    """Start ``launch.py <config_path> --no-hot-reload`` from the repo root.

    The group's TLS comes from its config alone: ``launch.py`` strips
    ``HELAO_TLS_*`` from every server it spawns. ``extra_env`` lets a test
    hand the launcher a conflicting ``HELAO_TLS_*`` set to prove that.
    Refuses to launch when any port the group needs is already bound.
    """
    check_ports_free(yml_load(config_path))
    with log_path.open("w", encoding="utf-8") as log:
        return subprocess.Popen(
            [sys.executable, "launch.py", str(config_path), "--no-hot-reload"],
            cwd=REPO,
            env=child_env(extra_env),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )


def start_runner(
    config_path: Path, module: str, params: dict, log_path: Path
) -> subprocess.Popen:
    """Start ``python -m helao.core.runners.launch <config> <module>``.

    The runner takes TLS from the config, like a server, so its env carries no
    ``HELAO_TLS_*``.
    """
    with log_path.open("w", encoding="utf-8") as log:
        return subprocess.Popen(
            [
                sys.executable,
                "-m",
                "helao.core.runners.launch",
                str(config_path),
                module,
                "--params",
                json.dumps(params),
            ],
            cwd=REPO,
            env=child_env(),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )


def listening_addresses(pid: int) -> list[tuple[str, int]]:
    """``(ip, port)`` of every TCP socket process ``pid`` listens on."""
    return [
        (c.laddr.ip, c.laddr.port)
        for c in psutil.Process(pid).net_connections(kind="tcp")
        if c.status == psutil.CONN_LISTEN
    ]


def wait_ready(
    cfg: dict, proc: subprocess.Popen, log_path: Path, timeout_s: float = 900.0
) -> None:
    """Block until every server answers: a FastAPI server POST /get_status 200,
    a Bokeh or Reflex server any HTTP response below 500 on ``/``.

    It uses this process's TLS settings, so the caller sets ``HELAO_TLS_*``
    (and calls ``tls.reset_tls_cache()``) first when the group runs TLS. The
    timeout covers a first Reflex bundle build.
    """
    ctx = tls.client_context()
    pending = dict(cfg["servers"])
    deadline = time.monotonic() + timeout_s
    with httpx.Client(verify=ctx if ctx is not None else True, timeout=5.0) as client:
        while pending:
            if proc.poll() is not None:
                raise RuntimeError(
                    f"launcher exited with {proc.returncode}:\n{_tail(log_path)}"
                )
            if time.monotonic() > deadline:
                raise TimeoutError(
                    f"not ready after {timeout_s}s: {sorted(pending)}\n{_tail(log_path)}"
                )
            for key, server in list(pending.items()):
                host, port = server["host"], server["port"]
                try:
                    if "fast" in server:
                        url = tls.http_url(host, port, "/get_status")
                        ok = client.post(url, json={}).status_code == 200
                    else:
                        url = tls.http_url(host, port, "/")
                        ok = client.get(url).status_code < 500
                except httpx.HTTPError:
                    ok = False
                if ok:
                    del pending[key]
            time.sleep(2.0)


def stop_group(proc: subprocess.Popen, timeout_s: float = 120.0) -> None:
    """SIGTERM the launcher (graceful teardown), SIGKILL it if that hangs.

    The servers carry PR_SET_PDEATHSIG, so they die with a killed launcher.
    """
    try:
        kids = psutil.Process(proc.pid).children(recursive=True)
    except psutil.NoSuchProcess:
        kids = []
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    # No server may outlive the helper: the next group reuses the ports.
    _, alive = psutil.wait_procs(kids, timeout=5)
    for p in alive:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(alive, timeout=5)


def _answers_http(sock: socket.socket) -> bool:
    """Send an HTTP GET on a connected socket: does an HTTP status line come back?"""
    sock.settimeout(PROBE_TIMEOUT_S)
    data = b""
    try:
        sock.sendall(HTTP_GET)
        while len(data) < 5:
            chunk = sock.recv(5 - len(data))
            if not chunk:
                break
            data += chunk
    except OSError:  # ssl.SSLError included: alert, reset, timeout
        return False
    return data == b"HTTP/"


def _plain_answers(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=PROBE_TIMEOUT_S) as s:
            return _answers_http(s)
    except OSError:
        return False


def _tls_answers(
    host: str, port: int, ca: Path, cert: Path | None = None, key: Path | None = None
) -> bool:
    """HTTP over TLS that trusts the lab CA, with an optional client cert.

    Full verification stays on, so a server cert that does not cover ``host``
    raises ``ssl.SSLCertVerificationError`` (``probe_port`` reports it).
    """
    ctx = ssl.create_default_context(cafile=str(ca))
    if cert is not None:
        ctx.load_cert_chain(str(cert), str(key))
    try:
        with socket.create_connection((host, port), timeout=PROBE_TIMEOUT_S) as raw:
            with ctx.wrap_socket(raw, server_hostname=host) as s:
                return _answers_http(s)
    except ssl.SSLCertVerificationError:
        raise  # an OSError, but not a refusal; see probe_port
    except OSError:
        return False


def _zmq_answers(host: str, port: int) -> bool:
    """A plain (NULL-mechanism, no CURVE) ZMQ RPC request: does a reply come back?"""
    sock = zmq.Context.instance().socket(zmq.REQ)
    sock.setsockopt(zmq.LINGER, 0)
    sock.setsockopt(zmq.SNDTIMEO, int(PROBE_TIMEOUT_S * 1000))
    try:
        sock.connect(f"tcp://{host}:{port}")
        sock.send(msgspec.msgpack.encode(RPCRequest(id=1, method="get_status")))
        return bool(sock.poll(int(PROBE_TIMEOUT_S * 1000)) & zmq.POLLIN)
    except zmq.ZMQError:
        return False
    finally:
        sock.close(linger=0)


def probe_port(
    host: str, port: int, ca: Path, foreign_cert: Path, foreign_key: Path
) -> str:
    """``"unbound"``, ``"refused"``, or ``"answered: <clients that got through>"``.

    Every bound port gets all four clients: plaintext HTTP, TLS with no client
    cert, TLS with a foreign CA's client cert, and plain ZMQ RPC. A TLS port
    answers none of them, and neither does a CURVE port.
    """
    try:
        socket.create_connection((host, port), timeout=PROBE_TIMEOUT_S).close()
    except OSError:
        return "unbound"
    answered = []
    try:
        if _plain_answers(host, port):
            answered.append("plaintext HTTP")
        if _tls_answers(host, port, ca):
            answered.append("TLS without client cert")
        if _tls_answers(host, port, ca, foreign_cert, foreign_key):
            answered.append("TLS with foreign-CA cert")
    except ssl.SSLCertVerificationError as exc:
        # Not "refused": a port whose cert does not match is not proven locked.
        return f"bad-server-cert: {exc.verify_message}"
    if _zmq_answers(host, port):
        answered.append("plain ZMQ RPC")
    # A probe timeout reads as "refused": fails open for a listener slower than PROBE_TIMEOUT_S.
    return "answered: " + ", ".join(answered) if answered else "refused"
