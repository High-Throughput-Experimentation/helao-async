"""The latency gate's verdict: budgets from spec 2026-12-11 section 6."""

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
