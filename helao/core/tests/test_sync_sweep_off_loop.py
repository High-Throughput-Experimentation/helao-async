"""SYNC startup sweep off the event loop (off-loop IO spec 4.1, 4.2, 4.4).

On 2026-12-18 note1's SYNC answered nothing for ~5 minutes after a relaunch:
the sweep globbed the whole RUNS tree and read every record's .prg three
times, all on the loop, on a cold page cache.
"""

import asyncio
import pathlib
import threading
import time

import pytest

import helao.hexagon.adapters.native.sync_driver as sd
from helao.core.models.run_dir import RunDir
from helao.hexagon.tests.sync_fixtures import (
    make_action,
    make_exp_tree,
    make_sync_driver,
    mk_uuid,
    teardown_driver,
)

FINISHED = RunDir.FINISHED.value  # make_sync_driver's save_root is RUNS_ACTIVE


async def _ticks_during(coro, interval=0.005):
    """Run ``coro`` and count how often a 5 ms ticker ran meanwhile."""
    ticks = 0
    done = False

    async def ticker():
        nonlocal ticks
        while not done:
            await asyncio.sleep(interval)
            ticks += 1

    t = asyncio.create_task(ticker())
    try:
        result = await coro
    finally:
        done = True
        await t
    return result, ticks


@pytest.mark.asyncio
async def test_sweep_scan_runs_off_the_event_loop(tmp_path, monkeypatch):
    drv = make_sync_driver(tmp_path, sd.SyncDriver)
    try:
        make_action(make_exp_tree(tmp_path, FINISHED, mk_uuid(1)), 0)
        seen = []
        real = sd.meta_glob

        def recording(*a, **k):
            seen.append(threading.get_ident())
            return real(*a, **k)

        monkeypatch.setattr(sd, "meta_glob", recording)
        await teardown_driver(drv)  # workers off: only the sweep runs
        await drv.finish_pending(actions_first=True)
        assert seen and threading.get_ident() not in seen, "sweep globbed on the loop"
    finally:
        await teardown_driver(drv)


@pytest.mark.asyncio
async def test_loop_answers_while_the_sweep_scans(tmp_path, monkeypatch):
    drv = make_sync_driver(tmp_path, sd.SyncDriver)
    try:
        make_action(make_exp_tree(tmp_path, FINISHED, mk_uuid(1)), 0)
        real = sd.meta_glob

        def slow(*a, **k):
            time.sleep(0.1)  # a cold page cache through bindfs
            return real(*a, **k)

        monkeypatch.setattr(sd, "meta_glob", slow)
        await teardown_driver(drv)
        _, ticks = await _ticks_during(drv.finish_pending(actions_first=True))
        assert ticks >= 10, f"event loop ran only {ticks} ticks during the scan"
    finally:
        await teardown_driver(drv)


@pytest.mark.asyncio
async def test_sweep_reads_each_prg_once(tmp_path, monkeypatch):
    drv = make_sync_driver(tmp_path, sd.SyncDriver)
    try:
        exp_yml = make_exp_tree(tmp_path, FINISHED, mk_uuid(1))
        acts = [make_action(exp_yml, i) for i in range(3)]
        records = [exp_yml, *acts]
        for p in records:
            p.with_suffix(".prg").write_text("synced: false\n", encoding="utf-8")
        reads = []
        real = pathlib.Path.read_text

        def counting(self, *a, **k):
            if self.suffix == ".prg":
                reads.append(self.name)
            return real(self, *a, **k)

        monkeypatch.setattr(pathlib.Path, "read_text", counting)
        await teardown_driver(drv)
        await drv.finish_pending(actions_first=True)
        assert sorted(reads) == sorted(p.with_suffix(".prg").name for p in records)
        assert drv.task_queue.qsize() == len(records)
    finally:
        await teardown_driver(drv)


@pytest.mark.asyncio
async def test_sweep_yields_between_records(tmp_path):
    drv = make_sync_driver(tmp_path, sd.SyncDriver)
    try:
        exp_yml = make_exp_tree(tmp_path, FINISHED, mk_uuid(1), ext=".json")
        for i in range(20):
            make_action(exp_yml, i, ext=".json")
        await teardown_driver(drv)
        ticks = 0
        seen = []

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.005)
                ticks += 1

        async def slow_enqueue(upath, rank=0, rank_limit=-5, prg_state=None):
            seen.append(ticks)
            time.sleep(0.01)  # blocking, never awaits: like a cold .prg read

        drv.enqueue_yml = slow_enqueue  # type: ignore[method-assign]
        t = asyncio.create_task(ticker())
        try:
            await drv.finish_pending(actions_first=True)
        finally:
            t.cancel()
        assert len(seen) == 21
        assert seen[-1] > seen[0], "sweep held the loop from first enqueue to last"
    finally:
        await teardown_driver(drv)


