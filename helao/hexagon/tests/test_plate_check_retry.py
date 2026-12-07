"""The orchestrator's plate gate retries an unreachable plate API.

On 2026-12-07 one DNS failure while reaching the plate API stopped uvis4's
orchestrator with "plate_id could not be found": the outage was read as a
missing plate, with no retry.
"""

import asyncio
from types import SimpleNamespace

from helao.core.error import ErrorCodes
from helao.hexagon.app import orch_dispatch, orch_unpack
from helao.helpers.plate_api import PlateAPIUnavailable


def _runner(monkeypatch, outcomes):
    """A DispatchRunner over a fake orch whose plate lookups yield ``outcomes``."""
    monkeypatch.setattr(orch_dispatch, "PLATE_RETRY_DELAYS", (0, 0, 0))
    monkeypatch.setattr(orch_unpack, "PLATE_API", SimpleNamespace(has_access=True))
    calls = []

    def verify(paramd):
        out = outcomes[len(calls)]
        calls.append(paramd)
        if isinstance(out, Exception):
            raise out
        return out

    async def _noop():
        return None

    orch = SimpleNamespace(
        verify_plates=True,
        verify_plate_in_params=verify,
        current_stop_message="",
        globalstatusmodel=SimpleNamespace(loop_state=None),
        stop=_noop,
        intend_none=_noop,
    )
    return orch_dispatch.DispatchRunner(orch), orch, calls


def _check(runner, gone=lambda: False):
    return asyncio.run(runner._check_plate({"plate_id": 10063}, "experiment", gone))


def test_outage_then_found_goes_on(monkeypatch):
    down = PlateAPIUnavailable("ConnectError: getaddrinfo failed")
    runner, orch, calls = _runner(monkeypatch, [down, down, True])
    assert _check(runner) is None
    assert len(calls) == 3
    assert orch.current_stop_message == ""


def test_outage_that_persists_stops_with_api_message(monkeypatch):
    down = PlateAPIUnavailable("HTTP 503")
    runner, orch, calls = _runner(monkeypatch, [down] * 4)
    assert _check(runner) == ErrorCodes.not_available
    assert len(calls) == 4  # first try plus 3 retries
    assert "unreachable after 4 attempts" in orch.current_stop_message


def test_missing_plate_stops_without_retry(monkeypatch):
    runner, orch, calls = _runner(monkeypatch, [False])
    assert _check(runner) == ErrorCodes.not_available
    assert len(calls) == 1
    assert "could not be found" in orch.current_stop_message


def test_estop_during_retry_abandons(monkeypatch):
    runner, _, calls = _runner(monkeypatch, [PlateAPIUnavailable("x"), True])
    assert _check(runner, gone=lambda: len(calls) > 0) == ErrorCodes.estop
    assert len(calls) == 1
