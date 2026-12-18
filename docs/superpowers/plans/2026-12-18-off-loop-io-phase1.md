# Off-Loop IO Phase 1 (SYNC sweep, day index, S3 body) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** SYNC stays responsive while its startup sweep runs: the scan, legacy resets and journal recovery run in worker threads, each `.prg` is read once, days already known complete are skipped, and the S3 body is built off the loop.

**Architecture:** One new blocking method `SyncDriver._sweep_scan` walks `<year>/<day>` folders, reads each record's `.prg` once through a new `run_state._prg_state`, and maintains `STATES/sync_days_<KEY>.json`. `finish_pending` calls it through `asyncio.to_thread`, passes `(complete, quarantined)` to `enqueue_yml(prg_state=...)`, and yields after every record. `__init__` starts the journal replay as a shielded `to_thread` future that `syncer()` and `enqueue_yml` await. `to_s3` builds the body inside its `to_thread` call.

**Tech Stack:** Python 3.14, asyncio (`asyncio.to_thread` only), pytest + pytest-asyncio.

**Spec:** `docs/superpowers/specs/2026-12-18-off-loop-io-design.md` (Phase 1 = sections 4 and 5).

## Open questions (owner decides; the plan takes the default shown)

1. **One existing test helper changes.** Spec 4.4 says the `finish_pending` tests pass *unchanged*. `test_storage_format.py::_finish_pending_driver` stubs `list_pending` on a bare `__new__` driver and an `enqueue_yml(path, rank=0)` with no other kwargs. The new sweep no longer goes through `list_pending` (that would read every `.prg` a second time), and it passes `prg_state=`. Default: Task 2 moves the helper's stub to `_sweep_scan` and adds `**kw` to its enqueue stub. Both tests' assertions are unchanged.
2. **A journal-recovery exception no longer aborts driver construction.** Today `_recover_run_journal` runs inside `__init__`, so an unexpected exception (anything other than the `ValueError` it already handles) fails the server's startup. In a thread there is no caller to raise to. Default: log `LOGGER.error` with the traceback and keep the journal as found (Task 4).
3. **The index is used only when `omit_manual_exps=True`.** A day whose only unsynced record is a `manual_orch_seq` would otherwise be indexed complete and hidden from an `omit_manual_exps=False` pass. Default: an `omit_manual_exps=False` pass ignores the index and does not rewrite it (Task 3).
4. **`actions_first=False` now reads action and experiment `.prg` files too.** The scan always covers all three kinds, because a day can only be judged complete that way. Results are unchanged; the cost goes up only for that rarely used route parameter. Default: accept.
5. **The age floor is measured on the day folder's mtime only**, as spec 4.3 says, not on its sequence folders. A sequence still running in an old day is protected anyway, because its unfinished records have no complete `.prg` and so keep the day pending. Default: follow the spec literally.

## Global Constraints

- Repo: `/mnt/STORAGE/repos/helao/helao-async`, branch `unstable`. Every git call uses `git -C /mnt/STORAGE/repos/helao/helao-async`.
- Offload idiom: `await asyncio.to_thread(...)` only. No new executor, no new wrapper module.
- `encoding="utf-8"` on every text open/read/write.
- Never touch `/mnt/wd4` or any other `/mnt` network mount. Tests use `tmp_path` only. Never point code at a production root.
- Public repo: never name private deployments (anything under `helao/deploy/*` except `base`, `test`, `hte`) in tracked files.
- Plan-authored tests must be falsifiable: each test step states why it fails against the current code.
- Test command: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest <files> -q -p no:cacheprovider` (run from the repo root).
- Sweep: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python run_tests.py --filter sync`, plus a final full `run_tests.py` compared with the baseline captured before Task 1. Known pre-existing failures: `test_reflex_bundle::test_server_links_hidden_in_hub_bundle`, `test_reflex_plate_photo` (x6), one private-deployment E-STOP parity test.
- Formatting: run `black` on the changed files right before each commit. `helao/hexagon/adapters/native/sync_driver.py` is `force-exclude`d in `pyproject.toml` (black leaves it untouched); do not reformat it by hand.
- Commit trailers, on every commit:
  ```
  Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
  Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh
  ```
- Commits happen on the main thread only. No push until the owner approves.
- Existing tests that must keep passing: `helao/deploy/base/tests/test_sync_server_recovery.py`, `helao/core/tests/test_runs_layout.py`, `helao/core/tests/test_storage_format.py`, `helao/core/tests/test_mixed_tree_readers.py`, `helao/deploy/base/tests/test_prc_colocation.py`, `helao/core/tests/test_sync_quarantine.py`, `helao/core/tests/test_set_plate_id_resync.py`, `helao/hexagon/tests/test_reconcile_interrupted.py`, `helao/hexagon/tests/test_native_sync_adapter.py`, `helao/deploy/base/tests/test_sync_port_wiring.py`, `helao/core/tests/test_run_state_wiring.py`, `helao/core/tests/test_sync_postfinish_chain.py`, `helao/core/tests/test_s3_upload_parquet_failure.py`, `helao/core/tests/test_sync_loop_starvation.py`. Below they are called **the regression set**.

## Review Focus

