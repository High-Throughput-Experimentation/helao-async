"""Queue persistence off the event loop; the queue routes on it (spec 6).

The pickle of the queues, the status model and the histories ran on ORCH's
loop. Five routes were plain ``def``, so Starlette ran them in its threadpool,
where they read (and for /import_queues, replaced) live queue state with no
lock.
"""

import asyncio
import inspect
import os
import pickle
import threading
from types import SimpleNamespace

import pytest

from helao.core.models.orchstatus import LoopStatus
from helao.core.tests.test_orch_dispatch_golden_master import _make_orch
from helao.helpers.premodels import Sequence
from helao.hexagon.adapters.shared import state_persistence as sp
from helao.hexagon.adapters.shared.state_persistence import QueuePckStore
from helao.hexagon.app.orch_host import OrchHost

QUEUE_ROUTES = (
    "/export_queues",
    "/import_queues",
    "/get_queue_object",
    "/get_histories",
    "/get_history_page",
)


def _orch(root):
    orch = _make_orch(root)
    orch.hexagon_wiring.state_persistence = QueuePckStore(str(root))
    return orch


def _with_seq(orch):
    orch.sequence_dq.append(Sequence(sequence_name="seq1", sequence_params={}))
    return orch


def _record(monkeypatch, name: str) -> list:
    seen = []
    real = getattr(sp.pickle, name)

    def rec(*a, **k):
        seen.append(threading.get_ident())
        return real(*a, **k)

    monkeypatch.setattr(sp.pickle, name, rec)
    return seen


def _routes(orch) -> dict:
    """Register the orchestrator's routes into a dict instead of FastAPI."""
    reg = {}

    def post(path, **_):
        def deco(fn):
            reg[path] = fn
            return fn

        return deco

    orch.post = post  # instance attribute shadows FastAPI's route decorator
    OrchHost._register_orch_routes(orch)
    OrchHost._register_orch_payload_routes(orch)
    return reg


@pytest.mark.asyncio
async def test_export_snapshots_on_the_loop_and_writes_off_it(tmp_path, monkeypatch):
    """The pickle bytes are the snapshot (taken on the loop, no deepcopy); only
    the staged write and rename run in a worker."""
    orch = _with_seq(_orch(tmp_path))
    dumped, replaced = _record(monkeypatch, "dumps"), []
    real = os.replace

    def rec(*a, **k):
        replaced.append(threading.get_ident())
        return real(*a, **k)

    monkeypatch.setattr(sp.os, "replace", rec)
    path = await orch.aexport_queues()
    assert dumped == [threading.get_ident()], "snapshot must be pickled on the loop"
    assert replaced and threading.get_ident() not in replaced, "file written on loop"
    with open(path, "rb") as f:
        assert [s.sequence_name for s in pickle.load(f)["seq"]] == ["seq1"]


@pytest.mark.asyncio
async def test_import_unpickles_off_the_event_loop(tmp_path, monkeypatch):
    pck = _with_seq(_orch(tmp_path / "a")).export_queues()
    dst = _orch(tmp_path / "b")
    seen = _record(monkeypatch, "load")
    assert await dst.aimport_queues(pck) == pck
    assert seen and threading.get_ident() not in seen, "queues unpickled on the loop"
    assert [s.sequence_name for s in dst.sequence_dq] == ["seq1"]


@pytest.mark.asyncio
async def test_export_is_a_snapshot_not_the_live_status(tmp_path, monkeypatch):
    """The loop keeps mutating the status model while the worker writes; the
    file must hold the state at export time, and nothing is deep-copied."""
    from helao.hexagon.app import orch_persist

    orch = _with_seq(_orch(tmp_path))
    before = orch.globalstatusmodel.loop_state
    started, release = threading.Event(), threading.Event()
    real = sp.os.replace

    def slow(*a, **k):
        started.set()
        release.wait(5)
        return real(*a, **k)

    def no_copy(*a, **k):
        raise AssertionError("live payload deep-copied")

    monkeypatch.setattr(sp.os, "replace", slow)
    monkeypatch.setattr(orch_persist, "deepcopy", no_copy)
    task = asyncio.create_task(orch.aexport_queues())
    assert await asyncio.to_thread(started.wait, 5)
    orch.globalstatusmodel.loop_state = LoopStatus.estopped  # live, mid-write
    release.set()
    path = await task
    with open(path, "rb") as f:
        assert pickle.load(f)["globalstatusmodel"].loop_state == before


@pytest.mark.asyncio
async def test_an_unreadable_pck_is_still_quarantined_by_the_async_import(tmp_path):
    """Review Focus 5: a stale pickle must not keep ORCH down."""
    orch = _orch(tmp_path)
    (tmp_path / "STATES" / "queues.pck").write_bytes(b"not a pickle")
    await orch.aimport_queues()
    names = os.listdir(tmp_path / "STATES")
    assert "queues.pck" not in names
    assert any("_unreadable_" in n for n in names)
    assert len(orch.sequence_dq) == 0


