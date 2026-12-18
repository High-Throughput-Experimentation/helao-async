# Off-Loop IO Phase 2 (record writes, queue persistence, ANA, finish hooks) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** ORCH, every action host and ANA stay responsive while they write records, data headers, queue pickles and `.prg` sidecars, read the ANA journal, or construct legacy finish-hook processors: that work runs in worker threads. The five sync-`def` queue routes that touched live orchestrator state from Starlette's threadpool run on the loop.

**Architecture:** `NativeMetaFileWriter._write_meta_atomic` takes a text or a record dict. It serialises, stages and renames in one `asyncio.to_thread` call, under a per-path `asyncio.Lock` held across that call. Record snapshots (`get_act().clean_dict()`, `record_dict()`) stay on the loop. `QueuePersister` gains `aexport_queues`/`aimport_queues`: the payload is built and live objects are deep-copied on the loop, and `pickle.dump`/`pickle.load` run in a thread. Servers call these async versions; the sync ones stay for tests and tools. ANA, the hook adapters and the post-finish chain move their blocking calls into `to_thread`.

**Tech Stack:** Python 3.14, asyncio (`asyncio.to_thread` only), pytest + pytest-asyncio.

**Spec:** `docs/superpowers/specs/2026-12-18-off-loop-io-design.md` (Phase 2 = sections 6, 7, 8; the rule in section 3; risks in section 12). Style exemplar: `docs/superpowers/plans/2026-12-18-off-loop-io-phase1.md`.

## Open questions — defaults taken

The owner pre-authorized execution. Where the spec leaves a choice open, this plan takes the safest default shown. Each entry gives the cost if the default is wrong.

1. **`write_file_nowait` stays synchronous (spec conflict).** Spec 6 says its "whole-payload write" moves into `to_thread`. It is a sync method by contract: `DataSinkPort.write_file_nowait` returns the path. Its only production caller is the hte PAL driver (`helao/deploy/hte/servers/pal/pal_driver.py:671`), which writes an empty body plus a one-line header. Making it async would change the port and a separate repo to move a few bytes. Default: leave it. Cost if wrong: one tiny file write per PAL job stays on the loop.
2. **The writer stops calling back through `self.base._write_meta_atomic`.** The record writes now pass a dict, not text. The host delegators (`ActionHost._write_meta_atomic`, `_PostHocBase._write_meta_atomic`) only forward to the writer, and nothing overrides them. Default: the writer calls its own `_write_meta_atomic` and the delegators stay. Cost if wrong: a future host override of `_write_meta_atomic` would be skipped by record writes.
3. **No deep copy of record dicts.** Spec 6 asks whether `clean_dict` shares mutable containers with the live model. It does not. `get_act()` is `ActionModel.model_validate(self.model_dump())` (`helao/helpers/premodels.py:409-411`), and `HelaoDict._serialize_item` returns a fresh container for every mutable type (`helao/core/helaodict.py:60-117`). Default: no copy; Task 1 pins this with a test. Cost if wrong: a torn record if a future serializer shares a container. That test would catch an in-place mutation.
4. **Queue export deep-copies more than the spec lists.** Spec 6 names `globalstatusmodel` and the three histories. `active_exp`, `last_exp`, `active_seq`, `last_seq` and `parked_head_action` are live models too. Default: copy them all on the loop. Cost if wrong: loop CPU proportional to the active sequence at each export. Exports are rare: a stop with non-empty queues, shutdown, the route.
5. **The sync `export_queues`/`import_queues` stay** on `OrchHost` and `QueuePersister`. About twenty existing tests, the golden master and `unit_test_orch_queues` call them. Default: keep them; servers call the new async versions. Cost if wrong: a future server-side caller might pick the sync one. `helao/hexagon/app/CLAUDE.md` says not to (Task 6).
6. **Only the five routes spec 6 names become `async def`:** `/export_queues`, `/import_queues`, `/get_histories`, `/get_history_page`, `/get_queue_object`. Other sync-`def` orchestrator routes read or mutate live state the same way, for example `/drop_experiment_inds`, `/drop_experiment_range`, `/set_step_flag`, `/global_status`, `/latest_action_uuids` and the `list_*` routes (`orch_host.py:491-686`, `:1275-1354`). Default: leave them (spec scope). Cost if wrong: the same threadpool race remains on those routes; it is a follow-up.
7. **The history routes now serialise their response on the loop.** FastAPI serialises a coroutine endpoint's return value on the loop, up to 3 × 1000 history entries here. Default: accept, because correct beats racy. Cost if wrong: a few ms of loop time per `/get_histories` call.
8. **ANA recovery reads every journal entry of a pass in one thread call**, including entries past the `analysis_recovery_max_per_startup` cap, which the old loop never opened. Default: accept. The reads are off the loop, and the cap governs enqueues, not reads. Cost if wrong: at the 8802 entries measured at a station, a few seconds of thread IO per pass.
9. **ANA removes dropped journal entries in one batch after the pass.** Default: accept. Cost if wrong: if an exception escapes mid-pass, those entries are dropped and alerted again on the next pass.
10. **`.prg` writes in the post-finish chain are not snapshotted.** The `Progress` is local to one `sync_yml` pass (`sync_driver.py:1928-1960`). The chain awaits each hook, so nothing mutates `prog.dict` while the write thread runs. A deep copy of ruamel containers is quadratic (`helaodict.py:122-132`). Default: `await asyncio.to_thread(prog.write_dict)` with no copy. Cost if wrong: a hook that left a background task mutating `prg.dict` could tear a `.prg`.
11. **`interpolation.json` is dropped, not relocated (Task 7, hte repo).** Spec 8 lists this fix as out of scope for the parent repo; the caller asked for it as Phase 2. No code in any checked-out repo reads the file. `generate_interpolation_function` has no output directory in scope. Default: stop writing it, and update the hte processors README catalog. Cost if wrong: anyone reading the cwd file by hand for debugging loses it, though concurrent runs already clobbered it.
12. **Shared scaler JSON: no change.** At HEAD, every scaler write in the private deployment goes through an atomic stage-and-replace `save()`. Locate it with `grep -rln "def save" helao/deploy/*/servers/calc/spectrum_utils.py`. Default: no task. Cost if wrong: none known. The spec's finding predates that code.
13. **No private-deployment tasks.** The private deployment's hispec hooks are `HloPostProcessor` subclasses. Locate them with `grep -rl "class PostProcess(HloPostProcessor)" helao/deploy/*/processors/`. Their large reads (constructor `meta_glob`, `process()`) all run inside the adapter, which Task 5 moves wholly into the thread. Cost if wrong: none; Task 5's test covers the adapter.
14. **MicroOrch's own writer is not moved** (`helao/core/runners/micro_orch.py:1464`). Spec 6 names ORCH and action hosts, and runners are short-lived processes. Cost if wrong: a runner's record writes stay on its own loop.
15. **One shared default executor** (spec 12). No dedicated executor. Cost if wrong: thread-pool starvation under a long pre-finish hook; spec 12 names the upgrade.

## Global Constraints

