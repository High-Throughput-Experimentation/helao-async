"""Effect runner: reducer commands -> thin legacy delegation, DD-2 delta
rules, DD-3 live re-checks. Uses a recording stub orch (app-layer unit
tests; the launched smoke exercises the real Orch)."""

import asyncio
from types import SimpleNamespace

import pytest

from helao.core.error import ErrorCodes
from helao.hexagon.adapters.fakes import FakeClock  # noqa: F401 (banner sanity)
from helao.hexagon.app.orch_effects import (
    OrchCommandRunner,
    apply_state_delta,
    derive_state,
)
from helao.hexagon.app.wiring import PortWiring
from helao.hexagon.domain.models import HloStatus, LoopIntent, LoopStatus, OrchStatus
from helao.hexagon.domain.orchestration import (
    AlertOperator,
    ClearActionQueue,
    ClearActiveRunId,
    ClearEstoppedFromFinished,
    CloseOutExperimentCmd,
    DispatchHeadAction,
    EstopFanout,
    ExportQueuesCmd,
    FinishActiveEstopped,
    FinishThenDispatchExperimentCmd,
    InterruptWake,
    OrchestrationState,
    RequeueHeadAction,
    SetStopMessage,
    WaitAllActionsIdle,
)


class _GSM:
    def __init__(self):
        self.loop_state = LoopStatus.stopped
        self.loop_intent = LoopIntent.none
        self.orch_state = OrchStatus.idle
        self.active_dict = {}
        self.cleared = []

    def clear_in_finished(self, hlostatus):
        self.cleared.append(hlostatus)

    def drop_estopped_in_finished(self):
        self.cleared.append("stale-estopped")
        return set(self.stale)

    stale: tuple = ()


class _StubOrch:
    """Records every effect; async methods mirror the legacy Orch surface."""

    def __init__(self):
        self.globalstatusmodel = _GSM()
        self.action_dq, self.experiment_dq, self.sequence_dq = [], [], []
        self.active_experiment: object | None = None
        self.active_sequence: object | None = None
        self.active_run_id = "RUN"
        self.status_summary = {}
        self.step_thru_actions = False
        self.step_thru_experiments = False
        self.step_thru_sequences = False
        self.current_stop_message = ""
        self.last_dispatched_action_uuid = "u1"
        self.action_history = {"u1": {}}
        self.ignore_heartbeats = set()
        self.interrupt_q = asyncio.Queue()
        self.calls = []
        self.dispatch_rc = ErrorCodes.none

    async def loop_task_dispatch_action(self):
        self.calls.append("loop_task_dispatch_action")
        return self.dispatch_rc

    async def loop_task_dispatch_experiment(self):
        self.calls.append("loop_task_dispatch_experiment")
        return ErrorCodes.none

    async def loop_task_dispatch_sequence(self):
        self.calls.append("loop_task_dispatch_sequence")
        return ErrorCodes.none

    async def finish_active_experiment(self):
        self.calls.append("finish_active_experiment")

    async def finish_active_sequence(self):
        self.calls.append("finish_active_sequence")

    async def orch_wait_for_all_actions(self):
        self.calls.append("orch_wait_for_all_actions")
        self.globalstatusmodel.orch_state = OrchStatus.idle

    async def intend_stop(self):
        self.calls.append("intend_stop")
        self.globalstatusmodel.loop_intent = LoopIntent.stop
        await self.interrupt_q.put("stop")

    async def intend_skip(self):
        self.calls.append("intend_skip")
        self.globalstatusmodel.loop_intent = LoopIntent.skip
        await self.interrupt_q.put("skip")

    async def intend_estop(self):
        self.calls.append("intend_estop")
        self.globalstatusmodel.loop_intent = LoopIntent.estop
        await self.interrupt_q.put("estop")

    async def intend_none(self):
        self.calls.append("intend_none")
        self.globalstatusmodel.loop_intent = LoopIntent.none
        await self.interrupt_q.put("none")

    async def estop_actions(self, switch: bool):
        self.calls.append(f"estop_actions:{switch}")

    async def estop_finish_active(self):
        self.calls.append("estop_finish_active")

    async def stop(self, reset_run_id: bool = False):
        self.calls.append("stop")

    async def aexport_queues(self, timestamp_pck: bool = False):
        self.calls.append(f"export_queues:{timestamp_pck}")
        return "/tmp/queues.pck"


class _AlertSpy:
    def __init__(self):
        self.alerts = []

    def info(self, msg): ...
    def warning(self, msg): ...
    def error(self, msg, exc_info=False): ...

    def alert(self, msg):
        self.alerts.append(msg)

    def file_logger(self, server_key, log_root):
        raise AssertionError("unused")