def test_queue_routes_run_on_the_event_loop(tmp_path):
    reg = _routes(_orch(tmp_path))
    sync = [p for p in QUEUE_ROUTES if not inspect.iscoroutinefunction(reg[p])]
    assert sync == [], f"sync def routes run in Starlette's threadpool: {sync}"


@pytest.mark.asyncio
async def test_queue_routes_answer_the_same_payloads(tmp_path, monkeypatch):
    orch = _with_seq(_orch(tmp_path))
    reg = _routes(orch)
    path = await reg["/export_queues"](timestamp_pck=False)
    assert os.path.exists(path)
    assert await reg["/get_histories"]() == {
        "action": [],
        "experiment": [],
        "sequence": [],
    }
    page = await reg["/get_history_page"]("sequence")
    assert page["total"] == 0
    assert (await reg["/get_queue_object"]("sequence", 0))["sequence_name"] == "seq1"


@pytest.mark.asyncio
async def test_startup_restores_queues_before_any_background_task(tmp_path):
    """aimport_queues yields (worker read). Awaiting it AFTER the subscriber,
    monitors and dispatch loop were started let them run against an unrestored
    orchestrator; the restore must come first."""
    orch = _orch(tmp_path)
    orch.server_cfg = {"restore_queues_on_startup": True}
    orch.use_sync = False
    order, hooks = [], {}

    orch.on_event = lambda name: lambda fn: hooks.setdefault(name, fn)

    async def _noop():
        pass

    def stub(label):
        def f(*a, **k):
            order.append(label)
            return _noop()

        return f

    async def fake_import(*a, **k):
        order.append("import")
        await asyncio.sleep(0)  # the real one yields to a worker thread

    orch.aimport_queues = fake_import
    orch.subscribe_all = stub("subscribe")
    orch.action_server_monitor = stub("monitor")
    orch.graph_feed = SimpleNamespace(run=stub("graph_feed"))
    orch._hex_health = SimpleNamespace(start=lambda: order.append("health"))
    orch._hex_loop = SimpleNamespace(start=lambda: order.append("loop"))
    OrchHost._register_orch_lifecycle(orch)
    await hooks["startup"]()
    assert order[0] == "import", order
    assert sorted(order[1:]) == ["graph_feed", "health", "loop", "monitor", "subscribe"]
    for t in (orch.status_subscriber, orch.driver_monitor, orch.graph_feed_task):
        await t


STATE_ROUTES = (
    "/global_status",
    "/list_sequences",
    "/list_experiments",
    "/list_all_experiments",
    "/list_actions",
    "/drop_experiment_inds",
    "/latest_action_uuids",
    "/drop_experiment_range",
    "/get_global_params",
    "/clear_global_params_private",
    "/stop_executor",
    "/get_active_experiment",
    "/get_active_sequence",
    "/active_experiment",
    "/last_experiment",
    "/list_active_actions",
    "/list_nonblocking",
    "/get_orch_state",
    "/get_status_summary",
    "/get_step_flags",
    "/set_step_flag",
    "/latest_sequence_uuids",
    "/latest_experiment_uuids",
)


def _all_routes(orch) -> dict:
    reg = _routes(orch)
    orch._replace_inherited_route = lambda path: None
    OrchHost._register_orch_family_overrides(orch)
    OrchHost._register_orch_loop_routes(orch)
    return reg


def test_state_routes_run_on_the_event_loop(tmp_path):
    """A plain def runs in Starlette's threadpool and reads live orchestrator
    state with no lock against the loop (spec 6)."""
    reg = _all_routes(_orch(tmp_path))
    sync = [p for p in STATE_ROUTES if not inspect.iscoroutinefunction(reg[p])]
    assert sync == [], f"sync def routes run in Starlette's threadpool: {sync}"


@pytest.mark.asyncio
async def test_state_routes_read_state_on_the_loop_thread(tmp_path):
    orch = _with_seq(_orch(tmp_path))
    reg = _all_routes(orch)
    seen = []
    orch.globalstatusmodel = SimpleNamespace(
        as_json=lambda: seen.append(threading.get_ident()) or "{}"
    )
    await reg["/global_status"]()
    assert seen == [threading.get_ident()]
    assert [s.sequence_name for s in await reg["/list_sequences"]()] == ["seq1"]
    assert await reg["/stop_executor"]() == {"error": "executor_id was not specified"}
    assert await reg["/set_step_flag"]("actions", True) == {"actions": True}
    assert (await reg["/get_step_flags"]())["actions"] is True
    assert await reg["/clear_global_params_private"]() == {}