1. **An old day holding a run still in progress** (a record with no `.prg` at all) must never be indexed complete. Covered in Task 3 (`test_an_old_day_with_an_unsynced_record_without_prg_is_not_indexed`).
2. **An experiment folder added inside a sequence of an indexed day**: the sequence folder's mtime changes, so the day must be rescanned. Covered in Task 3 (`test_a_new_experiment_folder_rescans_its_day`).
3. **An unwritable `STATES` directory**: the index write fails, but the sweep must still return and enqueue everything it found. Covered in Task 3 (`test_an_unwritable_index_does_not_fail_the_sweep`).
4. **`omit_manual_exps=False`**: a manual pass must not trust an index built with manual records omitted. Covered in Task 3 (`test_a_manual_pass_ignores_the_index`).
5. **Server shutdown while journal recovery is still running**: cancelling the syncer workers must not cancel the shared recovery future, or the next `/finish_yml` raises `CancelledError`. Covered in Task 4 (`test_enqueue_waits_for_journal_recovery`, which cancels the workers first).

---

## Before Task 1: capture the baseline

- [ ] **Step 0.1: Start the full sweep on the untouched tree (background command 1)**

```bash
D="${CLAUDE_JOB_DIR:-/mnt/STORAGE/repos/helao/helao-async/.omc/state}/offloop-p1"; mkdir -p "$D"
( cd /mnt/STORAGE/repos/helao/helao-async && PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python run_tests.py --json "$D/baseline.json" > "$D/baseline.log" 2>&1; echo $? > "$D/baseline.done" )
```

- [ ] **Step 0.2: Watch for the marker file (background command 2, started separately)**

```bash
D="${CLAUDE_JOB_DIR:-/mnt/STORAGE/repos/helao/helao-async/.omc/state}/offloop-p1"
for i in $(seq 1 720); do [ -f "$D/baseline.done" ] && break; sleep 15; done; echo "rc=$(cat "$D/baseline.done" 2>/dev/null || echo TIMEOUT)"; tail -5 "$D/baseline.log"
```

Expected: the watcher fires with `rc=` and a summary tail. Record the FAIL/TIMEOUT set from `baseline.json`; it should be the known pre-existing set. Task 1 may start while the sweep runs, because the sweep reads the tree once per file and Task 1 edits only one function. If a sweep file fails because it collided with an edit, rerun that file.

---

### Task 1: S3 upload body built inside the thread (spec section 5)

**Files:**
- Modify: `helao/hexagon/adapters/native/sync_driver.py` (`SyncDriver.to_s3`, the retry loop at ~:2708-2713)
- Test: `helao/core/tests/test_sync_loop_starvation.py` (append)

**Interfaces:**
- Consumes: nothing new.
- Produces: no signature change. `to_s3(msg, target, retries=5, compress=False) -> bool` now calls `next_body()` inside the worker thread.

- [ ] **Step 1: Write the failing test**

Add `import threading` to the imports of `helao/core/tests/test_sync_loop_starvation.py`, then append:

```python
@pytest.mark.parametrize("compress", [False, True])
def test_s3_body_is_built_off_the_event_loop(monkeypatch, compress):
    """Spec 5: json.dumps (and gzip) of a record up to 1 GB ran on the loop,
    because next_body() was evaluated as an argument to asyncio.to_thread."""
    from types import SimpleNamespace

    drv = native_mod.SyncDriver.__new__(native_mod.SyncDriver)
    uploaded = []
    drv.s3 = SimpleNamespace(  # type: ignore[assignment]
        upload_fileobj=lambda body, bucket, target: uploaded.append(
            (body.read(), target)
        )
    )
    drv.bucket = "b"  # type: ignore[assignment]
    msg = {"a": 1}
    seen = []
    real = native_mod.json.dumps

    def recording(obj, *a, **k):
        if obj is msg:  # ignore any logging handler's own dumps
            seen.append(threading.get_ident())
        return real(obj, *a, **k)

    monkeypatch.setattr(native_mod.json, "dumps", recording)

    async def run():
        return threading.get_ident(), await drv.to_s3(msg, "k", compress=compress)

    main, ok = asyncio.run(run())
    assert ok is True and uploaded
    assert seen and main not in seen, "S3 body serialised on the event loop"
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_sync_loop_starvation.py -q -p no:cacheprovider -k s3_body`
Expected: 2 FAILED with `AssertionError: S3 body serialised on the event loop`. The current code evaluates `next_body()` on the loop thread before `to_thread` is entered.

- [ ] **Step 3: Implement**

In `to_s3`, replace

```python
                try:
                    await asyncio.to_thread(
                        uploader, next_body(), self.bucket, target
                    )
                    return True
```

with

