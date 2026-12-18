"""Deferred minor fixes to the SYNC startup sweep (off-loop IO review)."""

import asyncio
import os
import threading
import time

import pytest

import helao.hexagon.adapters.native.sync_driver as sd
from helao.core.models.helaodirs import HelaoDirs
from helao.core.models.run_dir import RunDir
from helao.hexagon.tests.sync_fixtures import (
    drain,
    make_action,
    make_exp_tree,
    make_sync_driver,
    mk_uuid,
    teardown_driver,
)

FINISHED = RunDir.FINISHED.value


@pytest.mark.asyncio
async def test_concurrent_finish_pending_scans_one_at_a_time(tmp_path, monkeypatch):
    drv = make_sync_driver(tmp_path, sd.SyncDriver)
    try:
        await teardown_driver(drv)
        live = peak = 0
        lock = threading.Lock()
        real = drv._sweep_scan

        def counting(*a, **k):
            nonlocal live, peak
            with lock:
                live += 1
                peak = max(peak, live)
            time.sleep(0.1)
            try:
                return real(*a, **k)
            finally:
                with lock:
                    live -= 1

        monkeypatch.setattr(drv, "_sweep_scan", counting)
        await asyncio.gather(drv.finish_pending(), drv.finish_pending())
        assert peak == 1, f"{peak} sweep scans ran at once"
    finally:
        await teardown_driver(drv)


@pytest.mark.asyncio
async def test_sweep_skips_dot_directories(tmp_path, monkeypatch):
    drv = make_sync_driver(tmp_path, sd.SyncDriver)
    try:
        await teardown_driver(drv)
        runs = tmp_path / FINISHED
        for d in ("2026/.trash", ".y/1201", "2026/1201"):
            (runs / d).mkdir(parents=True)
        days = []
        real = sd.meta_glob
        monkeypatch.setattr(
            sd, "meta_glob", lambda day, *a, **k: days.append(day) or real(day, *a, **k)
        )
        await drv.finish_pending()
        rel = {d.relative_to(runs).as_posix() for d in days}
        assert rel == {"2026/1201"}, rel
    finally:
        await teardown_driver(drv)


def _journal_dirs(tmp_path):
    return HelaoDirs(
        root=tmp_path,
        save_root=tmp_path / "RUNS",
        process_root=tmp_path / "PROCESSES",
        states_root=tmp_path / "STATES",
    )


CFG = {"aws_bucket": "b", "max_tasks": 1}


@pytest.mark.asyncio
async def test_quarantined_is_empty_while_the_journal_recovers(tmp_path, monkeypatch):
    monkeypatch.setattr(
        sd.SyncDriver, "_recover_run_journal", lambda self: time.sleep(0.3)
    )
    drv = sd.SyncDriver(dict(CFG), _journal_dirs(tmp_path))
    try:

        def corrupt():
            raise ValueError("corrupt journal")

        monkeypatch.setattr(drv.run_journal, "working_set", corrupt)
        assert drv.quarantined() == []
    finally:
        await teardown_driver(drv)


@pytest.mark.asyncio
async def test_pending_work_while_the_journal_recovers(tmp_path, monkeypatch):
    monkeypatch.setattr(
        sd.SyncDriver, "_recover_run_journal", lambda self: time.sleep(0.3)
    )
    drv = sd.SyncDriver(dict(CFG), _journal_dirs(tmp_path))
    try:
        assert drv.has_pending_work()
        assert drv.journal_recovering
        await drv._journal_ready
        assert not drv.journal_recovering
        assert not drv.has_pending_work()
    finally:
        await teardown_driver(drv)


@pytest.mark.asyncio
async def test_pending_work_while_the_sweep_scans(tmp_path, monkeypatch):
    drv = make_sync_driver(tmp_path, sd.SyncDriver)
    try:
        await teardown_driver(drv)
        (tmp_path / FINISHED / "2026" / "1201").mkdir(parents=True)
        real = sd.meta_glob

        def slow(*a, **k):
            time.sleep(0.3)
            return real(*a, **k)

        monkeypatch.setattr(sd, "meta_glob", slow)
        task = asyncio.create_task(drv.finish_pending())
        await asyncio.sleep(0.1)
        assert drv.has_pending_work(), "idle reported mid-scan"
        await task
        assert not drv.has_pending_work()
    finally:
        await teardown_driver(drv)


@pytest.mark.asyncio
async def test_cancelled_sweep_stops_the_scan_thread(tmp_path, monkeypatch):
    drv = make_sync_driver(tmp_path, sd.SyncDriver)
    try:
        await teardown_driver(drv)
        for i in range(30):
            (tmp_path / FINISHED / "2026" / f"{i:04d}").mkdir(parents=True)
        calls = 0
        real = sd.meta_glob

        def slow(*a, **k):
            nonlocal calls
            calls += 1
            time.sleep(0.05)
            return real(*a, **k)

        monkeypatch.setattr(sd, "meta_glob", slow)
        task = asyncio.create_task(drv.finish_pending())
        await asyncio.sleep(0.2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        at_cancel = calls
        await asyncio.sleep(0.6)
        # at most the day already in flight (a few globs); unstopped, the 30 days
        # would take 1.5 s more
        assert calls - at_cancel <= 3, f"scan kept walking after cancel ({calls} globs)"
        assert not drv.has_pending_work()
    finally:
        await teardown_driver(drv)


def test_day_index_write_failure_leaves_no_staging_file(tmp_path, monkeypatch):
    path = tmp_path / "STATES" / "idx.json"

    def boom(*a, **k):
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", boom)
    sd._write_day_index(path, {"a": [1, 2]})
    assert list(path.parent.iterdir()) == []


@pytest.mark.asyncio
async def test_record_parked_after_the_scan_earns_no_strike(tmp_path, monkeypatch):
    drv = make_sync_driver(tmp_path, sd.SyncDriver)
    try:
        act = make_action(make_exp_tree(tmp_path, FINISHED, mk_uuid(1)), 0)
        act.with_suffix(".prg").write_text(
            "synced: false\nquarantine:\n  quarantined_at: '2026-12-01'\n",
            encoding="utf-8",
        )
        strikes = []

        async def strike(*a, **k):
            strikes.append(a)

        def boom(*a, **k):
            raise RuntimeError("would sync")

        monkeypatch.setattr(drv, "_strike", strike)
        monkeypatch.setattr(drv, "get_progress", boom)
        # a sweep scanned it before a worker parked it: stale (False, False)
        await drv.enqueue_yml(act, 0, prg_state=(False, False))
        await drain(drv, timeout=15)
        assert strikes == []
        assert not drv.running_tasks and not drv.task_set
    finally:
        await teardown_driver(drv)


@pytest.mark.asyncio
async def test_quarantine_skip_rejournals_a_stale_unsynced(tmp_path):
    drv = sd.SyncDriver(dict(CFG), _journal_dirs(tmp_path))
    try:
        act = make_action(make_exp_tree(tmp_path, "RUNS", mk_uuid(1)), 0)
        act.with_suffix(".prg").write_text(
            "synced: false\nquarantine:\n  quarantined_at: '2026-12-01'\n",
            encoding="utf-8",
        )
        await drv._journal_ready
        drv._journal(act, sd.QUARANTINED)
        drv._journal(act, sd.UNSYNCED)  # a stale sweep enqueue lands after it
        assert drv.quarantined() == []
        await drv.sync_yml(act)
        assert [q["kind"] for q in drv.quarantined()] == ["action"]
    finally:
        await teardown_driver(drv)