def test_prg_state_matches_the_two_predicates(tmp_path):
    from helao.helpers.run_state import (
        _prg_is_complete,
        _prg_is_quarantined,
        _prg_state,
    )

    cases = {
        "done": "synced: true\n",
        "open": "synced: false\n",
        "legacy": "s3: true\napi: true\n",
        "parked": "synced: false\nquarantine:\n  quarantined_at: '2026-12-01'\n",
        "released": "synced: false\nquarantine:\n  quarantined_at: null\n",
    }
    for name, text in cases.items():
        p = tmp_path / f"{name}.prg"
        p.write_text(text, encoding="utf-8")
        assert _prg_state(p) == (_prg_is_complete(p), _prg_is_quarantined(p)), name
    assert _prg_state(tmp_path / "missing.prg") == (False, False)


def _journal_dirs(tmp_path):
    from helao.core.models.helaodirs import HelaoDirs

    return HelaoDirs(
        root=tmp_path,
        save_root=tmp_path / "RUNS",
        process_root=tmp_path / "PROCESSES",
        states_root=tmp_path / "STATES",
    )


CFG = {"aws_bucket": "b", "max_tasks": 1}


@pytest.mark.asyncio
async def test_journal_recovery_runs_off_the_event_loop(tmp_path, monkeypatch):
    seen = []

    def slow_recover(self):
        time.sleep(0.3)  # a rebuild walks the whole run tree
        seen.append(threading.get_ident())

    monkeypatch.setattr(sd.SyncDriver, "_recover_run_journal", slow_recover)

    async def build():
        drv = sd.SyncDriver(dict(CFG), _journal_dirs(tmp_path))
        await drv._journal_ready
        return drv

    drv, ticks = await _ticks_during(build())
    try:
        assert seen and threading.get_ident() not in seen
        assert ticks >= 10, f"event loop ran only {ticks} ticks during recovery"
    finally:
        await teardown_driver(drv)


@pytest.mark.asyncio
async def test_enqueue_waits_for_journal_recovery(tmp_path, monkeypatch):
    state = {"recovered": False}

    def slow_recover(self):
        time.sleep(0.3)
        state["recovered"] = True

    monkeypatch.setattr(sd.SyncDriver, "_recover_run_journal", slow_recover)
    drv = sd.SyncDriver(dict(CFG), _journal_dirs(tmp_path))
    try:
        # Shutdown cancels the workers while they wait on recovery; that must
        # not cancel the shared future (Review Focus 5).
        await asyncio.sleep(0.05)  # let every worker reach the recovery await
        for t in drv.syncer_loops.values():
            t.cancel()
        await asyncio.sleep(0)
        assert not drv._journal_ready.cancelled()
        exp_yml = make_exp_tree(tmp_path, "RUNS", mk_uuid(1), ext=".json")
        act = make_action(exp_yml, 0, ext=".json")
        at_journal = []
        drv._journal = lambda p, s: at_journal.append(state["recovered"])  # type: ignore[method-assign]
        await drv.enqueue_yml(act, 0)
        assert at_journal == [True]
        assert not drv._journal_ready.cancelled()
    finally:
        await teardown_driver(drv)


@pytest.mark.asyncio
async def test_cancelled_enqueue_leaves_recovery_running(tmp_path, monkeypatch):
    def slow_recover(self):
        time.sleep(0.3)

    monkeypatch.setattr(sd.SyncDriver, "_recover_run_journal", slow_recover)
    drv = sd.SyncDriver(dict(CFG), _journal_dirs(tmp_path))
    try:
        exp_yml = make_exp_tree(tmp_path, "RUNS", mk_uuid(1), ext=".json")
        act = make_action(exp_yml, 0, ext=".json")
        waiter = asyncio.create_task(drv.enqueue_yml(act, 0))
        await asyncio.sleep(0.05)
        waiter.cancel()
        await asyncio.sleep(0)
        assert not drv._journal_ready.cancelled()
    finally:
        await teardown_driver(drv)


@pytest.mark.asyncio
async def test_already_synced_record_leaves_the_working_set(tmp_path):
    """A record enqueued after it shipped (stale sweep state) must not stay
    UNSYNCED in the journal: the "already synced" return closes it out."""
    drv = sd.SyncDriver(dict(CFG), _journal_dirs(tmp_path))
    try:
        await drv._journal_ready
        exp_yml = make_exp_tree(tmp_path, "RUNS", mk_uuid(1), ext=".json")
        act = make_action(exp_yml, 0, ext=".json")
        act.with_suffix(".prg").write_text("synced: true\n", encoding="utf-8")
        drv._journal(act, sd.UNSYNCED)
        assert drv.run_journal.working_set()
        assert await drv.sync_yml(act) is True
        assert drv.run_journal.working_set() == {}
    finally:
        await teardown_driver(drv)