```python
                try:
                    # The body is built in the worker too: json.dumps + gzip of
                    # a data file up to 1 GB must not run on the loop (off-loop
                    # IO spec section 5). Still one fresh body per attempt.
                    await asyncio.to_thread(
                        lambda: uploader(next_body(), self.bucket, target)
                    )
                    return True
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_sync_loop_starvation.py helao/core/tests/test_s3_upload_parquet_failure.py helao/core/tests/test_sync_postfinish_chain.py -q -p no:cacheprovider`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
cd /mnt/STORAGE/repos/helao/helao-async
black helao/core/tests/test_sync_loop_starvation.py helao/hexagon/adapters/native/sync_driver.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/core/tests/test_sync_loop_starvation.py helao/hexagon/adapters/native/sync_driver.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "fix(sync): build the S3 upload body inside the worker thread

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh"
```

---

### Task 2: Sweep scan off the loop, one `.prg` read per record, yield between records (spec 4.1, 4.2)

**Files:**
- Modify: `helao/helpers/run_state.py` (`_prg_is_complete` :350, `_prg_is_quarantined` :378; add `_prg_lines`, `_prg_state`)
- Modify: `helao/hexagon/adapters/native/sync_driver.py` (imports; module constant after `_pending_only` :99; `enqueue_yml` ~:1878; `finish_pending` ~:2785; new `_sweep_scan`, `_reset_legacy_progress`)
- Modify: `helao/core/tests/test_storage_format.py` (`_finish_pending_driver` :616, see Open question 1)
- Create: `helao/core/tests/test_sync_sweep_off_loop.py`

**Interfaces:**
- Consumes: `meta_glob(root, kind, prefix_pattern)` from `helao.helpers.meta_io`; `RunDir` from `helao.core.models.run_dir`.
- Produces:
  - `run_state._prg_state(prg_path: Path) -> tuple[bool, bool]`, returning `(complete, quarantined)` from one read. Unreadable means `(False, False)`.
  - `SyncDriver._sweep_scan(self, omit_manual_exps: bool = True) -> dict[str, list[tuple[str, bool]]]`, with keys `"act"`, `"exp"`, `"seq"`. Each value lists `(path, quarantined)` for records that are not complete, in sorted order. It is blocking and called via `to_thread`.
  - `SyncDriver.enqueue_yml(upath, rank=0, rank_limit=-5, prg_state: Optional[tuple] = None)`.
  - `SyncDriver._reset_legacy_progress(self, pp: str) -> None`, blocking.
  - `sync_driver._SWEEP_DEPTH: dict[str, str]`.

- [ ] **Step 1: Write the failing tests**

Create `helao/core/tests/test_sync_sweep_off_loop.py`:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_sync_sweep_off_loop.py -q -p no:cacheprovider`
Expected: 5 FAILED. Why each fails today:
- `test_sweep_scan_runs_off_the_event_loop` fails with "sweep globbed on the loop", because `list_pending_acts` calls `meta_glob` on the loop.
- `test_loop_answers_while_the_sweep_scans` sees about 0 ticks, because three 0.1 s globs block the loop.
- `test_sweep_reads_each_prg_once` reads each `.prg` three times (`_pending_only`, `_prg_is_quarantined`, `_prg_is_complete`).
- `test_sweep_yields_between_records` fails with "held the loop", because no enqueue ever suspends.
- `test_prg_state_matches_the_two_predicates` raises `ImportError: _prg_state`.

- [ ] **Step 3: Implement `_prg_state` in `helao/helpers/run_state.py`**

Replace `_prg_is_complete` and `_prg_is_quarantined` (lines ~350-399) with the following. The docstrings are kept, and the bodies now share one reader:

```python
def _prg_lines(prg_path: Path):
    """The sidecar's lines, or ``None`` if it cannot be read."""
    try:
        return prg_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except (OSError, ValueError):
        return None


def _complete_in(lines: list) -> bool:
    # A record that entered the post-finish chain carries `synced` (the chain
    # runner writes `synced: false` before its first hook), and only that flag
    # decides: `s3`/`api` are set by the s3_upload hook while later hooks may
    # still be pending. A sidecar without the key predates the chain and is
    # judged by the legacy pair (finish-hooks spec 6.3).
    if "synced: true" in lines:
        return True
    if any(line.startswith("synced:") for line in lines):
        return False
    return "s3: true" in lines and "api: true" in lines


def _quarantined_in(lines: list) -> bool:
    for line in lines:
        # Only the block's own key, indented two spaces under `quarantine:`.
        # A folded continuation of a long `last_error` is indented further
        # and may contain the same text.
        if line.startswith("  quarantined_at:"):
            value = line.split(":", 1)[1].strip()
            return value not in ("", "null", "~")
    return False


def _prg_is_complete(prg_path: Path) -> bool:
    """Whether a ``.prg`` sidecar reports its record fully shipped.

    ``synced: true`` (finish-hooks) or, for a sidecar without a ``synced`` key,
    the legacy ``s3: true`` + ``api: true`` pair. Matched as whole top-level
    lines against what ``Progress`` actually writes (``yml_dumps`` renders a
    python bool as a bare lowercase ``true``/``false``), so a path inside
    ``files_s3`` cannot be mistaken for the flag. Read as flat text rather
    than through ``yml_load`` so that this module stays free of helao imports
    and a malformed sidecar degrades to "not complete" instead of raising
    mid-rebuild.
    """
    lines = _prg_lines(prg_path)
    return lines is not None and _complete_in(lines)


def _prg_is_quarantined(prg_path: Path) -> bool:
    """Whether a ``.prg`` sidecar records its record as quarantined.

    True when the sidecar holds a ``quarantined_at`` line with a value other
    than ``null``. Read as flat text, like :func:`_prg_is_complete`, for the
    same reasons: no helao imports here, only the block's own two-space
    indented key counts, and a malformed or unreadable sidecar
    degrades to "not quarantined" -- the safe direction, since a wrongly
    unquarantined record is merely retried.
    """
    lines = _prg_lines(prg_path)
    return lines is not None and _quarantined_in(lines)


def _prg_state(prg_path: Path) -> tuple:
    """``(complete, quarantined)`` from a single read of the sidecar.

    The startup sweep's scan reads each ``.prg`` once and hands both flags to
    ``enqueue_yml`` (off-loop IO spec 4.2). Unreadable: ``(False, False)``.
    """
    lines = _prg_lines(prg_path)
    if lines is None:
        return False, False
    return _complete_in(lines), _quarantined_in(lines)
```

- [ ] **Step 4: Implement the scan and the sweep in `sync_driver.py`**

4a. In the `from helao.helpers.run_state import (...)` block add `_prg_state,` after `_prg_is_quarantined,`.

4b. After `_pending_only` (ends ~:111), add:

```python
#: Glob depth below a ``<year>/<day>`` folder for each record kind: the
#: ``list_pending*`` depths minus the two day levels. Insertion order is the
#: sweep's enqueue order (actions, experiments, sequences).
_SWEEP_DEPTH = {"act": "*/*/*/*", "exp": "*/*/*", "seq": "*/*"}
```