- Repo: `/mnt/STORAGE/repos/helao/helao-async`, branch `unstable`. Every git call uses `git -C <absolute repo path>`.
- Offload idiom: `await asyncio.to_thread(...)` only. No new executor, no new wrapper module.
- Snapshot live state on the loop; only the copy crosses into the thread. Writes that must land before the next step are awaited before it. Same-file writes are serialised with a per-path `asyncio.Lock` held across the thread call. `RunStateJournal.append` stays on the loop.
- `encoding="utf-8"` on every text open/read/write.
- Never touch `/mnt/wd4` or any other `/mnt` network mount. Tests use `tmp_path` only.
- Public repo: never name private deployments in tracked parent-repo files. The hte deployment is public and may be named.
- Plan-authored tests must be falsifiable. Each test step says why the test fails against current code. A guard test that already passes says so and gives its mutation check.
- Test command: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest <files> -q -p no:cacheprovider`, run from the repo root.
- Formatting: run `.helao-env/.pixi/envs/default/bin/python -m black <changed files>` right before each commit. `helao/hexagon/adapters/native/sync_driver.py` is `force-exclude`d in `pyproject.toml`; this plan does not edit it.
- Commit trailers, on every commit:
  ```
  Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
  Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh
  ```
- Commits happen on the main thread only, in the repo that owns the files. No push until the owner approves.

## Review Focus

1. **A Windows target held open by a reader:** the rename must still be retried with backoff, now inside the thread, and the record must land with no staging file left behind. Covered in Task 1 (`test_a_busy_target_is_retried_in_the_worker`).
2. **Two overlapping writes to one record:** the act file is written at open and at finish, and the seq file at each experiment finish and at E-STOP. The file must hold the later snapshot. Covered in Task 1 (`test_overlapping_writes_land_in_snapshot_order`).
3. **A live record mutated while its write is in flight:** the file must hold the values at snapshot time. Covered in Task 1 (`test_a_mutation_after_the_snapshot_does_not_reach_the_file`).
4. **Orchestrator status changing while a queue export pickles:** the pickle must hold the state at export time. Covered in Task 3 (`test_export_pickles_a_snapshot_not_the_live_status`).
5. **An unreadable `queues.pck` at startup, through the new async import:** it must still be quarantined, and the orchestrator must start with empty queues. Covered in Task 3 (`test_an_unreadable_pck_is_still_quarantined_by_the_async_import`).

---

## Before Task 1: capture the baseline

- [ ] **Step 0.1: Start the full sweep on the untouched tree (background command 1)**

```bash
D="${CLAUDE_JOB_DIR:-/mnt/STORAGE/repos/helao/helao-async/.omc/state}/offloop-p2"; mkdir -p "$D"
( cd /mnt/STORAGE/repos/helao/helao-async && PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python run_tests.py --json "$D/baseline.json" > "$D/baseline.log" 2>&1; echo $? > "$D/baseline.done" )
```

- [ ] **Step 0.2: Watch for the marker file (background command 2, started separately)**

```bash
D="${CLAUDE_JOB_DIR:-/mnt/STORAGE/repos/helao/helao-async/.omc/state}/offloop-p2"
for i in $(seq 1 720); do [ -f "$D/baseline.done" ] && break; sleep 15; done; echo "rc=$(cat "$D/baseline.done" 2>/dev/null || echo TIMEOUT)"; tail -5 "$D/baseline.log"
```

Expected: the watcher fires with `rc=` and a summary tail. Record the FAIL/TIMEOUT set from `baseline.json`. Known pre-existing failures: `test_reflex_bundle::test_server_links_hidden_in_hub_bundle`, `test_reflex_plate_photo` (x6), one private-deployment E-STOP parity test. Task 1 may start while the sweep runs; rerun any sweep file that collided with an edit.

---

### Task 1: Record writes off the loop, per-path lock (spec 6, `NativeMetaFileWriter`, `write_plan_once`)

**Files:**
- Modify: `helao/hexagon/adapters/native/meta_writer.py` (imports :26-46; `_write_meta_atomic` :82-103; the calls at :128-130, :189, :212, :229, :242)
- Modify: `helao/helpers/plan_io.py` (`write_plan_once` :11-26)
- Modify: `helao/hexagon/app/action_host.py` (`_write_meta_atomic` docstring :474-484 only)
- Create: `helao/hexagon/tests/test_record_write_off_loop.py`

**Regression set:** `helao/hexagon/tests/test_native_meta_writer.py`, `helao/core/tests/test_artifact_hash_sites.py`, `helao/core/tests/test_artifact_hash_gate.py`, `helao/core/tests/test_plan_sidecar.py`, `helao/hexagon/tests/test_native_artifact_store.py`, `helao/core/tests/test_storage_format.py`, `helao/hexagon/tests/test_posthoc_writer.py`, `helao/core/tests/test_micro_orch_stop.py`, `helao/hexagon/tests/test_estop_finish_race.py`, `helao/hexagon/tests/test_plan_write_estop_window.py`, `helao/hexagon/tests/test_estop_clear_race.py`, `helao/hexagon/tests/test_estop_fixes.py`.

**Interfaces:**
- Consumes: `helao.helpers.meta_io._replace_when_free(src, dst, timeout=5.0)` (sync retry on `PermissionError`, `meta_io.py:72-85`); `staging_path` from `helao.helpers.file_utils`.
- Produces:
  - `NativeMetaFileWriter._write_meta_atomic(self, output_file: str, output: str | dict) -> None` (async). A dict is serialised in the thread with `dumps_meta(output, output_file)`: YAML for a `.yml` target, JSON otherwise.
  - `meta_writer._write_atomic_blocking(output_file: str, output: str | dict) -> None`, blocking.
  - `meta_writer._PATH_LOCKS: weakref.WeakValueDictionary[str, asyncio.Lock]`.
  - `write_plan_once` keeps its signature. It now calls `write_atomic(path, text)` with text it serialised in a thread.

- [ ] **Step 1: Write the failing tests**

Create `helao/hexagon/tests/test_record_write_off_loop.py`:

```python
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
    out_dir = os.path.join(
        str(base.helaodirs.save_root), str(action.action_output_dir)
    )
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/hexagon/tests/test_record_write_off_loop.py -q -p no:cacheprovider`
Expected:
- 3 FAILED:
  - `test_record_dump_and_replace_run_off_the_event_loop` with `record dumped on the loop`: the writer calls `dumps_meta` on the loop, at `meta_writer.py:129/189/212`.
  - `test_a_busy_target_is_retried_in_the_worker`: `aiofiles` cannot `write` a dict, so `TypeError`.
  - `test_plan_sidecar_is_serialised_off_the_event_loop` with `plan dumped on the loop`.
- 2 passed: the ordering and mutation guards. Today's code serialises on the loop, so it keeps order by blocking.
- Mutation check after Step 4: delete the `async with lock:` line in `_write_meta_atomic` (dedent its body) and rerun `-k snapshot_order`. Expected: FAILED (`'first' == 'second'`). Restore the line.

- [ ] **Step 3: Implement**

In `helao/hexagon/adapters/native/meta_writer.py`, replace the imports

```python
import os
from typing import Optional
from uuid import UUID

import aiofiles
```

with

```python
import asyncio
import os
import weakref
from typing import Optional
from uuid import UUID
```

and replace

```python
from helao.helpers.file_utils import replace_when_free, staging_path
from helao.helpers.premodels import Action, Experiment, Sequence
from helao.helpers.meta_io import dumps_meta, resolve_meta_path
```

with

```python
from helao.helpers.file_utils import staging_path
from helao.helpers.premodels import Action, Experiment, Sequence
from helao.helpers.meta_io import _replace_when_free, dumps_meta, resolve_meta_path
```

After the `_event` function, add:

```python
#: One lock per record path, held across the worker-thread write, so two
#: writes to one file land in the order they were snapshotted (off-loop IO
#: spec section 3). Weak values: a lock lives only while a write holds or
#: waits on it.
_PATH_LOCKS: "weakref.WeakValueDictionary[str, asyncio.Lock]" = (
    weakref.WeakValueDictionary()
)