def _runner(orch):
    spy = _AlertSpy()
    return OrchCommandRunner(orch, PortWiring(logging=spy)), spy


# --- derive_state -------------------------------------------------------------
def test_derive_state_reads_live_values():
    orch = _StubOrch()
    orch.action_dq = ["a"]
    orch.status_summary = {"PSTAT": (0.0, "unknown"), "MOTOR": (0.0, "ok")}
    orch.globalstatusmodel.loop_state = LoopStatus.started
    s = derive_state(orch)
    assert (s.n_acts, s.n_exps, s.n_seqs) == (1, 0, 0)
    assert s.na_drivers == ("PSTAT",)
    assert s.loop_state == LoopStatus.started


# --- apply_state_delta (DD-2) ---------------------------------------------------
@pytest.mark.asyncio
async def test_delta_routes_intent_through_legacy_intenders():
    orch = _StubOrch()
    old = derive_state(orch)
    new = OrchestrationState(loop_state=old.loop_state, loop_intent=LoopIntent.stop)
    await apply_state_delta(orch, old, new)
    assert "intend_stop" in orch.calls
    assert orch.interrupt_q.qsize() == 1  # wake preserved


@pytest.mark.asyncio
async def test_delta_never_clobbers_concurrent_estop():
    orch = _StubOrch()
    orch.globalstatusmodel.loop_state = LoopStatus.started
    old = derive_state(orch)  # sampled while started
    orch.globalstatusmodel.loop_state = LoopStatus.estopped  # concurrent E-STOP
    new = OrchestrationState(loop_state=LoopStatus.stopped)
    await apply_state_delta(orch, old, new)
    assert orch.globalstatusmodel.loop_state == LoopStatus.estopped  # preserved


@pytest.mark.asyncio
async def test_delta_t10_may_leave_estop():
    orch = _StubOrch()
    orch.globalstatusmodel.loop_state = LoopStatus.estopped
    old = derive_state(orch)  # input state IS estopped -> T10 transition
    new = OrchestrationState(loop_state=LoopStatus.stopped)
    await apply_state_delta(orch, old, new)
    assert orch.globalstatusmodel.loop_state == LoopStatus.stopped


@pytest.mark.asyncio
async def test_delta_t5_exception_skips_loop_state():
    orch = _StubOrch()
    orch.globalstatusmodel.loop_state = LoopStatus.started
    old = derive_state(orch)
    new = OrchestrationState(loop_state=LoopStatus.stopped)
    await apply_state_delta(orch, old, new, skip_loop_state=True)
    assert orch.globalstatusmodel.loop_state == LoopStatus.started  # drain body owns it


@pytest.mark.asyncio
async def test_apply_state_delta_writes_orch_state_back_dd2():
    """P2a DD-2: the reducer delta is now the SOLE orch_state writer.
    Unguarded overwrite is deliberate legacy parity: the legacy inline
    chain always overwrote orch_state with idle/busy on a fold."""
    orch = _StubOrch()
    old = OrchestrationState(orch_state=OrchStatus.idle)
    new = OrchestrationState(orch_state=OrchStatus.busy)
    await apply_state_delta(orch, old, new)
    assert orch.globalstatusmodel.orch_state == OrchStatus.busy


@pytest.mark.asyncio
async def test_apply_state_delta_skips_unchanged_orch_state():
    orch = _StubOrch()
    orch.globalstatusmodel.orch_state = OrchStatus.busy  # live drifted
    st = OrchestrationState(orch_state=OrchStatus.idle)
    await apply_state_delta(orch, st, st)  # no delta -> no write
    assert orch.globalstatusmodel.orch_state == OrchStatus.busy


# --- OrchCommandRunner ----------------------------------------------------------
@pytest.mark.asyncio
async def test_dispatch_head_action_happy_path():
    orch = _StubOrch()
    runner, _ = _runner(orch)
    rc = await runner.execute(DispatchHeadAction())
    assert rc is ErrorCodes.none
    assert orch.calls == ["loop_task_dispatch_action"]


@pytest.mark.asyncio
async def test_dispatch_head_action_live_recheck_bails_under_estop():
    orch = _StubOrch()
    orch.globalstatusmodel.loop_state = LoopStatus.estopped
    runner, _ = _runner(orch)
    rc = await runner.execute(DispatchHeadAction())
    assert rc is ErrorCodes.estop
    assert orch.calls == []  # never dispatched