4c. In `enqueue_yml`, make three targeted edits.

The signature and docstring become:

```python
    async def enqueue_yml(
        self,
        upath: Union[Path, str],
        rank: int = 0,
        rank_limit: int = -5,
        prg_state: Optional[tuple] = None,
    ):
        """Add ``upath`` to the sync queue if it is not already queued/running.

        Args:
            upath: yml path to enqueue.
            rank: Priority for the queue entry (lower runs sooner).
            rank_limit: Floor below which enqueue requests are dropped to
                prevent runaway re-queuing.
            prg_state: ``(complete, quarantined)`` for the sibling ``.prg``,
                already read by the startup sweep's scan thread. ``None``
                (every other caller) reads the sidecar here, as before.
        """
        yml_path = Path(upath) if isinstance(upath, str) else upath
        prg = yml_path.with_suffix(".prg")
```

The quarantine branch changes from `elif _prg_is_quarantined(yml_path.with_suffix(".prg")):` to:

```python
        elif prg_state[1] if prg_state is not None else _prg_is_quarantined(prg):
```

The journal guard changes from `if not _prg_is_complete(yml_path.with_suffix(".prg")):` to:

```python
            if not (prg_state[0] if prg_state is not None else _prg_is_complete(prg)):
```

Keep the comment block above that guard as it is. Task 5 fixes it.

4d. Replace `finish_pending`'s inner `reset_and_queue` and everything after it, through `return pending_seqs`, with:

```python
        async def reset_and_queue(pp: str, rank: int, quarantined: bool) -> None:
            """Reset a stale legacy ``.progress`` sibling, then enqueue ``pp``.

            Legacy artifacts only -- see the caller's docstring for why this does
            not (and must not) look for ``.prg``. The probe and the reset run in
            a worker thread, and the sweep yields after every record so a long
            backlog never holds the loop from its first enqueue to its last
            (off-loop IO spec 4.1).
            """
            # ``.progress`` sidecars exist only beside legacy ``.yml`` records.
            if pp.endswith(".yml"):
                await asyncio.to_thread(self._reset_legacy_progress, pp)
            await self.enqueue_yml(pp, rank, prg_state=(False, quarantined))
            await asyncio.sleep(0)

        found = await asyncio.to_thread(self._sweep_scan, omit_manual_exps)
        order = (("act", 0), ("exp", 1), ("seq", 2)) if actions_first else (("seq", 2),)
        for kind, rank in order:
            LOGGER.info(f"Enqueueing {len(found[kind])} pending {ABR_MAP[kind]}s.")
            for pp, quarantined in found[kind]:
                await reset_and_queue(pp, rank, quarantined)
        return [pp for pp, _ in found["seq"]]

    def _reset_legacy_progress(self, pp: str) -> None:
        """Blocking half of ``finish_pending``'s legacy ``.progress`` reset."""
        if os.path.exists(
            pp.replace(RunDir.FINISHED.value, RunDir.SYNCED.value).replace(
                ".yml", ".progress"
            )
        ):
            self.reset_sync(
                os.path.dirname(pp).replace(RunDir.FINISHED.value, RunDir.SYNCED.value)
            )

    def _sweep_scan(self, omit_manual_exps: bool = True) -> dict:
        """Find every pending record for the startup sweep. Blocking.

        ``finish_pending`` runs this through ``asyncio.to_thread``. It walks the
        ``<year>/<day>`` folders under the run root and reads each record's
        ``.prg`` once (``_prg_state``). It returns
        ``{"act"|"exp"|"seq": [(path, quarantined), ...]}`` for the records that
        are not complete, each list sorted. ``enqueue_yml`` takes the flag
        instead of reading the sidecar again.
        """
        runs = Path(
            str(self.helaodirs.save_root).replace(
                RunDir.ACTIVE.value, RunDir.FINISHED.value
            )
        )
        found: dict = {kind: [] for kind in _SWEEP_DEPTH}
        for day in sorted(p for p in runs.glob("*/*") if p.is_dir()):
            for kind, pattern in _SWEEP_DEPTH.items():
                for p in meta_glob(day, kind, pattern):
                    if omit_manual_exps and "manual_orch_seq" in str(p):
                        continue
                    complete, quarantined = _prg_state(p.with_suffix(".prg"))
                    if not complete:
                        found[kind].append((str(p), quarantined))
        for kind, recs in found.items():
            LOGGER.info(f"Found {len(recs)} pending {ABR_MAP[kind]}s.")
        return found
```