def _write_atomic_blocking(output_file: str, output) -> None:
    """Serialise ``output`` (text, or a record dict) and stage-then-replace it.

    Runs in a worker thread, so a large record's JSON/YAML dump, the staging
    write and the rename stay off the event loop (off-loop IO spec section 6).
    The rename is retried for up to 30 s while Windows holds the target open
    (the syncer reading a record mid-rewrite, uvis4 2026-09-28).
    """
    text = output if isinstance(output, str) else dumps_meta(output, output_file)
    if not text.endswith("\n"):
        text += "\n"
    os.makedirs(os.path.dirname(output_file), exist_ok=True)
    tmp_file = staging_path(output_file)
    try:
        with open(tmp_file, "w", encoding="utf-8") as f:
            f.write(text)
        _replace_when_free(tmp_file, output_file, timeout=30.0)
    except BaseException:
        if os.path.exists(tmp_file):
            os.remove(tmp_file)
        raise
```

Replace the whole `_write_meta_atomic` method (:82-103) with:

```python
    async def _write_meta_atomic(self, output_file: str, output) -> None:
        """Atomically write ``output`` (text, or a dict to serialise) to ``output_file``.

        Meta writers (``write_act``/``write_exp``/``write_seq``) can be driven
        concurrently for the same file -- e.g. a driver polling loop and the
        action loop both reaching ``finish()``, or a manual action's ``myinit``
        racing its ``finish_manual_action``. A plain ``"w+"`` truncate-then-write
        from two coroutines interleaves at the same offset and yields a torn
        meta file, and a reader (syncer/move_dir) or a crash mid-write can also
        observe a truncated file. Writing to a unique temp file in the same
        directory and ``os.replace()``-ing it in makes the swap atomic.

        The serialisation, staging write and rename run in one worker thread,
        under a per-path lock held across it, so the last *snapshot* wins, not
        the last thread to finish (off-loop IO spec sections 3 and 6).
        """
        lock = _PATH_LOCKS.setdefault(output_file, asyncio.Lock())
        async with lock:
            await asyncio.to_thread(_write_atomic_blocking, output_file, output)
```

In `write_act`, replace

```python
            await self.base._write_meta_atomic(
                str(target), dumps_meta(output_dict, target)
            )
```

with

```python
            await self._write_meta_atomic(str(target), output_dict)
```

In `write_exp` and `write_seq`, replace each

```python
        await self.base._write_meta_atomic(str(target), dumps_meta(output_dict, target))
```

with

```python
        await self._write_meta_atomic(str(target), output_dict)
```

In `write_seq_plan` and `write_exp_plan`, replace each `self.base._write_meta_atomic,` with `self._write_meta_atomic,`.

In `helao/helpers/plan_io.py`, add `import asyncio` above `from pathlib import Path`, and replace

```python
    target.parent.mkdir(parents=True, exist_ok=True)
    await write_atomic(str(target), dumps_meta(payload, target))
```

with

```python
    target.parent.mkdir(parents=True, exist_ok=True)
    # Serialised in a worker: off-loop IO spec section 6.
    text = await asyncio.to_thread(dumps_meta, payload, target)
    await write_atomic(str(target), text)
```

In `helao/hexagon/app/action_host.py`, replace the `_write_meta_atomic` docstring (:475-483) with:

```python
        """Atomically write ``output_str`` to ``output_file``.

        Underscore-prefixed but NOT internal: it is part of the host's
        contract (``posthoc_writer`` mirrors it, and the orchestrator member
        contract counts it). Its absence once made every ``write_act`` raise
        AttributeError inside a caught block -- the action returned 200 and
        left no meta file. The writer's own record writes call
        ``meta_writer._write_meta_atomic`` directly, passing the record dict so
        it is serialised off the loop (off-loop IO spec section 6).
        """
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/hexagon/tests/test_record_write_off_loop.py helao/hexagon/tests/test_native_meta_writer.py helao/core/tests/test_artifact_hash_sites.py helao/core/tests/test_artifact_hash_gate.py helao/core/tests/test_plan_sidecar.py helao/hexagon/tests/test_native_artifact_store.py helao/core/tests/test_storage_format.py helao/hexagon/tests/test_posthoc_writer.py helao/core/tests/test_micro_orch_stop.py helao/hexagon/tests/test_estop_finish_race.py helao/hexagon/tests/test_plan_write_estop_window.py helao/hexagon/tests/test_estop_clear_race.py helao/hexagon/tests/test_estop_fixes.py -q -p no:cacheprovider`
Expected: all passed. Then run the Step 2 mutation check.

- [ ] **Step 5: Commit**

```bash
cd /mnt/STORAGE/repos/helao/helao-async
.helao-env/.pixi/envs/default/bin/python -m black helao/hexagon/adapters/native/meta_writer.py helao/helpers/plan_io.py helao/hexagon/app/action_host.py helao/hexagon/tests/test_record_write_off_loop.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/hexagon/adapters/native/meta_writer.py helao/helpers/plan_io.py helao/hexagon/app/action_host.py helao/hexagon/tests/test_record_write_off_loop.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "fix(records): serialise and write record files in a worker thread, one lock per path

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh"
```

---

### Task 2: Data-file headers off the loop (spec 6, `data_file.py`)

**Files:**
- Modify: `helao/hexagon/adapters/native/data_file.py` (imports :32; `log_data_set_output_file` :294-295; `write_file` :391-392)
- Test: `helao/hexagon/tests/test_native_data_file.py` (append)

**Regression set:** `helao/hexagon/tests/test_native_data_file.py`, `helao/hexagon/tests/test_native_data_stream.py`, `helao/hexagon/tests/test_action_session_port.py`, `helao/core/tests/test_storage_format.py`, `helao/core/tests/test_artifact_hash_gate.py`.

**Interfaces:**
- Consumes: `helao.helpers.meta_io.write_meta(path, d) -> Path` (blocking, atomic), looked up through the module global `data_file.write_meta` at call time, which existing tests patch (`test_stream_open_registers_file_only_after_header_write`).
- Produces: no signature change. `write_file_nowait` is unchanged (Open question 1).

- [ ] **Step 1: Write the failing test**

Add `import threading` to the imports of `helao/hexagon/tests/test_native_data_file.py`, then append:

```python
@pytest.mark.asyncio
async def test_data_headers_are_written_off_the_event_loop(tmp_path, monkeypatch):
    """Spec 6: the X.meta.json header write ran on the action host's loop."""
    from helao.hexagon.adapters.native import data_file

    seen = []
    real = data_file.write_meta

    def rec(path, d):
        seen.append(threading.get_ident())
        return real(path, d)

    monkeypatch.setattr(data_file, "write_meta", rec)
    _, active, dflt = _native_active(tmp_path)
    active.file_conn_dict[dflt].params.hloheader.epoch_ns = 1
    await active.log_data_set_output_file(file_conn_key=dflt)
    await active.file_conn_dict[dflt].file.close()
    await active.write_file(
        output_str='{"a": 1}',
        file_type="x_helao__file",
        filename="one.jsonl",
        file_group=HloFileGroup.helao_files,
        header={"k": 1},
    )
    assert len(seen) == 2
    assert threading.get_ident() not in seen, "data header written on the loop"
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/hexagon/tests/test_native_data_file.py -q -p no:cacheprovider -k off_the_event_loop`
Expected: 1 FAILED with `data header written on the loop`. Both `write_meta` calls run synchronously in the coroutines today.

- [ ] **Step 3: Implement**

In `helao/hexagon/adapters/native/data_file.py`, add `import asyncio` above `import os`.

In `log_data_set_output_file`, replace

```python
            if header:
                write_meta(data_sibling(output_file, HEADER_SUFFIX), header)
            header = ""
