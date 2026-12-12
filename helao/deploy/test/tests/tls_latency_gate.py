"""TLS latency gate: no-op dispatches to goldentls's SIM, TLS off then on.

Spec 2026-12-11 section 6. Pass: on-p50 <= off-p50 + 0.5 ms, on-p99 <=
off-p99 + 2 ms, and no dispatch fell back to HTTP(S) in either mode. Prints a
table; exit status 1 on fail. A failure blocks rollout.

It launches goldentls's ORCH and SIM twice on 127.0.0.1 (copies in a temp dir;
no Reflex, no Bokeh), so nothing else may be running on 8101-8102, 8190 or
18101-18102. From the repo root, in the helao env:

    source activate_helao.sh        # Windows: activate_helao.bat
    python helao/deploy/test/tests/tls_latency_gate.py

The no-op is SIM's private ``get_status`` route. It is RPC-mirrored, writes
nothing and does no work, so the timing is the transport, which is all that
TLS changes. Each mode is measured in a fresh child process, so no RPC
socket, enrollment or TLS cache carries over from one mode to the other.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

N_DISPATCHES = 1000
N_WARMUP = 50
P50_BUDGET_MS = 0.5
P99_BUDGET_MS = 2.0


def percentiles(samples: list[float]) -> tuple[float, float]:
    """(p50, p99) of ``samples``."""
    q = statistics.quantiles(samples, n=100, method="inclusive")
    return q[49], q[98]


def verdict(off: dict, on: dict) -> tuple[list[str], bool]:
    """Table lines plus PASS or FAIL lines, and whether the gate passed."""
    off50, off99 = percentiles(off["samples_ms"])
    on50, on99 = percentiles(on["samples_ms"])
    lines = [
        f"{'mode':<8}{'p50 ms':>10}{'p99 ms':>10}{'fallbacks':>11}",
        f"{'off':<8}{off50:>10.3f}{off99:>10.3f}{off['fallbacks']:>11}",
        f"{'on':<8}{on50:>10.3f}{on99:>10.3f}{on['fallbacks']:>11}",
        f"{'delta':<8}{on50 - off50:>10.3f}{on99 - off99:>10.3f}",
        f"{'budget':<8}{P50_BUDGET_MS:>10.3f}{P99_BUDGET_MS:>10.3f}{0:>11}",
    ]
    failures = []
    if on50 > off50 + P50_BUDGET_MS:
        failures.append(
            f"FAIL: p50 rose {on50 - off50:.3f} ms, budget {P50_BUDGET_MS} ms"
        )
    if on99 > off99 + P99_BUDGET_MS:
        failures.append(
            f"FAIL: p99 rose {on99 - off99:.3f} ms, budget {P99_BUDGET_MS} ms"
        )
    for mode, run in (("off", off), ("on", on)):
        if run["fallbacks"]:
            failures.append(
                f"FAIL: {run['fallbacks']} dispatches fell back to HTTP with TLS {mode}"
            )
    return lines + (failures or ["PASS"]), not failures


async def _measure(host: str, port: int, n: int) -> dict:
    """Child side: N_WARMUP untimed, then ``n`` timed dispatches."""
    from helao.core.error import ErrorCodes
    from helao.helpers import dispatcher

    samples = []
    try:
        for i in range(N_WARMUP + n):
            t0 = time.perf_counter()
            _, err = await dispatcher.async_private_dispatcher(
                "SIM", host, port, "get_status", timeout=10, retries=1
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if err != ErrorCodes.none:
                raise RuntimeError(f"dispatch {i} failed: {err}")
            if i >= N_WARMUP:
                samples.append(elapsed_ms)
    finally:
        await dispatcher.aclose_all_rpc_clients()
    return {
        "samples_ms": samples,
        "fallbacks": sum(dispatcher.HTTP_FALLBACKS.values()),
    }


def _run_mode(work: Path, pki: dict | None) -> dict:
    """Parent side: launch ORCH+SIM in one mode, measure in a child, stop."""
    from helao.deploy.test.tests import tls_group
    from helao.helpers import tls
    from helao.helpers.yml_tools import yml_load

    mode = "on" if pki else "off"
    path = tls_group.write_config(
        work / mode,
        root=work / mode / "root",
        host="127.0.0.1",
        pki=pki,
        servers=("ORCH", "SIM"),
    )
    cfg = yml_load(path)
    for var in tls_group.TLS_ENV:
        os.environ.pop(var, None)
    if pki:
        os.environ["HELAO_TLS_CA"] = str(pki["ca"])
        os.environ["HELAO_TLS_CERT"] = str(pki["client_cert"])
        os.environ["HELAO_TLS_KEY"] = str(pki["client_key"])
    tls.reset_tls_cache()  # wait_ready below runs in this process
    log = work / mode / "launch.log"
    proc = tls_group.launch_group(path, log)
    try:
        tls_group.wait_ready(cfg, proc, log, timeout_s=180.0)
        port = cfg["servers"]["SIM"]["port"]
        child = subprocess.run(
            [sys.executable, __file__, "--measure", "127.0.0.1", str(port)],
            cwd=tls_group.REPO,
            env=dict(os.environ, PYTHONPATH=str(tls_group.REPO)),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=600,
        )
    finally:
        tls_group.stop_group(proc)
    if child.returncode != 0:
        raise RuntimeError(f"TLS {mode} measurement failed:\n{child.stderr[-3000:]}")
    return json.loads(child.stdout.strip().splitlines()[-1])


def _raise_exit(signum: int, _frame) -> None:
    """Turn SIGTERM/SIGHUP into SystemExit so ``_run_mode``'s ``finally`` stops the group."""
    sys.exit(128 + signum)


def main() -> int:
    if sys.argv[1:2] == ["--measure"]:
        host, port = sys.argv[2], int(sys.argv[3])
        print(json.dumps(asyncio.run(_measure(host, port, N_DISPATCHES))))
        return 0

    from helao.deploy.test.tests import tls_group

    for name in ("SIGTERM", "SIGHUP"):  # Windows has no SIGHUP
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), _raise_exit)
    work = Path(tempfile.mkdtemp(prefix="helao-tls-gate-"))
    pki = tls_group.make_station_pki(work / "pki", ["127.0.0.1"])
    try:
        off = _run_mode(work, None)
        on = _run_mode(work, pki)
    finally:
        shutil.rmtree(work, ignore_errors=True)  # holds a CA key
    lines, ok = verdict(off, on)
    print(f"{N_DISPATCHES} dispatches of SIM get_status per mode ({work})")
    print("\n".join(lines))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
