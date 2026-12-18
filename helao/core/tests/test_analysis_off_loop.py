"""ANA's journal and loader work off the event loop (off-loop IO spec 7).

The journal directory has held thousands of entries at a station; reading
each one, checking its target and listing the directory ran on ANA's loop, as
did indexing a sequence zip in batch_calc.
"""

import asyncio
import os
import threading

import pytest

from helao.core.drivers.data import analysis_driver as m
from helao.core.tests.test_analysis_recovery import (  # noqa: F401  (fixture)
    PROC_A,
    PROC_B,
    _AnaA,
    _AnaB,
    _classes,
    _FakeLoader,
    _syncer,
    _tup,
    _zip,
    logger,
)


def _record(monkeypatch, *names) -> list:
    seen = []
    for name in names:
        real = getattr(m, name)

        def rec(*a, _real=real, **k):
            seen.append(threading.get_ident())
            return _real(*a, **k)

        monkeypatch.setattr(m, name, rec)
    return seen


@pytest.mark.asyncio
async def test_batch_calc_indexes_and_selects_off_the_event_loop(
    tmp_path, logger, monkeypatch
):
    seen = {}

    class _Loader:
        def __init__(self, path):
            seen["loader"] = threading.get_ident()
            self.target = os.path.abspath(path)

    class _Ana:
        @staticmethod
        def select_process_uuids(loader):
            seen["select"] = threading.get_ident()
            return [PROC_A]

    monkeypatch.setattr(m, "LocalLoader", _Loader)
    syncer = _syncer(None)  # journalling off: enqueue only
    await syncer.batch_calc(_Ana, str(_zip(tmp_path)))  # type: ignore[arg-type]
    assert syncer.task_queue.qsize() == 1
    assert threading.get_ident() not in seen.values(), "zip indexed on the loop"


@pytest.mark.asyncio
async def test_recovery_reads_the_journal_off_the_event_loop(
    tmp_path, logger, monkeypatch
):
    journal = tmp_path / "ana_pending"
    writer = _syncer(journal)
    await writer.enqueue_calc(_tup(_zip(tmp_path)))
    await writer.enqueue_calc(_tup(_zip(tmp_path, "gone.zip"), process_uuid=PROC_B))
    os.remove(tmp_path / "gone.zip")
    seen = _record(
        monkeypatch,
        "list_journal_entries",
        "read_journal_entry",
        "remove_journal_entry",
    )
    monkeypatch.setattr(m, "LocalLoader", _FakeLoader)
    summary = await _syncer(journal).recover_journal(_classes(_AnaA))
    assert summary["recovered"] == 1 and summary["dropped"] == 1
    assert len(os.listdir(journal)) == 1  # the dropped entry is gone, the other stays
    assert seen and threading.get_ident() not in seen, "journal read on the loop"


@pytest.mark.asyncio
async def test_idle_drain_lists_the_journal_off_the_event_loop(
    tmp_path, logger, monkeypatch
):
    journal = tmp_path / "ana_pending"
    # A class this host does not serve: the sweep leaves it, the drain goes barren.
    await _syncer(journal).enqueue_calc(_tup(_zip(tmp_path), ana_cls=_AnaB))
    seen = _record(monkeypatch, "list_journal_entries")
    syncer = _syncer(journal, config={"analysis_recovery_idle_poll_seconds": 1})
    task = asyncio.create_task(syncer.idle_drain(_classes(_AnaA)))
    await asyncio.sleep(1.3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert seen and threading.get_ident() not in seen, "journal listed on the loop"