```

with

```python
            if header:
                # Off the loop (off-loop IO spec section 6); the header dict is
                # hloheader.clean_dict(), a fresh copy.
                await asyncio.to_thread(
                    write_meta, data_sibling(output_file, HEADER_SUFFIX), header
                )
            header = ""
```

In `write_file`, replace

```python
            if header:
                write_meta(data_sibling(output_file, HEADER_SUFFIX), header)
            async with aiofiles.open(output_file, mode="a+", encoding="utf-8") as f:
```

with

```python
            if header:
                await asyncio.to_thread(
                    write_meta, data_sibling(output_file, HEADER_SUFFIX), header
                )
            async with aiofiles.open(output_file, mode="a+", encoding="utf-8") as f:
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/hexagon/tests/test_native_data_file.py helao/hexagon/tests/test_native_data_stream.py helao/hexagon/tests/test_action_session_port.py helao/core/tests/test_storage_format.py helao/core/tests/test_artifact_hash_gate.py -q -p no:cacheprovider`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
cd /mnt/STORAGE/repos/helao/helao-async
.helao-env/.pixi/envs/default/bin/python -m black helao/hexagon/adapters/native/data_file.py helao/hexagon/tests/test_native_data_file.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/hexagon/adapters/native/data_file.py helao/hexagon/tests/test_native_data_file.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "fix(data): write X.meta.json headers in a worker thread

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh"
```

---

### Task 3: Queue export/import off the loop; the five queue routes on it (spec 6)

Read `helao/hexagon/app/CLAUDE.md` first. This task touches `orch_host.py` and `orch_effects.py`, and the `parked_head_action` export rule there must hold.

**Files:**
- Modify: `helao/hexagon/app/orch_persist.py` (imports :30; `export_queues` :129-168; `import_queues` :260-356)
- Modify: `helao/hexagon/app/orch_host.py` (delegations :465-471; routes :495-503 and :633-661; startup :1498-1503; shutdown :1549-1553)
- Modify: `helao/hexagon/app/orch_effects.py` (`ExportQueuesCmd` branch :341-347)
- Modify (test fakes the effect now reaches by the new name): `helao/hexagon/tests/test_orch_effects.py` :128-130, `helao/hexagon/tests/test_ingestion.py` :425-426, `helao/hexagon/tests/test_orch_stops_polling_on_shutdown.py` :43-45 and :117-146
- Create: `helao/hexagon/tests/test_queue_io_off_loop.py`

**Regression set:** `helao/hexagon/tests/test_queue_persistence_port.py`, `helao/hexagon/tests/test_restore_loop_flags.py`, `helao/hexagon/tests/test_adapters_misc.py`, `helao/hexagon/tests/test_orch_effects.py`, `helao/hexagon/tests/test_ingestion.py`, `helao/hexagon/tests/test_orch_stops_polling_on_shutdown.py`, `helao/core/tests/test_orch_queue_paging.py`, `helao/hexagon/tests/test_orch_queue_roundtrip.py`, `helao/core/tests/test_orch_dispatch_golden_master.py`, `helao/hexagon/tests/test_orch_host_member_coverage.py`, `helao/hexagon/tests/test_estop_finish_race.py`, `helao/hexagon/tests/test_estop_clear_race.py`, `helao/hexagon/tests/test_plan_write_estop_window.py`; plus `run_unit_tests.py` (`unit_test_orch_queues`, `unit_test_orch_lifecycle`).

**Interfaces:**
- Consumes: `StatePersistencePort.export_queues(payload, timestamp_pck) -> str`, `.load_queues(pck_path) -> (str, Optional[dict])` and `.archive_consumed(path)`, all blocking (`helao/hexagon/ports/auxiliary.py:29-35`).
- Produces:
  - `QueuePersister._payload(self) -> dict` (built on the loop; `parked_head_action` deep-copied).
  - `QueuePersister.export_queues(self, timestamp_pck=False) -> str` (sync, unchanged result).
  - `async QueuePersister.aexport_queues(self, timestamp_pck: bool = False) -> str`.
  - `QueuePersister._apply_loaded(self, save_path: str, queue_dict: Optional[dict], pck_path: Optional[str]) -> str`.
  - `QueuePersister.import_queues(self, pck_path=None) -> str` (sync, unchanged).
  - `async QueuePersister.aimport_queues(self, pck_path: Optional[str] = None) -> str`.
  - `async OrchHost.aexport_queues(self, timestamp_pck: bool = False) -> str` and `async OrchHost.aimport_queues(self, pck_path: Optional[str] = None) -> str`.
  - `orch_persist._LIVE_PAYLOAD_KEYS: tuple[str, ...]`.
  - The routes `/export_queues`, `/import_queues`, `/get_queue_object`, `/get_histories` and `/get_history_page` are `async def`. Wire shape unchanged.

- [ ] **Step 1: Write the failing tests**

Create `helao/hexagon/tests/test_queue_io_off_loop.py`:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/hexagon/tests/test_queue_io_off_loop.py -q -p no:cacheprovider`
Expected: 6 FAILED.
- Four with `AttributeError: 'OrchHost' object has no attribute 'aexport_queues'` (or `aimport_queues`).
- `test_queue_routes_run_on_the_event_loop` with `sync def routes run in Starlette's threadpool: [all five]`.
- `test_queue_routes_answer_the_same_payloads` with `TypeError: object str can't be used in 'await' expression`.

- [ ] **Step 3: Implement `QueuePersister`**

In `helao/hexagon/app/orch_persist.py`, add `import asyncio` above `from copy import deepcopy`. After `_EXPERIMENT_LINK_FIELDS`, add:

```python
# Payload values that are live objects the loop keeps mutating. ``seq``/``exp``
# /``act`` come from ``list(zdeque)``, which already yields fresh unpickled
# copies; the parked head is copied in ``_payload``. Everything here is copied
# on the loop before the pickle runs in a worker (off-loop IO spec 3, 6).
_LIVE_PAYLOAD_KEYS = (
    "active_exp",
    "last_exp",
    "active_seq",
    "last_seq",
    "globalstatusmodel",
    "action_history",
    "experiment_history",
    "sequence_history",
)
```

Replace the whole `export_queues` method (:129-168) with:

