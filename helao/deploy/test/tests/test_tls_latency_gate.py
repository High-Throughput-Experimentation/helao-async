"""The latency gate's verdict: budgets from spec 2026-12-11 section 6."""

import os
import signal

import pytest

from helao.deploy.test.tests.tls_latency_gate import (
    P50_BUDGET_MS,
    P99_BUDGET_MS,
    percentiles,
    verdict,
)


def _run(base: float, tail: float | None = None, fallbacks: int = 0) -> dict:
    """1000 samples at ``base``; the top 20 at ``tail``, which puts p99 at ``tail``."""
    samples = [base] * 1000
    if tail is not None:
        samples[-20:] = [tail] * 20
    return {"samples_ms": samples, "fallbacks": fallbacks}


def test_percentiles_read_the_tail():
    assert percentiles(_run(1.0, tail=5.0)["samples_ms"]) == (1.0, 5.0)


def test_within_budget_passes_and_prints_a_table():
    lines, ok = verdict(_run(1.0, tail=1.5), _run(1.4, tail=3.0))
    assert ok, lines
    assert lines[0].split() == ["mode", "p50", "ms", "p99", "ms", "fallbacks"]
    assert lines[-1] == "PASS"


def test_budget_edge_passes():
    off = _run(1.0, tail=2.0)
    on = _run(1.0 + P50_BUDGET_MS, tail=2.0 + P99_BUDGET_MS)
    assert verdict(off, on)[1]


def test_p50_over_budget_fails():
    lines, ok = verdict(_run(1.0), _run(1.6))
    assert not ok
    assert any(line.startswith("FAIL: p50") for line in lines), lines


def test_p99_over_budget_fails():
    lines, ok = verdict(_run(1.0, tail=1.5), _run(1.0, tail=4.0))
    assert not ok
    assert any(line.startswith("FAIL: p99") for line in lines), lines


def test_fallback_in_either_mode_fails():
    for off_fb, on_fb in ((0, 1), (3, 0)):
        lines, ok = verdict(_run(1.0, fallbacks=off_fb), _run(1.0, fallbacks=on_fb))
        assert not ok, (off_fb, on_fb)
        assert any("fell back to HTTP" in line for line in lines), lines


def test_measure_reports_dispatcher_fallbacks(monkeypatch):
    """``_measure`` must carry HTTP_FALLBACKS into the result the verdict reads."""
    import asyncio

    from helao.core.error import ErrorCodes
    from helao.deploy.test.tests.tls_latency_gate import _measure
    from helao.helpers import dispatcher

    async def fake(*args, **kwargs):
        dispatcher.HTTP_FALLBACKS["async_private"] += 1
        return None, ErrorCodes.none

    monkeypatch.setattr(dispatcher, "async_private_dispatcher", fake)
    monkeypatch.setattr(dispatcher, "HTTP_FALLBACKS", dispatcher.HTTP_FALLBACKS.copy())
    result = asyncio.run(_measure("127.0.0.1", 1, n=2))
    assert len(result["samples_ms"]) == 2
    assert result["fallbacks"] > 0


_TERM_DRIVER = """
import sys, time
from pathlib import Path
from helao.deploy.test.tests import tls_group, tls_latency_gate

marker = Path(sys.argv[1])
tls_group.make_station_pki = lambda *a, **k: {}
tls_group.launch_group = lambda *a, **k: object()
def wait_ready(*a, **k):
    (marker / "ready").write_text("x", encoding="utf-8")
    time.sleep(60)
tls_group.wait_ready = wait_ready
tls_group.stop_group = lambda proc: (marker / "stopped").write_text("x", encoding="utf-8")
sys.exit(tls_latency_gate.main())
"""


@pytest.mark.skipif(not hasattr(signal, "SIGTERM") or os.name == "nt", reason="posix")
@pytest.mark.parametrize("sig", ["SIGTERM", "SIGHUP"])
def test_signal_stops_the_group(tmp_path, sig):
    """SIGTERM/SIGHUP while the group is up must still run stop_group."""
    import subprocess
    import sys
    import time

    from helao.deploy.test.tests.tls_group import REPO

    proc = subprocess.Popen(
        [sys.executable, "-c", _TERM_DRIVER, str(tmp_path)],
        cwd=REPO,
        env=dict(os.environ, PYTHONPATH=str(REPO)),
        stdin=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 60
        while not (tmp_path / "ready").exists():
            assert proc.poll() is None and time.monotonic() < deadline
            time.sleep(0.1)
        proc.send_signal(getattr(signal, sig))
        proc.wait(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert (tmp_path / "stopped").exists()