@pytest.mark.asyncio
async def test_finish_then_dispatch_exp_recheck_and_order():
    orch = _StubOrch()
    runner, _ = _runner(orch)
    rc = await runner.execute(FinishThenDispatchExperimentCmd())
    assert rc is ErrorCodes.none
    assert orch.calls == ["finish_active_experiment", "loop_task_dispatch_experiment"]
    orch2 = _StubOrch()
    orch2.globalstatusmodel.loop_state = LoopStatus.estopped
    runner2, _ = _runner(orch2)
    assert (
        await runner2.execute(FinishThenDispatchExperimentCmd())
    ) is ErrorCodes.estop
    assert orch2.calls == []  # estop_finish_active stays SOLE finalizer


@pytest.mark.asyncio
async def test_close_out_experiment_guard_rechecked_live():
    orch = _StubOrch()
    orch.active_experiment = object()
    runner, _ = _runner(orch)
    await runner.execute(CloseOutExperimentCmd())
    assert orch.calls == ["finish_active_experiment"]
    orch2 = _StubOrch()
    orch2.active_experiment = object()
    orch2.globalstatusmodel.loop_state = LoopStatus.estopped  # live re-check #3
    runner2, _ = _runner(orch2)
    await runner2.execute(CloseOutExperimentCmd())
    assert orch2.calls == []


@pytest.mark.asyncio
async def test_estop_cascade_commands():
    orch = _StubOrch()
    runner, spy = _runner(orch)
    await runner.execute(ClearActiveRunId())
    assert orch.active_run_id is None
    await runner.execute(EstopFanout(switch=True))
    await runner.execute(FinishActiveEstopped())
    await runner.execute(SetStopMessage(message="E-STOP unit"))
    await runner.execute(AlertOperator(message="E-STOP unit"))
    assert orch.calls == ["estop_actions:True", "estop_finish_active"]
    assert orch.current_stop_message == "E-STOP unit"
    assert spy.alerts == ["E-STOP unit"]  # AlertOperator consumes the Logging PORT


@pytest.mark.asyncio
async def test_wait_all_actions_idle_drain_owns_stop_write():
    orch = _StubOrch()
    orch.globalstatusmodel.loop_state = LoopStatus.started
    runner, _ = _runner(orch)
    await runner.execute(WaitAllActionsIdle())
    assert orch.globalstatusmodel.loop_state == LoopStatus.stopped
    assert "orch_wait_for_all_actions" in orch.calls
    assert "intend_none" in orch.calls


@pytest.mark.asyncio
async def test_misc_effects():
    orch = _StubOrch()
    orch.action_dq = ["a", "b"]
    orch.sequence_dq = ["s"]
    runner, _ = _runner(orch)
    await runner.execute(ClearActionQueue())
    assert orch.action_dq == []
    await runner.execute(ExportQueuesCmd(timestamped=True))
    assert "export_queues:True" in orch.calls
    await runner.execute(ClearEstoppedFromFinished())
    assert orch.globalstatusmodel.cleared == [HloStatus.estopped]
    await runner.execute(InterruptWake(message="cleared_estop"))
    assert orch.interrupt_q.qsize() == 1
    # RequeueHeadAction is unreachable in P1b1 (DD-4): logged, not executed
    await runner.execute(RequeueHeadAction())
    assert orch.action_dq == []


@pytest.mark.asyncio
async def test_dispatch_head_action_poll_breaks_on_pruned_uuid():
    """P2a health-aware exit (Q3): the history poll must not spin forever
    when the dispatched uuid was pruned as dead."""
    orch = _StubOrch()
    orch.last_dispatched_action_uuid = "dead-uuid"
    orch.action_history = {}  # never fed — the legacy hang mode
    runner = OrchCommandRunner(orch, PortWiring(logging=_AlertSpy()))
    runner.pruned_uuids.add("dead-uuid")
    rc = await asyncio.wait_for(runner.execute(DispatchHeadAction()), timeout=3.0)
    assert rc == ErrorCodes.none


@pytest.mark.asyncio
async def test_dispatch_head_action_poll_skipped_on_failed_dispatch():
    """An endpoint that errors before opening an action session never
    publishes a status package, so nothing would ever register the uuid --
    the poll must not be entered at all when the dispatch failed."""
    orch = _StubOrch()
    orch.last_dispatched_action_uuid = "never-reported"
    orch.action_history = {}
    orch.dispatch_rc = ErrorCodes.critical_error
    runner = OrchCommandRunner(orch, PortWiring(logging=_AlertSpy()))
    rc = await asyncio.wait_for(runner.execute(DispatchHeadAction()), timeout=3.0)
    assert rc == ErrorCodes.critical_error


class _FakeHeadAction:
    """Stand-in for the real Action model's ``.url`` property (action.py)."""

    def __init__(self, url: str):
        self.url = url