```python
    def _payload(self) -> dict:
        """The ``queues.pck`` payload, built on the loop from live state."""
        orch = self.orch
        acts = list(orch.action_dq)
        if orch.parked_head_action is not None:
            # A live object (the head parked on its start condition); copied
            # so an off-loop pickle never reads it mid-mutation.
            acts.insert(0, deepcopy(orch.parked_head_action))
        queue_dict = {
            "schema": QUEUE_PCK_SCHEMA,
            "seq": list(orch.sequence_dq),
            "exp": list(orch.experiment_dq),
            "act": acts,
            "active_exp": orch.active_experiment,
            "last_exp": orch.last_experiment,
            "active_seq": orch.active_sequence,
            "last_seq": orch.last_sequence,
            "active_counter": orch.active_seq_exp_counter,
            "last_act": orch.last_action_uuid,
            "last_dispatched_act": orch.last_dispatched_action_uuid,
            "globalstatusmodel": orch.globalstatusmodel,
            "action_history": list(orch.action_history.items()),
            "experiment_history": list(orch.experiment_history.items()),
            "sequence_history": list(orch.sequence_history.items()),
        }
        if orch.active_run_id is not None:
            queue_dict["active_run_id"] = orch.active_run_id
        return queue_dict

    def export_queues(self, timestamp_pck: bool = False) -> str:
        """Pickle the deques, active/last sequence and experiment, and histories under ``STATES/``.

        Blocking. A server calls :meth:`aexport_queues`; this stays for tests
        and tools. Stamps :data:`QUEUE_PCK_SCHEMA` into the payload so
        :meth:`import_queues` can decline a layout it cannot restore. The port
        writes the file; when ``timestamp_pck`` is set it also prunes the
        timestamped series to :data:`TIMESTAMPED_EXPORT_RETENTION` files.

        Args:
            timestamp_pck: When True, embed a timestamp in the pickle filename.

        Returns:
            Filesystem path of the written pickle file.
        """
        return self.orch.hexagon_wiring.state_persistence.export_queues(
            self._payload(), timestamp_pck
        )

    async def aexport_queues(self, timestamp_pck: bool = False) -> str:
        """:meth:`export_queues` with the pickle, file write and prune in a worker.

        The payload is built and its live objects deep-copied here, on the
        loop; only the copy crosses into the thread (off-loop IO spec 3, 6).
        """
        payload = self._payload()
        for key in _LIVE_PAYLOAD_KEYS:
            payload[key] = deepcopy(payload[key])
        store = self.orch.hexagon_wiring.state_persistence
        return await asyncio.to_thread(store.export_queues, payload, timestamp_pck)
```

Replace the head of `import_queues` (:260-274, from `def import_queues` through `return save_path` under `if queue_dict is None:`) with:

```python
    def import_queues(self, pck_path: Optional[str] = None) -> str:
        """Restore deques/active/last state from a previously exported pickle.

        Blocking. A server calls :meth:`aimport_queues`; this stays for tests
        and tools.

        Args:
            pck_path: Optional explicit path to the pickle; defaults to
                ``<root>/STATES/queues.pck``.

        Returns:
            The path that was loaded (or attempted).
        """
        store = self.orch.hexagon_wiring.state_persistence
        save_path, queue_dict = store.load_queues(pck_path)
        return self._apply_loaded(save_path, queue_dict, pck_path)

    async def aimport_queues(self, pck_path: Optional[str] = None) -> str:
        """:meth:`import_queues` with the file read and unpickle in a worker.

        Re-appending into the deques stays on the loop (off-loop IO spec 6).
        """
        store = self.orch.hexagon_wiring.state_persistence
        save_path, queue_dict = await asyncio.to_thread(store.load_queues, pck_path)
        return self._apply_loaded(save_path, queue_dict, pck_path)

    def _apply_loaded(
        self, save_path: str, queue_dict: Optional[dict], pck_path: Optional[str]
    ) -> str:
        """Apply a loaded payload to the live orchestrator, on the loop."""
        orch = self.orch
        if queue_dict is None:
            return save_path
```

Leave the rest of the old body (the schema check through the final `return save_path`) unchanged under `_apply_loaded`, with one exception. Replace `store.archive_consumed(save_path)` with `orch.hexagon_wiring.state_persistence.archive_consumed(save_path)`, because `store` is no longer a local there.

- [ ] **Step 4: Implement the host, routes, effect and test fakes**

In `helao/hexagon/app/orch_host.py`, after `import_queues` (:469-471), add:

```python
    async def aexport_queues(self, timestamp_pck: bool = False) -> str:
        """``export_queues`` with the pickle and file write in a worker thread."""
        return await self.queue_persister.aexport_queues(timestamp_pck=timestamp_pck)

    async def aimport_queues(self, pck_path: Optional[str] = None) -> str:
        """``import_queues`` with the file read and unpickle in a worker thread."""
        return await self.queue_persister.aimport_queues(pck_path)
```

Replace the two routes at :495-503 with:

```python
        # async def: a plain def runs in Starlette's threadpool, where it read
        # and (import) replaced live queue state with no lock (spec 6).
        @self.post("/export_queues", tags=["private"])
        async def export_queues(timestamp_pck: bool = False):
            """Pickle all three queues to STATES."""
            return await self.aexport_queues(timestamp_pck)

        @self.post("/import_queues", tags=["private"])
        async def import_queues(pck_path: _Optional[str] = None):
            """Restore all three queues from a pickle."""
            return await self.aimport_queues(pck_path)
```

At :633-661, change `def get_queue_object(`, `def get_histories(` and `def get_history_page(` to `async def ...`. Leave the bodies and docstrings as they are. Above `@self.post("/get_queue_object", ...)`, add the comment line `# async def: read live queues/histories on the loop, never from a worker (spec 6).`

In the startup handler (:1498-1503), replace `self.import_queues()` with `await self.aimport_queues()`. In `orch_shutdown` (:1552), replace `export_path = self.export_queues(timestamp_pck=False)` with `export_path = await self.aexport_queues(timestamp_pck=False)`.

In `helao/hexagon/app/orch_effects.py` (:346), replace `orch.export_queues(timestamp_pck=cmd.timestamped)` with `await orch.aexport_queues(timestamp_pck=cmd.timestamped)`.

Test fakes. The effect and shutdown now call `aexport_queues`, so each fake gets that name:

- `helao/hexagon/tests/test_orch_effects.py:128`: `def export_queues(self, timestamp_pck: bool = False):` becomes `async def aexport_queues(self, timestamp_pck: bool = False):`. Keep the body, so the existing `"export_queues:True"` assertion still pins the call.
- `helao/hexagon/tests/test_ingestion.py:425`: `def export_queues(` becomes `async def aexport_queues(`; the body stays.
- `helao/hexagon/tests/test_orch_stops_polling_on_shutdown.py:43`: `def export_queues(self, timestamp_pck=False):` becomes `async def aexport_queues(self, timestamp_pck=False):`.
- `helao/hexagon/tests/test_orch_stops_polling_on_shutdown.py:117`: `def export_queues(self, timestamp_pck=False):` becomes `async def aexport_queues(self, timestamp_pck=False):`, and its last line `return QueuePersister(orch).export_queues(timestamp_pck)` becomes `return await QueuePersister(orch).aexport_queues(timestamp_pck)`.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/hexagon/tests/test_queue_io_off_loop.py helao/hexagon/tests/test_queue_persistence_port.py helao/hexagon/tests/test_restore_loop_flags.py helao/hexagon/tests/test_adapters_misc.py helao/hexagon/tests/test_orch_effects.py helao/hexagon/tests/test_ingestion.py helao/hexagon/tests/test_orch_stops_polling_on_shutdown.py helao/core/tests/test_orch_queue_paging.py helao/hexagon/tests/test_orch_queue_roundtrip.py helao/core/tests/test_orch_dispatch_golden_master.py helao/hexagon/tests/test_orch_host_member_coverage.py helao/hexagon/tests/test_estop_finish_race.py helao/hexagon/tests/test_estop_clear_race.py helao/hexagon/tests/test_plan_write_estop_window.py -q -p no:cacheprovider`
Expected: all passed.

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python run_unit_tests.py`
Expected: exit code 0, with `orch_queues` and `orch_lifecycle` reported as passing.

