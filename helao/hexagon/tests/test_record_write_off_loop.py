"""Record writes off the event loop (off-loop IO spec sections 3 and 6).

ORCH rewrites a growing -seq record at every experiment finish, and every
action host writes its -act record at open and at finish. The JSON/YAML dump,
the staging write and the rename used to run on the server's loop.
"""

import asyncio
import os
import threading
import time

import pytest

import helao.helpers.plan_io as plan_io
import helao.hexagon.adapters.native.meta_writer as mw
from helao.helpers.meta_io import read_meta
from helao.hexagon.tests.native_fixtures import make_base, mk_action


def _act_file(base, action) -> str:
    out_dir = os.path.join(str(base.helaodirs.save_root), str(action.action_output_dir))
    (name,) = [f for f in os.listdir(out_dir) if f.endswith("-act.json")]
    return os.path.join(out_dir, name)


@pytest.mark.asyncio
async def test_record_dump_and_replace_run_off_the_event_loop(tmp_path, monkeypatch):
    base = make_base(str(tmp_path / "RUNS_ACTIVE"))
    action = mk_action(save_act=True)
    dumps, replaces = [], []
    real_dumps, real_replace = mw.dumps_meta, os.replace

    def rec_dumps(d, path=None):
        dumps.append(threading.get_ident())
        return real_dumps(d, path)

    def rec_replace(src, dst):
        replaces.append(threading.get_ident())
        return real_replace(src, dst)

    monkeypatch.setattr(mw, "dumps_meta", rec_dumps)
    monkeypatch.setattr(os, "replace", rec_replace)
    await base.write_act(action)
    await base.write_exp(action)
    await base.write_seq(action)
    loop_thread = threading.get_ident()
    assert len(dumps) == 3 and loop_thread not in dumps, "record dumped on the loop"
    assert replaces and loop_thread not in replaces, "record renamed on the loop"


@pytest.mark.asyncio
async def test_overlapping_writes_land_in_snapshot_order(tmp_path, monkeypatch):
    """Spec 3: two writes to one path land in the order they were snapshotted."""
    base = make_base(str(tmp_path / "RUNS_ACTIVE"))
    action = mk_action(save_act=True)
    real = mw.dumps_meta
    calls = []

    def slow_first(d, path=None):
        calls.append(d.get("action_comment"))
        if len(calls) == 1:
            time.sleep(0.3)  # the older snapshot is still being serialised
        return real(d, path)

    monkeypatch.setattr(mw, "dumps_meta", slow_first)
    action.action_comment = "first"
    first = asyncio.create_task(base.write_act(action))
    await asyncio.sleep(0)  # `first` snapshots and enters its worker thread
    action.action_comment = "second"
    await base.write_act(action)
    await first
    assert read_meta(_act_file(base, action))["action_comment"] == "second"


@pytest.mark.asyncio
async def test_a_mutation_after_the_snapshot_does_not_reach_the_file(
    tmp_path, monkeypatch
):
    """Open question 3: clean_dict shares no container with the live model."""
    base = make_base(str(tmp_path / "RUNS_ACTIVE"))
    action = mk_action(save_act=True)
    action.action_params = {"n": 1}
    real = mw.dumps_meta

    def slow(d, path=None):
        time.sleep(0.2)
        return real(d, path)

    monkeypatch.setattr(mw, "dumps_meta", slow)
    task = asyncio.create_task(base.write_act(action))
    await asyncio.sleep(0)
    action.action_params["n"] = 2  # in place, on the loop, mid-write
    await task
    assert read_meta(_act_file(base, action))["action_params"] == {"n": 1}


@pytest.mark.asyncio
async def test_a_busy_target_is_retried_in_the_worker(tmp_path, monkeypatch):
    """A Windows reader holding the target open: the rename is retried in the
    thread (uvis4 2026-09-28), and no staging file is left behind."""
    real = os.replace
    fails = []

    def flaky(src, dst):
        if len(fails) < 2:
            fails.append(threading.get_ident())
            raise PermissionError("in use")
        return real(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    base = make_base(str(tmp_path / "RUNS_ACTIVE"))
    target = str(tmp_path / "sub" / "260909.091017525964-act.json")
    await base.meta_writer._write_meta_atomic(target, {"a": 1})
    assert len(fails) == 2 and threading.get_ident() not in fails
    assert read_meta(target) == {"a": 1}
    assert not [p for p in os.listdir(tmp_path / "sub") if p.endswith(".tmp")]


@pytest.mark.asyncio
async def test_plan_sidecar_is_serialised_off_the_event_loop(tmp_path, monkeypatch):
    base = make_base(str(tmp_path / "RUNS_ACTIVE"))
    action = mk_action()
    seen = []
    real = plan_io.dumps_meta

    def rec(d, path=None):
        seen.append(threading.get_ident())
        return real(d, path)

    monkeypatch.setattr(plan_io, "dumps_meta", rec)
    name = await base.write_seq_plan(action)
    seq_dir = os.path.join(
        str(base.helaodirs.save_root), str(action.get_sequence_dir())
    )
    assert os.path.exists(os.path.join(seq_dir, name))
    assert seen and threading.get_ident() not in seen, "plan dumped on the loop"


@pytest.mark.asyncio
async def test_cancelled_write_cannot_land_after_a_newer_one(tmp_path, monkeypatch):
    """The path lock is held until the worker thread ends, even on cancel."""
    base = make_base(str(tmp_path / "RUNS_ACTIVE"))
    action = mk_action(save_act=True)
    real = mw.dumps_meta
    calls = []

    def slow_first(d, path=None):
        calls.append(1)
        if len(calls) == 1:
            time.sleep(0.5)
        return real(d, path)

    monkeypatch.setattr(mw, "dumps_meta", slow_first)
    action.action_comment = "stale"
    first = asyncio.create_task(base.write_act(action))
    await asyncio.sleep(0.05)  # first is inside its worker thread
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    action.action_comment = "newer"
    await base.write_act(action)
    await asyncio.sleep(0.8)  # let any orphaned thread finish
    assert read_meta(_act_file(base, action))["action_comment"] == "newer"