`list_pending`, `list_pending_acts`, `list_pending_exps` and `_pending_only` stay as they are. They still serve the `/list_pending` route (a sync `def`, so already in Starlette's threadpool) and their own tests.

4e. In `helao/core/tests/test_storage_format.py`, replace `_finish_pending_driver` (Open question 1):

```python
def _finish_pending_driver(pending, resets):
    drv = sd.SyncDriver.__new__(sd.SyncDriver)
    drv._sweep_scan = lambda *a, **k: {  # type: ignore[method-assign]
        "act": [],
        "exp": [],
        "seq": [(p, False) for p in pending],
    }

    async def enqueue(path, rank=0, **kw):
        return None

    drv.enqueue_yml = enqueue  # type: ignore[method-assign]
    drv.reset_sync = lambda p: resets.append(p) or True  # type: ignore[method-assign]
    return drv
```

- [ ] **Step 5: Run the new tests and the regression set**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_sync_sweep_off_loop.py helao/core/tests/test_storage_format.py helao/core/tests/test_runs_layout.py helao/core/tests/test_mixed_tree_readers.py helao/deploy/base/tests/test_prc_colocation.py helao/core/tests/test_sync_quarantine.py helao/core/tests/test_set_plate_id_resync.py helao/hexagon/tests/test_reconcile_interrupted.py helao/hexagon/tests/test_native_sync_adapter.py helao/core/tests/test_run_state_wiring.py helao/core/tests/test_run_state.py -q -p no:cacheprovider`
Expected: all passed. `test_sync_quarantine.py::test_a_quarantined_record_is_never_enqueued` must stay green: the scan's `quarantined=True` flag now feeds the skip.

- [ ] **Step 6: Commit**

```bash
cd /mnt/STORAGE/repos/helao/helao-async
black helao/helpers/run_state.py helao/core/tests/test_sync_sweep_off_loop.py helao/core/tests/test_storage_format.py helao/hexagon/adapters/native/sync_driver.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/helpers/run_state.py helao/hexagon/adapters/native/sync_driver.py helao/core/tests/test_sync_sweep_off_loop.py helao/core/tests/test_storage_format.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "fix(sync): run the pending sweep scan off the loop, one .prg read per record

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh"
```

---

### Task 3: Day-complete index (spec 4.3) and its server wiring

**Files:**
- Modify: `helao/hexagon/adapters/native/sync_driver.py` (imports; class attributes on `SyncDriver`; `__init__` after `quarantine_hours`; module helpers after `_SWEEP_DEPTH`; `_sweep_scan`)
- Modify: `helao/deploy/base/servers/sync/sync_server.py` (`_bind_sync_port` ~:300; `sweep_pending` log line ~:140)
- Modify: `docs/config-schema.md` (SYNC params table, after the `sync_pending_on_startup` row :641)
- Modify: `helao/deploy/base/servers/sync/README.md` (Params list, line 11)
- Create: `helao/core/tests/test_sync_day_index.py`
- Test: `helao/deploy/base/tests/test_sync_port_wiring.py` (append)

**Interfaces:**
- Consumes: `_sweep_scan`, `_SWEEP_DEPTH`, `_prg_state` (Task 2); `staging_path` from `helao.helpers.file_utils`.
- Produces:
  - `SyncDriver.day_index_path: Optional[Path]`, class default `None` (no index).
  - `SyncDriver.day_index_min_age_days: float`, class default `2.0`, set from the param `sync_day_index_min_age_days`.
  - Module helpers `_day_signature(day: Path) -> Optional[list]`, `_load_day_index(path: Optional[Path]) -> dict` and `_write_day_index(path: Path, index: dict) -> None`.
  - Index file `<states_root>/sync_days_<SERVER_KEY>.json`, a JSON object mapping `"<year>/<day>"` to `[day_mtime, [[seq_folder_name, mtime], ...]]`.

- [ ] **Step 1: Write the failing tests**

Create `helao/core/tests/test_sync_day_index.py`:

```python
"""SYNC startup sweep: the day-complete index (off-loop IO spec 4.3, 4.4)."""

import json
import os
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
```

Append to `helao/deploy/base/tests/test_sync_port_wiring.py`:

```python
@pytest.mark.asyncio
async def test_sync_server_points_the_driver_at_its_day_index(tmp_path, monkeypatch):
    app = _make_hte(tmp_path, monkeypatch)
    await _started(app)
    try:
        states = app.driver.helaodirs.states_root
        assert states is not None
        assert app.driver.day_index_path == Path(states) / "sync_days_SYNC.json"
    finally:
        app.hexagon_wiring.sync = None
        await _teardown(app)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_sync_day_index.py helao/deploy/base/tests/test_sync_port_wiring.py -q -p no:cacheprovider`
Expected: 10 FAILED, 2 passed among the 12 new tests.
- The index tests fail on `FileNotFoundError` for the index (nothing writes it) or on the read-count assertions (every day is rescanned).
- The param and wiring tests fail with `AttributeError: ... 'day_index_min_age_days'` / `'day_index_path'`.
- Two tests already pass, because Task 2's scan reads every day: `test_a_new_experiment_folder_rescans_its_day` and `test_an_unwritable_index_does_not_fail_the_sweep`. They are guards on the new code. Dropping the sequence-folder mtimes from `_day_signature` fails the first; dropping the `except OSError` in `_write_day_index` fails the second.

The pre-existing tests in `test_sync_port_wiring.py` pass.

- [ ] **Step 3: Implement**

3a. `sync_driver.py` imports: add `import time` (alphabetically after `import threading`) and `from helao.helpers.file_utils import staging_path` (after `from helao.helpers.artifact_hash import log_artifact_hashes`).

3b. After `_SWEEP_DEPTH`, add:

```python
def _day_signature(day: Path) -> Optional[list]:
    """``[day mtime, sorted [[sequence folder, mtime], ...]]``; ``None`` if unreadable.

    Adding or removing a sequence folder changes the day's mtime; adding or
    removing an experiment folder changes its sequence folder's mtime.
    """
    try:
        return [
            day.stat().st_mtime,
            sorted([p.name, p.stat().st_mtime] for p in day.iterdir() if p.is_dir()),
        ]
    except OSError:
        return None


def _load_day_index(path: Optional[Path]) -> dict:
    """The day-complete index, or ``{}`` (missing or unreadable: full scan)."""
    if path is None:
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        LOGGER.warning(f"SYNC day index {path} is unreadable; scanning every day.")
        return {}
    return data if isinstance(data, dict) else {}


def _write_day_index(path: Path, index: dict) -> None:
    """Atomically replace the index. A failure only costs a full scan next time."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = staging_path(path)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(index, f)
        os.replace(tmp, path)
    except OSError:
        LOGGER.warning(f"Could not write the SYNC day index {path}", exc_info=True)
```

3c. In `class SyncDriver`, below `running_tasks: dict`, add:

```python
    #: Day-complete index file (off-loop IO spec 4.3). Set by the SYNC server
    #: only; ``None`` means every sweep scans every day.
    day_index_path: Optional[Path] = None
    #: A complete day is indexed only once its folder is this old.
    day_index_min_age_days: float = 2.0
```

3d. In `__init__`, after `self.quarantine_hours = ...`, add:

```python
        self.day_index_min_age_days = float(
            self._sync_cfg.get("sync_day_index_min_age_days", 2)
        )
```

3e. Replace the `_sweep_scan` written in Task 2 with:

```python
    def _sweep_scan(self, omit_manual_exps: bool = True) -> dict:
        """Find every pending record for the startup sweep. Blocking.

        ``finish_pending`` runs this through ``asyncio.to_thread``. It walks the
        ``<year>/<day>`` folders under the run root and reads each record's
        ``.prg`` once (``_prg_state``). It returns
        ``{"act"|"exp"|"seq": [(path, quarantined), ...]}`` for the records that
        are not complete, each list sorted. ``enqueue_yml`` takes the flag
        instead of reading the sidecar again.

        Day-complete index (spec 4.3). It is used when ``day_index_path`` is set
        and ``omit_manual_exps`` is true:
        - A day whose signature matches its index entry is skipped unread.
        - A day is indexed when this scan found no pending record in it
          (quarantined ones included) and its folder is older than
          ``day_index_min_age_days``.
        - The index is rewritten after every such scan, so a missing or
          corrupt one is rebuilt.
        """
        runs = Path(
            str(self.helaodirs.save_root).replace(
                RunDir.ACTIVE.value, RunDir.FINISHED.value
            )
        )
        use_index = self.day_index_path is not None and omit_manual_exps
        index = _load_day_index(self.day_index_path) if use_index else {}
        new_index: dict = {}
        floor = time.time() - self.day_index_min_age_days * 86400
        found: dict = {kind: [] for kind in _SWEEP_DEPTH}
        for day in sorted(p for p in runs.glob("*/*") if p.is_dir()):
            key = day.relative_to(runs).as_posix()
            # Taken before the scan: a folder added mid-scan leaves a stale
            # signature, which only forces a rescan next time.
            sig = _day_signature(day) if use_index else None
            if sig is not None and index.get(key) == sig:
                new_index[key] = sig
                continue
            day_pending = False
            for kind, pattern in _SWEEP_DEPTH.items():
                for p in meta_glob(day, kind, pattern):
                    if omit_manual_exps and "manual_orch_seq" in str(p):
                        continue
                    complete, quarantined = _prg_state(p.with_suffix(".prg"))
                    if not complete:
                        day_pending = True
                        found[kind].append((str(p), quarantined))
            if sig is not None and not day_pending and sig[0] < floor:
                new_index[key] = sig
        if use_index:
            _write_day_index(self.day_index_path, new_index)
        for kind, recs in found.items():
            LOGGER.info(f"Found {len(recs)} pending {ABR_MAP[kind]}s.")
        return found
```

3f. `sync_server.py`: add `from pathlib import Path` to the imports, then replace `_bind_sync_port` with:

```python
    @app.on_event("startup")
    def _bind_sync_port():
        if app.driver is not None:
            app.hexagon_wiring.sync = NativeSyncAdapter(app.driver)
            # Only this server sweeps, so only it keeps a day-complete index
            # (off-loop IO spec 4.3). No STATES dir: every sweep scans in full.
            states = app.driver.helaodirs.states_root
            if states:
                app.driver.day_index_path = (
                    Path(states) / f"sync_days_{app.server_key}.json"
                )
```

In `sweep_pending`, time the sweep for the post-deploy check. Replace

```python
            pending = await driver.finish_pending(actions_first=True)
            summary["ran"] = True
            summary["enqueued"] = len(pending)
            log.info(
                f"startup sync sweep enqueued {len(pending)} pending "
                "sequence(s) from RUNS_FINISHED"
            )
```

with

```python
            t0 = time.monotonic()
            pending = await driver.finish_pending(actions_first=True)
            summary["ran"] = True
            summary["enqueued"] = len(pending)
            log.info(
                f"startup sync sweep enqueued {len(pending)} pending "
                f"sequence(s) from RUNS_FINISHED in {time.monotonic() - t0:.1f} s"
            )
```

3g. `docs/config-schema.md`: after the `sync_pending_on_startup` row add:

```
| `sync_day_index_min_age_days` | `2` | The startup sweep skips a day folder (`RUNS/<year>/<day>`) it found fully synced once the folder is this many days old, until a sequence or experiment folder is added or removed there. Index: `STATES/sync_days_<server key>.json`; delete it to force a full scan. |
```

3h. `helao/deploy/base/servers/sync/README.md` line 11: in the params list, insert `` `sync_day_index_min_age_days`, `` after `` `sync_pending_on_startup`, ``.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_sync_day_index.py helao/core/tests/test_sync_sweep_off_loop.py helao/deploy/base/tests/test_sync_port_wiring.py helao/deploy/base/tests/test_sync_server_recovery.py helao/core/tests/test_sync_quarantine.py helao/core/tests/test_storage_format.py -q -p no:cacheprovider`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
cd /mnt/STORAGE/repos/helao/helao-async
black helao/core/tests/test_sync_day_index.py helao/deploy/base/tests/test_sync_port_wiring.py helao/deploy/base/servers/sync/sync_server.py helao/hexagon/adapters/native/sync_driver.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/hexagon/adapters/native/sync_driver.py helao/deploy/base/servers/sync/sync_server.py helao/deploy/base/servers/sync/README.md docs/config-schema.md helao/core/tests/test_sync_day_index.py helao/deploy/base/tests/test_sync_port_wiring.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(sync): day-complete index lets the startup sweep skip shipped days

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh"
```

---

### Task 4: Journal recovery off the loop (spec 4.1, `_recover_run_journal`)

**Files:**
- Modify: `helao/hexagon/adapters/native/sync_driver.py` (class attribute; `__init__` :1298; new `_recover_run_journal_logged`; `syncer` ~:1818; top of `enqueue_yml`)
- Modify: `helao/hexagon/tests/sync_fixtures.py` (`teardown_driver` :39)
- Test: `helao/core/tests/test_sync_sweep_off_loop.py` (append)

**Interfaces:**
- Consumes: `_recover_run_journal(self) -> None` (unchanged, still callable synchronously; `test_run_state_wiring.py` calls it directly).
- Produces: `SyncDriver._journal_ready: Optional[asyncio.Future]`, class default `None`. It is a `to_thread` future, created only when `run_journal` is not `None`, and always awaited through `asyncio.shield`. Also `SyncDriver._recover_run_journal_logged(self) -> None`.

- [ ] **Step 1: Write the failing tests**

Append to `helao/core/tests/test_sync_sweep_off_loop.py`:

```python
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
        for t in drv.syncer_loops.values():
            t.cancel()
        await asyncio.sleep(0)
        exp_yml = make_exp_tree(tmp_path, "RUNS", mk_uuid(1), ext=".json")
        act = make_action(exp_yml, 0, ext=".json")
        at_journal = []
        drv._journal = lambda p, s: at_journal.append(state["recovered"])  # type: ignore[method-assign]
        await drv.enqueue_yml(act, 0)
        assert at_journal == [True]
        assert not drv._journal_ready.cancelled()
    finally:
        await teardown_driver(drv)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_sync_sweep_off_loop.py -q -p no:cacheprovider -k journal`
Expected: 2 FAILED with `AttributeError: 'SyncDriver' object has no attribute '_journal_ready'`. In the first test, recovery also runs inside `__init__` on the loop thread. The second test then guards the new code: deleting the `asyncio.shield` in `syncer()` or the await in `enqueue_yml` makes it fail, with `CancelledError` or `at_journal == [False]`.

- [ ] **Step 3: Implement**

3a. Class attribute, next to `day_index_path`:

```python
    #: Off-loop journal replay started by ``__init__``; ``None`` when this
    #: driver keeps no journal. Always awaited through ``asyncio.shield``.
    _journal_ready: Optional[asyncio.Future] = None
```

3b. In `__init__`, replace `self._recover_run_journal()` with:

```python
        # Replay (and, if corrupt, rebuild) the journal in a worker thread: a
        # rebuild walks the whole run tree (off-loop IO spec 4.1). syncer() and
        # enqueue_yml() wait for it before their first append.
        if self.run_journal is not None:
            self._journal_ready = asyncio.ensure_future(
                asyncio.to_thread(self._recover_run_journal_logged)
            )
```

3c. After `_recover_run_journal`, add:

```python
    def _recover_run_journal_logged(self) -> None:
        """``_recover_run_journal`` for the worker thread: log, never raise.

        In ``__init__`` an exception used to abort startup; in a thread there is
        no caller to raise to, and every journal append awaits this future.
        """
        try:
            self._recover_run_journal()
        except Exception:
            LOGGER.error(
                "SYNC journal recovery failed; the journal is left as found.",
                exc_info=True,
            )
```

3d. In `syncer()`, directly before `while True:`, add:

```python
        if self._journal_ready is not None:
            await asyncio.shield(self._journal_ready)
```

3e. In `enqueue_yml`, as the first statement after the docstring (before `yml_path = ...`), add:

```python
        # Wait for the startup journal replay before any check, so no other
        # enqueue can interleave between the dedup check and the put.
        if self.run_journal is not None and self._journal_ready is not None:
            await asyncio.shield(self._journal_ready)
```

3f. `helao/hexagon/tests/sync_fixtures.py`, at the end of `teardown_driver`, add:

```python
    ready = getattr(drv, "_journal_ready", None)
    if ready is not None:
        await ready
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_sync_sweep_off_loop.py helao/core/tests/test_run_state_wiring.py helao/deploy/base/tests/test_prc_colocation.py helao/deploy/base/tests/test_sync_port_wiring.py helao/hexagon/tests/test_native_sync_adapter.py helao/core/tests/test_sync_quarantine.py -q -p no:cacheprovider`
Expected: all passed. `test_prc_colocation.py`'s `_StubSyncer` has `run_journal = None`, so the new await is skipped there.

- [ ] **Step 5: Commit**

```bash
cd /mnt/STORAGE/repos/helao/helao-async
black helao/core/tests/test_sync_sweep_off_loop.py helao/hexagon/tests/sync_fixtures.py helao/hexagon/adapters/native/sync_driver.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/hexagon/adapters/native/sync_driver.py helao/hexagon/tests/sync_fixtures.py helao/core/tests/test_sync_sweep_off_loop.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "fix(sync): replay the SYNC journal off the event loop

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh"
```

---

### Task 5: Docs, stale comment, full sweep, post-deploy check

**Files:**
- Modify: `helao/hexagon/adapters/native/CLAUDE.md` (append one bullet paragraph)
- Modify: `helao/hexagon/adapters/native/sync_driver.py` (the comment above the journal guard in `enqueue_yml`)

**Interfaces:** none.

- [ ] **Step 1: Fix the stale comment in `enqueue_yml`**

Replace

```python
            # action of every experiment stuck unsynced with a complete .prg.
            # `has_pending_work()` reads that set, so the hot-reload idle gate
            # would never open again (plan A1). Same predicate as
            # `_pending_only`, not a second copy.
```

with

```python
            # action of every experiment stuck unsynced with a complete .prg,
            # and the journal reported it pending for good. (`has_pending_work()`
            # reads task_queue/running_tasks, not the journal, so the hot-reload
            # gate is unaffected.) Same predicate as `_pending_only`, not a
            # second copy.
```

- [ ] **Step 2: Add the CLAUDE.md paragraph**

Append to `helao/hexagon/adapters/native/CLAUDE.md`:

```markdown
**The startup sweep runs off the loop and skips days it already knows are shipped.**
- `finish_pending` makes one `asyncio.to_thread(_sweep_scan)` call. The scan reads each `.prg` once (`run_state._prg_state`) and hands `(complete, quarantined)` to `enqueue_yml(prg_state=...)`.
- The sweep yields after every enqueue. A cold-cache sweep held note1's SYNC unresponsive for about five minutes on 2026-12-18.
- The day index `STATES/sync_days_<KEY>.json` maps `<year>/<day>` to a signature: the day folder's mtime plus its sequence folders' mtimes.
- A day with no pending record (quarantined records count as pending) whose folder is older than `sync_day_index_min_age_days` (default 2) is skipped unread until its signature changes.
- The sweep misses a record changed inside an indexed day without a folder-level mtime change. The hand-back tools re-sync through `/finish_yml` for that reason. To force a full scan, delete the index file.
- Journal replay and rebuild also run in a thread (`_journal_ready`). `syncer()` and `enqueue_yml` await it through `asyncio.shield`, because cancelling a waiting worker must not cancel the shared future.
- Spec: `docs/superpowers/specs/2026-12-18-off-loop-io-design.md`.
```

- [ ] **Step 3: Run the SYNC sweep**

Run: `cd /mnt/STORAGE/repos/helao/helao-async && PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python run_tests.py --filter sync`
Expected: no FAIL or TIMEOUT.

- [ ] **Step 4: Run the full sweep and compare with the baseline (two background commands)**

```bash
# command 1
D="${CLAUDE_JOB_DIR:-/mnt/STORAGE/repos/helao/helao-async/.omc/state}/offloop-p1"
( cd /mnt/STORAGE/repos/helao/helao-async && PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python run_tests.py --json "$D/after.json" > "$D/after.log" 2>&1; echo $? > "$D/after.done" )
```

```bash
# command 2 (watcher)
D="${CLAUDE_JOB_DIR:-/mnt/STORAGE/repos/helao/helao-async/.omc/state}/offloop-p1"
for i in $(seq 1 720); do [ -f "$D/after.done" ] && break; sleep 15; done; echo "rc=$(cat "$D/after.done" 2>/dev/null || echo TIMEOUT)"
```

When it fires, compare the two runs:

```bash
D="${CLAUDE_JOB_DIR:-/mnt/STORAGE/repos/helao/helao-async/.omc/state}/offloop-p1"
/mnt/STORAGE/repos/helao/helao-async/.helao-env/.pixi/envs/default/bin/python - "$D/baseline.json" "$D/after.json" <<'EOF'
import json, sys
bad = {"FAIL", "TIMEOUT"}
b, a = (json.load(open(p, encoding="utf-8")) for p in sys.argv[1:3])
new = sorted(f for f, v in a.items() if v in bad and b.get(f) not in bad)
print("new failures:", new or "none")
EOF
```

Expected: `new failures: none`. Known pre-existing failures may appear in both runs: `test_reflex_bundle`, `test_reflex_plate_photo`, one private-deployment E-STOP parity test. A file that is new in the list is a regression. Rerun it alone before deciding.

- [ ] **Step 5: Commit**

```bash
cd /mnt/STORAGE/repos/helao/helao-async
black helao/hexagon/adapters/native/sync_driver.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/hexagon/adapters/native/CLAUDE.md helao/hexagon/adapters/native/sync_driver.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "docs(sync): off-loop sweep and day index; fix stale enqueue_yml comment

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh"
```

- [ ] **Step 6: note1 post-deploy check (OWNER-RUN, only after the owner approves the push and note1's autopull has deployed it)**

Not run by the executor. The owner runs it on note1 (spec 11):
1. Restart the SYNC server in the running group with the launcher's `CTRL-r` (pick SYNC), and note the time.
2. Time the first answered request from an off-host shell that has the client certificate set (`HELAO_TLS_CA`, `HELAO_TLS_CERT`, `HELAO_TLS_KEY`). `SYNC_URL` is the SYNC server's `https://<host>:<port>`.

   ```bash
   t0=$(date +%s); until curl -s -o /dev/null --cacert "$HELAO_TLS_CA" --cert "$HELAO_TLS_CERT" --key "$HELAO_TLS_KEY" -X POST "$SYNC_URL/tasks"; do sleep 1; done; echo "first answer after $(( $(date +%s) - t0 )) s"
   ```

   Expected: a few seconds. The bad case was about 300 s.
3. Read the sweep duration from the group's JSONL log on note1 (`NOTE1_ROOT` is the group's `root:`):

   ```bash
   ssh -o BatchMode=yes -i ~/.ssh/id_ed25519 hte-note-01.caltech.edu "grep -h 'startup sync sweep enqueued' $NOTE1_ROOT/LOGS/helao_*.jsonl | tail -1"
   ```

   Expected: `... enqueued N pending sequence(s) from RUNS_FINISHED in X s`. A second restart should show a much smaller X, once the index holds the older days; `STATES/sync_days_SYNC.json` exists.