Mutation check: in `aexport_queues`, comment out the `for key in _LIVE_PAYLOAD_KEYS:` loop and rerun `-k snapshot_not_the_live`. Expected: FAILED (`estopped`). Restore the loop.

- [ ] **Step 6: Commit**

```bash
cd /mnt/STORAGE/repos/helao/helao-async
.helao-env/.pixi/envs/default/bin/python -m black helao/hexagon/app/orch_persist.py helao/hexagon/app/orch_host.py helao/hexagon/app/orch_effects.py helao/hexagon/tests/test_queue_io_off_loop.py helao/hexagon/tests/test_orch_effects.py helao/hexagon/tests/test_ingestion.py helao/hexagon/tests/test_orch_stops_polling_on_shutdown.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/hexagon/app/orch_persist.py helao/hexagon/app/orch_host.py helao/hexagon/app/orch_effects.py helao/hexagon/tests/test_queue_io_off_loop.py helao/hexagon/tests/test_orch_effects.py helao/hexagon/tests/test_ingestion.py helao/hexagon/tests/test_orch_stops_polling_on_shutdown.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "fix(orch): pickle queues in a worker thread; queue routes run on the loop

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh"
```

---

### Task 4: ANA journal and batch loader off the loop (spec 7)

**Files:**
- Modify: `helao/core/drivers/data/analysis_driver.py` (new module helper after `remove_journal_entry` :459-466; `recover_journal` :799, :809-902; `idle_drain` :1001, :1013; `batch_calc` :1270-1282)
- Create: `helao/core/tests/test_analysis_off_loop.py`

**Regression set:** `helao/core/tests/test_analysis_recovery.py`, `helao/core/tests/test_sequence_path_alias.py`, `helao/core/tests/test_deploy_fallbacks.py`, `helao/deploy/base/tests/test_sync_port_wiring.py`.

**Interfaces:**
- Consumes: the module functions `list_journal_entries`, `read_journal_entry`, `remove_journal_entry`, `journal_entry_path`, looked up as module globals at call time, which the tests patch.
- Produces: `analysis_driver._read_journal_pass(journal_dir: str, names: list) -> list[tuple[str, str, Optional[dict], bool]]` (`name, path, entry, target_exists`), blocking. No public signature change. `enqueue_calc`'s `journal_write` stays on the loop (spec 7).

- [ ] **Step 1: Write the failing tests**

Create `helao/core/tests/test_analysis_off_loop.py`:

```python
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
        monkeypatch, "list_journal_entries", "read_journal_entry", "remove_journal_entry"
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_analysis_off_loop.py -q -p no:cacheprovider`
Expected: 3 FAILED.
- `zip indexed on the loop`: `batch_calc` builds `LocalLoader` inline at :1272.
- `journal read on the loop`: `read_journal_entry` runs inline at :820.
- `journal listed on the loop`: `_journal_signature` runs inline at :1001.

- [ ] **Step 3: Implement**

In `helao/core/drivers/data/analysis_driver.py`, after `remove_journal_entry`, add:

```python
def _read_journal_pass(journal_dir: str, names: list) -> list:
    """Read each named entry and check its target. Blocking: run in a thread.

    One worker call per recovery pass (off-loop IO spec 7). Returns
    ``(name, path, entry, target_exists)`` per name, in order.
    """
    out = []
    for name in names:
        path = journal_entry_path(journal_dir, name)
        entry = read_journal_entry(path)
        target = str((entry or {}).get("target") or "")
        out.append((name, path, entry, bool(target) and os.path.exists(target)))
    return out
```

In `recover_journal`, replace `names = list_journal_entries(self.journal_dir)` (:799) with:

```python
        names = await asyncio.to_thread(list_journal_entries, self.journal_dir)
```

Replace

```python
        loaders: dict = {}
        prepared: set = set()
        for index, name in enumerate(names):
```

with

```python
        loaders: dict = {}
        prepared: set = set()
        # Every entry is read and its target checked in one worker call; the
        # loop only classifies (off-loop IO spec 7). Open question 8.
        reads = await asyncio.to_thread(_read_journal_pass, self.journal_dir, names)
        to_remove: list = []
        for index, (name, path, entry, target_exists) in enumerate(reads):
```

Inside that loop, delete these two lines, since `path` and `entry` now come from the tuple:

```python
            path = journal_entry_path(self.journal_dir, name)
            entry = read_journal_entry(path)
```

Then replace

```python
            if not os.path.exists(target):
```

with

```python
            if not target_exists:
```

and in that branch replace `remove_journal_entry(path)` with `to_remove.append(path)`.

After the loop ends, before `message = (`, add:

```python
        if to_remove:
            await asyncio.to_thread(lambda: [remove_journal_entry(p) for p in to_remove])
```

In `idle_drain`, replace `names = self._journal_signature()` with `names = await asyncio.to_thread(self._journal_signature)`, and `self._barren_journal = self._journal_signature()` with `self._barren_journal = await asyncio.to_thread(self._journal_signature)`.

In `batch_calc`, replace

```python
        local_loader = LocalLoader(sequence_path)
        for puuid in analysis_class.select_process_uuids(local_loader):
```

with

```python
        def _index_and_select():
            # Indexing the zip and selecting processes read the whole record:
            # one worker call, as recover_journal does (off-loop IO spec 7).
            loader = LocalLoader(sequence_path)
            return loader, list(analysis_class.select_process_uuids(loader))

        local_loader, puuids = await asyncio.to_thread(_index_and_select)
        for puuid in puuids:
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_analysis_off_loop.py helao/core/tests/test_analysis_recovery.py helao/core/tests/test_sequence_path_alias.py helao/core/tests/test_deploy_fallbacks.py helao/deploy/base/tests/test_sync_port_wiring.py -q -p no:cacheprovider`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
cd /mnt/STORAGE/repos/helao/helao-async
.helao-env/.pixi/envs/default/bin/python -m black helao/core/drivers/data/analysis_driver.py helao/core/tests/test_analysis_off_loop.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/core/drivers/data/analysis_driver.py helao/core/tests/test_analysis_off_loop.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "fix(ana): read the journal and index records in worker threads

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh"
```

---

### Task 5: Hook adapter constructors and post-finish `.prg` writes off the loop (spec 8)

**Files:**
- Modify: `helao/core/hooks/loader.py` (`HloPostProcessorHook.run` :51-57, `MetaProcessorHook.run` :68-69)
- Modify: `helao/core/hooks/postfinish.py` (imports :21; the five `prog.write_dict()` calls :44, :64, :73, :87, :95)
- Create: `helao/core/tests/test_hooks_off_loop.py`

**Regression set:** `helao/core/tests/test_hooks_loader.py`, `helao/core/tests/test_hooks_prefinish.py`, `helao/core/tests/test_hooks_postfinish.py`, `helao/core/tests/test_hooks_config.py`, `helao/core/tests/test_sync_postfinish_chain.py`, `helao/core/tests/test_sync_postfinish_golden.py`, `helao/core/tests/test_sync_quarantine.py`, `helao/core/tests/test_s3_upload_parquet_failure.py`.

**Interfaces:**
- Consumes: `HloPostProcessor(action, save_root)` and `MetaProcessor(meta, core)` (`helao/helpers/processors.py:34`, `:78`); `Progress.write_dict(self, new_dict=None)` (`sync_driver.py:1148`).
- Produces: no signature change. The chain still runs hooks in order, and each `.prg` write is awaited before the next step.

- [ ] **Step 1: Write the failing tests**

Create `helao/core/tests/test_hooks_off_loop.py`:

```python
"""Finish-hook IO off the event loop (off-loop IO spec 8).

The legacy adapters built the processor on the loop. HloPostProcessor's
constructor globs the experiment and sequence dirs, and the hispec hooks read
large files there. The post-finish chain also wrote the .prg on the loop
between hooks.
"""