class _FakeHealthDown:
    """HealthPort double reporting a fixed set of dead urls (item-6 T8)."""

    def __init__(self, down_urls):
        self.down_urls = set(down_urls)
        self.calls = []

    async def endpoints_available(self, urls):
        self.calls.append(list(urls))
        return [(u, u not in self.down_urls) for u in urls]

    async def ping_action_servers(self):
        raise AssertionError("unused")

    def status_summary(self):
        raise AssertionError("unused")


@pytest.mark.asyncio
async def test_dispatch_head_action_dead_target_parks_stopped():
    """P2a T8 (item-6 dead-peer fix): HexHealthMonitor is active_dict-driven,
    so a peer that dies as a mere DISPATCH TARGET -- before its action ever
    registers active (e.g. a prior ORCH-hosted wait was the active step) --
    is invisible to it. Reproduce that exact hole: loop_state=started, an
    EMPTY active_dict, and a head action whose endpoint is already down.
    Without the pre-probe guard this heads straight into
    loop_task_dispatch_action -- here it must instead park stopped and
    leave the head action undispatched."""
    orch = _StubOrch()
    orch.globalstatusmodel.loop_state = LoopStatus.started
    assert orch.globalstatusmodel.active_dict == {}  # nothing owns an active action
    dead_url = "http://127.0.0.1:1234/SIM/acquire_data"
    head = _FakeHeadAction(dead_url)
    orch.action_dq = [head]
    health = _FakeHealthDown(down_urls=[dead_url])
    runner = OrchCommandRunner(orch, PortWiring(logging=_AlertSpy(), health=health))

    rc = await runner.execute(DispatchHeadAction())

    assert rc is ErrorCodes.none
    assert "loop_task_dispatch_action" not in orch.calls  # never dispatched
    assert orch.action_dq == [head]  # still queued, not popped
    assert orch.current_stop_message == "SIM/acquire_data endpoints are unavailable"
    assert orch.globalstatusmodel.loop_intent == LoopIntent.stop
    assert "intend_stop" in orch.calls


class _RestartedWhileDraining(_StubOrch):
    """A drain parked on a stranded action through E-STOP + Clear + Start: the
    wait returns when the NEW run is already ``started`` and idle."""

    def __init__(self):
        super().__init__()
        self._hex_runtime = SimpleNamespace(estop_gen=0)

    async def orch_wait_for_all_actions(self):
        self._hex_runtime.estop_gen += 2  # estopped, then cleared
        self.globalstatusmodel.loop_state = LoopStatus.started  # new Start
        self.globalstatusmodel.orch_state = OrchStatus.idle


@pytest.mark.asyncio
async def test_drain_does_not_overwrite_a_later_runs_started_state():
    orch = _RestartedWhileDraining()
    orch.globalstatusmodel.loop_state = LoopStatus.started
    runner, _ = _runner(orch)
    await runner.execute(WaitAllActionsIdle())
    assert orch.globalstatusmodel.loop_state == LoopStatus.started
    assert "intend_none" not in orch.calls


@pytest.mark.asyncio
async def test_dispatch_runner_drain_does_not_overwrite_a_later_runs_started_state():
    from helao.hexagon.app.orch_dispatch import DispatchRunner
    from helao.hexagon.domain.dispatch_policy import DrainForStop

    orch = _RestartedWhileDraining()
    orch.globalstatusmodel.loop_state = LoopStatus.started
    await DispatchRunner(orch)._exec_pre_dispatch_intent(DrainForStop())
    assert orch.globalstatusmodel.loop_state == LoopStatus.started
    assert "intend_none" not in orch.calls


@pytest.mark.asyncio
async def test_start_logs_the_stale_estopped_uuids_it_drops():
    from helao.hexagon.domain.orchestration import DropStaleEstopped
    from helao.helpers import helao_logging

    orch = _StubOrch()
    orch.globalstatusmodel.stale = ("uuid-stale-1",)
    runner, _ = _runner(orch)
    seen = []

    class _L:
        def __getattr__(self, name):
            return lambda msg, *a, **k: seen.append((name, str(msg)))

    prev = helao_logging.LOGGER
    helao_logging.LOGGER = _L()  # the runner resolves the logger at call time
    try:
        await runner.execute(DropStaleEstopped())
    finally:
        helao_logging.LOGGER = prev
    assert any(
        n == "warning" and "stale E-STOPPED" in m and "uuid-stale-1" in m
        for n, m in seen
    ), seen
    seen.clear()
    orch.globalstatusmodel.stale = ()
    helao_logging.LOGGER = _L()
    try:
        await runner.execute(DropStaleEstopped())
    finally:
        helao_logging.LOGGER = prev
    assert not seen  # nothing dropped, nothing said
