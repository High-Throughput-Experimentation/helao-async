"""SYNC startup sweep: the day-complete index (off-loop IO spec 4.3, 4.4)."""

import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import helao.hexagon.adapters.native.sync_driver as sd
from helao.hexagon.tests.sync_fixtures import make_sync_driver, teardown_driver

OLD = time.time() - 5 * 86400
DONE = "synced: true\n"
OPEN = "synced: false\n"
PARKED = "synced: false\nquarantine:\n  quarantined_at: '2026-12-01T00:00:00'\n"


def _record(d: Path, stamp: str, kind: str, prg) -> Path:
    p = d / f"{stamp}-{kind}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{}\n", encoding="utf-8")
    if prg is not None:
        p.with_suffix(".prg").write_text(prg, encoding="utf-8")
    return p


def _day(runs: Path, day: str, act_prg=DONE) -> Path:
    seq_dir = runs / "2026" / day / "120000__s"
    _record(seq_dir, "261201.120000000000", "seq", DONE)
    exp_dir = seq_dir / "120001__e"
    _record(exp_dir, "261201.120001000000", "exp", DONE)
    _record(exp_dir / "0__0__S__a", "261201.120002000000", "act", act_prg)
    return runs / "2026" / day


def _age(day: Path) -> None:
    os.utime(day, (OLD, OLD))


def _driver(tmp_path: Path):
    drv = sd.SyncDriver.__new__(sd.SyncDriver)
    drv.helaodirs = SimpleNamespace(save_root=tmp_path / "RUNS")  # type: ignore[assignment]
    drv.day_index_path = tmp_path / "STATES" / "sync_days_SYNC.json"
    drv._scans_running = 0  # __init__ is skipped
    drv._scans_lock = threading.Lock()
    drv._shutdown_event = threading.Event()
    return drv


def _tree(tmp_path: Path) -> Path:
    """Two old complete days, one old day with a pending action, one recent day."""
    runs = tmp_path / "RUNS"
    for day, prg in (("1201", DONE), ("1202", DONE), ("1203", OPEN)):
        _age(_day(runs, day, prg))
    _day(runs, "1217")  # complete, but inside the age floor
    return runs


def _index(drv) -> dict:
    return json.loads(drv.day_index_path.read_text(encoding="utf-8"))


def _prg_reads(monkeypatch) -> list:
    reads = []
    real = sd._prg_state

    def counting(prg):
        reads.append(Path(prg))
        return real(prg)

    monkeypatch.setattr(sd, "_prg_state", counting)
    return reads


def _days_read(reads, runs: Path) -> set:
    return {p.relative_to(runs).parts[1] for p in reads}


def test_first_sweep_indexes_only_old_complete_days(tmp_path):
    _tree(tmp_path)
    drv = _driver(tmp_path)
    found = drv._sweep_scan(True)
    assert set(_index(drv)) == {"2026/1201", "2026/1202"}
    assert [Path(p).parts[-5] for p, _ in found["act"]] == ["1203"]


def test_second_sweep_opens_no_prg_under_indexed_days(tmp_path, monkeypatch):
    runs = _tree(tmp_path)
    drv = _driver(tmp_path)
    drv._sweep_scan(True)
    reads = _prg_reads(monkeypatch)
    found = drv._sweep_scan(True)
    assert _days_read(reads, runs) == {"1203", "1217"}
    assert [Path(p).parts[-5] for p, _ in found["act"]] == ["1203"]


def test_a_new_sequence_folder_rescans_its_day(tmp_path, monkeypatch):
    runs = _tree(tmp_path)
    drv = _driver(tmp_path)
    drv._sweep_scan(True)
    _record(runs / "2026" / "1201" / "130000__late", "261201.130000000000", "seq", OPEN)
    reads = _prg_reads(monkeypatch)
    found = drv._sweep_scan(True)
    assert "1201" in _days_read(reads, runs)
    assert [Path(p).parent.name for p, _ in found["seq"]] == ["130000__late"]
    assert "2026/1201" not in _index(drv)


def test_a_new_experiment_folder_rescans_its_day(tmp_path):
    runs = _tree(tmp_path)
    drv = _driver(tmp_path)
    drv._sweep_scan(True)
    seq_dir = runs / "2026" / "1202" / "120000__s"
    _record(seq_dir / "130001__late", "261202.130001000000", "exp", OPEN)
    found = drv._sweep_scan(True)
    assert [Path(p).parent.name for p, _ in found["exp"]] == ["130001__late"]


def test_a_corrupt_index_means_a_full_scan_and_a_rewrite(tmp_path, monkeypatch):
    runs = _tree(tmp_path)
    drv = _driver(tmp_path)
    drv.day_index_path.parent.mkdir(parents=True)
    drv.day_index_path.write_text("{ not json", encoding="utf-8")
    reads = _prg_reads(monkeypatch)
    drv._sweep_scan(True)
    assert _days_read(reads, runs) == {"1201", "1202", "1203", "1217"}
    assert set(_index(drv)) == {"2026/1201", "2026/1202"}


def test_a_quarantined_record_keeps_its_day_off_the_index(tmp_path):
    _age(_day(tmp_path / "RUNS", "1201", PARKED))
    drv = _driver(tmp_path)
    found = drv._sweep_scan(True)
    assert [q for _, q in found["act"]] == [True]
    assert _index(drv) == {}


def test_an_old_day_with_an_unsynced_record_without_prg_is_not_indexed(tmp_path):
    _age(_day(tmp_path / "RUNS", "1201", act_prg=None))
    drv = _driver(tmp_path)
    found = drv._sweep_scan(True)
    assert len(found["act"]) == 1
    assert _index(drv) == {}


def test_an_unwritable_index_does_not_fail_the_sweep(tmp_path):
    _tree(tmp_path)
    drv = _driver(tmp_path)
    (tmp_path / "afile").write_text("x", encoding="utf-8")
    drv.day_index_path = tmp_path / "afile" / "sync_days_SYNC.json"
    found = drv._sweep_scan(True)
    assert [Path(p).parts[-5] for p, _ in found["act"]] == ["1203"]


def test_a_manual_pass_ignores_the_index(tmp_path, monkeypatch):
    runs = _tree(tmp_path)
    drv = _driver(tmp_path)
    drv._sweep_scan(True)
    before = _index(drv)
    reads = _prg_reads(monkeypatch)
    drv._sweep_scan(False)
    assert "1201" in _days_read(reads, runs)
    assert _index(drv) == before


def test_the_age_floor_is_the_param(tmp_path):
    _tree(tmp_path)
    drv = _driver(tmp_path)
    drv.day_index_min_age_days = 0
    drv._sweep_scan(True)
    assert set(_index(drv)) == {"2026/1201", "2026/1202", "2026/1217"}


@pytest.mark.asyncio
async def test_age_floor_comes_from_the_sync_params(tmp_path):
    drv = make_sync_driver(
        tmp_path, sd.SyncDriver, cfg_extra={"sync_day_index_min_age_days": 0.5}
    )
    try:
        assert drv.day_index_min_age_days == 0.5
        assert drv.day_index_path is None  # only the SYNC server sets it
    finally:
        await teardown_driver(drv)