import threading
from types import SimpleNamespace

import pytest

import helao.hexagon.adapters.native.sync_driver as native_mod
from helao.core.hooks.loader import HloPostProcessorHook, MetaProcessorHook
from helao.core.hooks.postfinish import run_postfinish_chain
from helao.core.tests.test_hooks_postfinish import _Hook, _prog, _syncer
from helao.helpers.processors import HloPostProcessor, MetaProcessor


def _ctx(tmp_path):
    return SimpleNamespace(
        record=SimpleNamespace(files=["old"]),
        server=SimpleNamespace(helaodirs=SimpleNamespace(save_root=str(tmp_path))),
    )


@pytest.mark.asyncio
async def test_hlo_processor_is_built_and_run_off_the_event_loop(tmp_path):
    seen = {}

    class _Proc(HloPostProcessor):
        def __init__(self, action, save_root):
            seen["init"] = threading.get_ident()
            self.files = ["new"]

        def process(self):
            seen["process"] = threading.get_ident()
            return self.files

    ctx = _ctx(tmp_path)
    await HloPostProcessorHook(_Proc).run(ctx)  # type: ignore[arg-type]
    assert ctx.record.files == ["new"]
    assert threading.get_ident() not in seen.values(), "processor built on the loop"


@pytest.mark.asyncio
async def test_meta_processor_is_built_and_run_off_the_event_loop(tmp_path):
    seen = {}

    class _Proc(MetaProcessor):
        def __init__(self, meta, core):
            seen["init"] = threading.get_ident()
            self.meta = meta

        def process(self):
            seen["process"] = threading.get_ident()
            self.meta.touched = True

    ctx = _ctx(tmp_path)
    await MetaProcessorHook(_Proc).run(ctx)  # type: ignore[arg-type]
    assert ctx.record.touched is True
    assert threading.get_ident() not in seen.values(), "processor built on the loop"


@pytest.mark.asyncio
async def test_postfinish_prg_writes_run_off_the_event_loop(tmp_path, monkeypatch):
    seen = []
    real = native_mod.Progress.write_dict

    def rec(self, new_dict=None):
        seen.append(threading.get_ident())
        return real(self, new_dict)

    syncer = _syncer({"a": _Hook()}, {"a": {"*": None}})
    prog = _prog(tmp_path, native_mod)
    monkeypatch.setattr(native_mod.Progress, "write_dict", rec)
    assert await run_postfinish_chain(syncer, prog, opts={}) is True
    assert native_mod.Progress(prog.prg).dict["synced"] is True
    assert seen and threading.get_ident() not in seen, ".prg written on the loop"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_hooks_off_loop.py -q -p no:cacheprovider`
Expected: 3 FAILED.
- 2 with `processor built on the loop`: the constructors run at `loader.py:56` and `:69`, on the loop.
- 1 with `.prg written on the loop`.

- [ ] **Step 3: Implement**

In `helao/core/hooks/loader.py`, replace

```python
        save_root = str(ctx.server.helaodirs.save_root)
        processor = self.cls(ctx.record, save_root)
        ctx.record.files = await asyncio.to_thread(processor.process)
```

with

```python
        save_root = str(ctx.server.helaodirs.save_root)
        # The constructor globs the experiment and sequence dirs (meta_glob),
        # so it runs in the worker with process() (off-loop IO spec 8).
        ctx.record.files = await asyncio.to_thread(
            lambda: self.cls(ctx.record, save_root).process()
        )
```

and replace

```python
        await asyncio.to_thread(self.cls(ctx.record, ctx.server).process)
```

with

```python
        await asyncio.to_thread(lambda: self.cls(ctx.record, ctx.server).process())
