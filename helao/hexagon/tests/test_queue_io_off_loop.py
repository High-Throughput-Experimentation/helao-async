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
async def test_export_pickles_off_the_event_loop(tmp_path, monkeypatch):
    orch = _with_seq(_orch(tmp_path))
    seen = _record(monkeypatch, "dump")
    path = await orch.aexport_queues()
    assert seen and threading.get_ident() not in seen, "queues pickled on the loop"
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
async def test_export_pickles_a_snapshot_not_the_live_status(tmp_path, monkeypatch):
    """Review Focus 4: the loop keeps mutating the status model while the
    worker pickles; the file must hold the state at export time."""
    orch = _with_seq(_orch(tmp_path))
    before = orch.globalstatusmodel.loop_state
    started, release = threading.Event(), threading.Event()
    real = sp.pickle.dump

    def slow(obj, f, *a, **k):
        started.set()
        release.wait(5)
        return real(obj, f, *a, **k)

    monkeypatch.setattr(sp.pickle, "dump", slow)
    task = asyncio.create_task(orch.aexport_queues())
    assert await asyncio.to_thread(started.wait, 5)
    orch.globalstatusmodel.loop_state = LoopStatus.estopped  # live, mid-pickle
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
    seen = _record(monkeypatch, "dump")
    path = await reg["/export_queues"](timestamp_pck=False)
    assert os.path.exists(path) and seen and threading.get_ident() not in seen
    assert await reg["/get_histories"]() == {
        "action": [],
        "experiment": [],
        "sequence": [],
    }
    page = await reg["/get_history_page"]("sequence")
    assert page["total"] == 0
    assert (await reg["/get_queue_object"]("sequence", 0))["sequence_name"] == "seq1"