```

In `helao/core/hooks/postfinish.py`, add `import asyncio` above `from datetime import datetime`, and add this paragraph to the end of the module docstring:

```
Each ``.prg`` write runs in a worker thread and is awaited before the next
step, so the chain keeps its order (off-loop IO spec 8). ``prog`` is local to
one ``sync_yml`` pass and nothing mutates it while a write is in flight, so
no snapshot is taken (a deep copy of ruamel containers is quadratic).
```

Replace each of the five `prog.write_dict()` calls in `run_postfinish_chain` (:44, :64, :73, :87, :95) with `await asyncio.to_thread(prog.write_dict)`, keeping each line's indentation.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_hooks_off_loop.py helao/core/tests/test_hooks_loader.py helao/core/tests/test_hooks_prefinish.py helao/core/tests/test_hooks_postfinish.py helao/core/tests/test_hooks_config.py helao/core/tests/test_sync_postfinish_chain.py helao/core/tests/test_sync_postfinish_golden.py helao/core/tests/test_sync_quarantine.py helao/core/tests/test_s3_upload_parquet_failure.py -q -p no:cacheprovider`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
cd /mnt/STORAGE/repos/helao/helao-async
.helao-env/.pixi/envs/default/bin/python -m black helao/core/hooks/loader.py helao/core/hooks/postfinish.py helao/core/tests/test_hooks_off_loop.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/core/hooks/loader.py helao/core/hooks/postfinish.py helao/core/tests/test_hooks_off_loop.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "fix(hooks): build legacy processors and write .prg sidecars in worker threads

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh"
```

---

### Task 6: Docs and full sweep (parent repo)

**Files:**
- Modify: `helao/hexagon/adapters/native/CLAUDE.md` (append after the "startup sweep runs off the loop" block)
- Modify: `helao/hexagon/app/CLAUDE.md` (append one paragraph at the end)

- [ ] **Step 1: Append to `helao/hexagon/adapters/native/CLAUDE.md`**

```markdown
**Record writes run off the loop, one at a time per file.**
- `NativeMetaFileWriter._write_meta_atomic` takes the text or the record dict. The JSON/YAML dump, the staging write and the rename run in one `asyncio.to_thread` call. The rename is retried for up to 30 s while Windows holds the target open.
- A per-path `asyncio.Lock` (`_PATH_LOCKS`) is held across that call, so overlapping writes to one record land in snapshot order, not thread-finish order.
- The snapshot (`get_act().clean_dict()`, `record_dict()`) is taken on the loop and shares no container with the live model, so it is not copied again.
- Data headers (`X.meta.json`) and the post-finish chain's `.prg` writes also run in threads. `write_file_nowait` stays synchronous by contract.
- Spec: `docs/superpowers/specs/2026-12-18-off-loop-io-design.md`.
```

- [ ] **Step 2: Append to `helao/hexagon/app/CLAUDE.md`**

```markdown
**Servers export and import queues with `aexport_queues`/`aimport_queues`.** Those deep-copy the live payload on the loop, then pickle or unpickle in a worker thread; deque re-appends stay on the loop. The sync `export_queues`/`import_queues` remain for tests and tools only: called from a server they block the loop. A route that reads or mutates live orchestrator state must be `async def`. A plain `def` runs in Starlette's threadpool, with no lock against the loop (`/export_queues`, `/import_queues` and the history/queue-object routes were, until off-loop IO phase 2).
```

- [ ] **Step 3: Run the full sweep and compare with the baseline (two background commands)**

```bash
# command 1
D="${CLAUDE_JOB_DIR:-/mnt/STORAGE/repos/helao/helao-async/.omc/state}/offloop-p2"
( cd /mnt/STORAGE/repos/helao/helao-async && PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python run_tests.py --json "$D/after.json" > "$D/after.log" 2>&1; echo $? > "$D/after.done" )
```

```bash
# command 2 (watcher)
D="${CLAUDE_JOB_DIR:-/mnt/STORAGE/repos/helao/helao-async/.omc/state}/offloop-p2"
for i in $(seq 1 720); do [ -f "$D/after.done" ] && break; sleep 15; done; echo "rc=$(cat "$D/after.done" 2>/dev/null || echo TIMEOUT)"
```

When it fires:

```bash
D="${CLAUDE_JOB_DIR:-/mnt/STORAGE/repos/helao/helao-async/.omc/state}/offloop-p2"
/mnt/STORAGE/repos/helao/helao-async/.helao-env/.pixi/envs/default/bin/python - "$D/baseline.json" "$D/after.json" <<'EOF'
import json, sys
bad = {"FAIL", "TIMEOUT"}
b, a = (json.load(open(p, encoding="utf-8")) for p in sys.argv[1:3])
new = sorted(f for f, v in a.items() if v in bad and b.get(f) not in bad)
print("new failures:", new or "none")
EOF
```

Expected: `new failures: none`. A file new in the list is a regression; rerun it alone before deciding.

- [ ] **Step 4: Commit**

```bash
git -C /mnt/STORAGE/repos/helao/helao-async add helao/hexagon/adapters/native/CLAUDE.md helao/hexagon/app/CLAUDE.md
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "docs: off-loop record writes and queue persistence

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh"
```

---

## Group B: hte deployment repo (separate nested repository)

`helao/deploy/hte` is its own public git repository, cloned in place and invisible to the parent's `git status`. Commit there with `git -C /mnt/STORAGE/repos/helao/helao-async/helao/deploy/hte`. Before committing, check that its branch is the one checked out at plan time (`main`) and that `git status --short` shows only your files (plus the untracked `.omc/`).

No task targets the private deployment; see Open questions 12 and 13.

### Task 7: The HISPEC calibration fit stops writing `interpolation.json` into the working directory (spec 8 finding)

**Files (paths relative to `helao/deploy/hte/`):**
- Modify: `processors/libs/hispec_calibrate_downsample_parquet.py` (`import json` :11; docstring :192-193; the write :264-272)
- Modify: `processors/README.md` (the `interpolation.json` side-file paragraph and table :40-44; the library paragraph :92)
- Create: `tests/test_hispec_interpolation_cwd.py`

**Regression set:** `helao/deploy/hte/tests/test_hispec_downsample.py`, `helao/deploy/hte/tests/test_hispec_drop_late_spectra.py`, `helao/deploy/hte/tests/test_readme_outputs.py`, `helao/core/tests/test_hooks_loader.py` (imports every deployment processor).

**Interfaces:** `generate_interpolation_function(...) -> tuple` keeps its signature and return value; only the side file goes away (Open question 11).

- [ ] **Step 1: Write the failing test**

Create `helao/deploy/hte/tests/test_hispec_interpolation_cwd.py`:

```python
"""The HISPEC sawtooth fit writes nothing into the process's working directory.

It wrote interpolation.json there: a server's cwd, shared by every concurrent
run, read by no code.
"""

import numpy as np
import pandas as pd

from helao.deploy.hte.processors.libs.hispec_calibrate_downsample_parquet import (
    generate_interpolation_function,
    sawtooth2,
)


def test_the_fit_writes_nothing_into_the_working_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    t = np.linspace(0, 19.99, 2000)
    cv = pd.DataFrame(
        {
            "t_s": t,
            "Ewe_V": sawtooth2(t, 0.5, 10.0, 0.0, 0.2),
            "cycle": (t // 10).astype(int),
        }
    )
    fit = generate_interpolation_function(cv, starting_amp=0.5)
    assert len(fit) == 4 and np.isfinite(fit).all()
    assert list(tmp_path.iterdir()) == []
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `cd /mnt/STORAGE/repos/helao/helao-async && PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/deploy/hte/tests/test_hispec_interpolation_cwd.py -q -p no:cacheprovider`
Expected: 1 FAILED. `interpolation.json` is listed in `tmp_path`.

- [ ] **Step 3: Implement**

In `processors/libs/hispec_calibrate_downsample_parquet.py`:
- delete `import json` (line 11; it has no other use);
- in the docstring, replace the two lines

```
    Also writes the fitted parameters to ``interpolation.json`` and
    optionally renders a comparison plot.
```

with

```
    Optionally renders a comparison plot.
```

- replace

```python
    interpolation = (amplitude_fit, period_fit, phase_fit, offset_fit)
    interpol_write = {
        "amplitude": amplitude_fit,
        "period": period_fit,
        "phase": phase_fit,
        "offset": offset_fit,
    }
    # write to JSON
    with open("interpolation.json", "w", encoding="utf-8") as f:
        json.dump(interpol_write, f)
    return interpolation
```

with

```python
    # interpolation.json used to be written here, into the process's working
    # directory: shared by concurrent runs and read by nothing.
    return (amplitude_fit, period_fit, phase_fit, offset_fit)
```

In `processors/README.md`, delete the paragraph starting `Side file (local only, not registered): the calibration library writes \`interpolation.json\`` and the three-line table that follows it (`| file | format |...`, the `|---|` line, and the `interpolation.json` row). Then replace `so through that caller the only file it writes is \`interpolation.json\` (documented above).` with `so through that caller it writes no file.`

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd /mnt/STORAGE/repos/helao/helao-async && PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/deploy/hte/tests/test_hispec_interpolation_cwd.py helao/deploy/hte/tests/test_hispec_downsample.py helao/deploy/hte/tests/test_hispec_drop_late_spectra.py helao/deploy/hte/tests/test_readme_outputs.py helao/core/tests/test_hooks_loader.py -q -p no:cacheprovider`
Expected: all passed.

- [ ] **Step 5: Commit (in the hte repo)**

```bash
H=/mnt/STORAGE/repos/helao/helao-async/helao/deploy/hte
git -C "$H" branch --show-current   # expect: main
git -C "$H" status --short          # expect: the three files below, plus ?? .omc/
/mnt/STORAGE/repos/helao/helao-async/.helao-env/.pixi/envs/default/bin/python -m black "$H/processors/libs/hispec_calibrate_downsample_parquet.py" "$H/tests/test_hispec_interpolation_cwd.py"
git -C "$H" add processors/libs/hispec_calibrate_downsample_parquet.py processors/README.md tests/test_hispec_interpolation_cwd.py
git -C "$H" commit -m "fix(hispec): stop writing interpolation.json into the working directory

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh"
```

No push: a push to the hte default branch deploys through note1's autopull. It waits for the owner.
