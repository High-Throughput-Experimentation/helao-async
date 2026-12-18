# Heavy disk IO off the event loop — design

Date: 2026-12-18. Status: draft for owner review.

## 1. Problem

On 2026-12-18 note1's SYNC server answered no request for about five minutes after a group relaunch. Its startup sweep (`finish_pending(actions_first=True)`) globbed the whole `RUNS` tree and read every record's `.prg` three times, all synchronously on the asyncio loop. The page cache was cold, so the scan ran at disk speed through bindfs. Connections queued (`Recv-Q 16`), clients timed out, and the hot-reload `/hotreload_busy` probe timed out too. Earlier sweeps took 10–20 s only because the cache was warm, and the cost grows with every record ever written, because records no longer move out of `RUNS`.

A survey of SYNC, ORCH and the action hosts, ANA, BATCH, the finish hooks and the operator/visualizer servers found the same pattern elsewhere: whole-tree scans, large record serialisation and large file reads running inside `async def` code on the server's loop.

**Owner direction:** any task that needs heavy disk IO runs off the event loop.

## 2. Goals and non-goals

Goals:

1. A server stays responsive (HTTP, WebSockets, status) while it does heavy disk IO.
2. SYNC's startup sweep no longer reads a `.prg` for records that shipped long ago.
3. Each moved site gets a test that fails if the work returns to the loop thread.

Non-goals:

- Speeding up the IO itself, apart from SYNC's three-reads-to-one change and the day index.
- The O(n²) rewrite of a growing sequence record (one rewrite per finished experiment). Its write moves off the loop here; changing the record shape is a separate design.
- Small single-file stats and opens (`exists`, a lock file, one small JSON). They stay on the loop unless they sit inside a per-record loop.
- Bokeh widget callbacks. Bokeh 3.10 already runs sync callbacks in its executor; turning them `async` would move them *onto* the loop.

## 3. The rule

- **What counts as heavy:** a directory walk or glob deeper than one level; a read or parse of a data file or a record that can exceed ~1 MB; a per-record loop of file opens; JSON/pickle/gzip serialisation of a whole record, queue or data file; S3 or metadata-API calls through sync clients (boto3, `requests`, sync httpx); PIL decode; pandas/numpy work on whole datasets.
- **How to move it:** `await asyncio.to_thread(fn, ...)`, the only offload idiom in the repo today. No new executor, no new wrapper module unless a site needs one twice.
- **Snapshot on the loop, work in the thread.** Any live object the loop keeps mutating (records, queues, `globalstatusmodel`, histories, Reflex state) is copied into a plain value on the loop first. Only the copy crosses into the thread.
- **Order is kept with awaits, not threads.** A write that must land before the next step (`write_act` before the status broadcast and `move_dir`; `write_exp` before `move_dir`) is awaited before that step, exactly as today.
- **Same-file writes are serialised.** Two writes to one path (the act file at open and at finish; the seq file at each experiment finish and at E-STOP) must land in the order they were snapshotted. A per-path `asyncio.Lock` held across the thread call gives this.
- **Journal lines stay in order.** `RunStateJournal.append` stays on the loop (one small append). Replay keeps the last line per uuid, so an `active` line landing after `done` would resurrect a record.

## 4. SYNC startup sweep and the day-complete index

### 4.1 Off the loop

- `list_pending_acts`, `list_pending_exps` and `list_pending` (glob plus `_pending_only`) run in one `to_thread` call that returns the three lists.
- `reset_and_queue`'s legacy `.progress` branch (`reset_sync`: zip extract, moves, globs) runs in `to_thread`.
- `enqueue_yml` is unchanged in shape, but the sweep yields to the loop between records, so a long backlog cannot hold the loop from the first enqueue to the last.
- The same applies to the `/finish_pending` route and to `_recover_run_journal` (`working_set()` replay, `rebuild_from_tree`), which run at startup.

### 4.2 Each `.prg` read once

The sweep currently reads each `.prg` in `_pending_only`, again in `_prg_is_quarantined`, and again in `_prg_is_complete` inside `enqueue_yml`. The off-loop scan reads it once and returns `(path, complete, quarantined)`. `enqueue_yml` accepts those flags from the sweep, while other callers keep the current reads.

### 4.3 Day-complete index

- **File:** `<root>/STATES/sync_days_<SERVER_KEY>.json`, written atomically (staging file plus `os.replace`) in the scan thread. It maps a day folder (`<year>/<day>`, relative to `RUNS`) to a signature: the day folder's mtime plus the sorted `(name, mtime)` of its sequence folders.
- **A day is marked complete** when a sweep finds no pending record in it (no record without a complete `.prg`, quarantined ones included), and the day folder is older than the age floor.
- **Age floor:** server param `sync_day_index_min_age_days`, default 2. The current and recent days are therefore always scanned in full, since runs in progress write into them.
- **Later sweeps** list `RUNS/<year>/` and `RUNS/<year>/<day>/` (two directory levels, plus one stat per sequence folder of a complete day) and skip every complete day whose signature is unchanged. A changed signature (a sequence or experiment folder added or removed) drops the day from the index and scans it in full.
- **Fallbacks:** an unreadable or missing index means a full scan, and the index is rebuilt from that scan.
- **Hand-backs:** records reopened after shipping (`set_run_use`, `set_plate_id`) are re-synced only through the explicit `/finish_yml` call those tools print, so the sweep never needs to find them. The index does not change that.
- **Quarantined records keep their day off the index,** so a quarantine is re-examined at every start, as today.
- **Escape hatch:** the existing `sync_pending_on_startup: false` still skips the sweep entirely.

### 4.4 Tests

- The scan runs on a thread other than the loop's (thread-ident check, the pattern in `test_sync_loop_starvation.py`).
- The loop answers a probe coroutine while a scan is running.
- A tree with two old complete days, one old day with a pending record and one recent day: after the first sweep the index holds exactly the two complete days; on the second sweep no `.prg` under those days is opened (count opens through a patched reader); adding a sequence folder to an indexed day rescans it.
- A corrupt index file means a full scan and a rewritten index.
- The existing `list_pending*`, `finish_pending` and quarantine tests still pass unchanged.

## 5. S3 upload body (shared by SYNC, ANA and the `s3_upload` hook)

`SyncDriver.to_s3` evaluates `next_body()` (`json.dumps` of the whole message, plus gzip for large ones) as an argument to `to_thread`, so it runs on the loop. This holds for data files up to 1 GB. The body is now built inside the thread call. One change at `sync_driver.py` covers every caller. Test: `next_body` runs off the loop thread.

## 6. Record writes (ORCH and every action host)

- `NativeMetaFileWriter.write_act/write_exp/write_seq` and `write_plan_once`:
  - The `get_*().record_dict()` / `clean_dict()` snapshot stays on the loop.
  - `dumps_meta`, `makedirs`, the staging write and `os.replace` run in one `to_thread` call, under a per-target-path `asyncio.Lock`.
  - Before handing the dict to the thread, check that `clean_dict` does not share mutable containers with the live model. If it does, deep-copy the dict on the loop.
- `data_file.py`'s sync `write_meta` for `X.meta.json`, and `write_file_nowait`'s whole-payload write, move into `to_thread`.
- **Queue export:**
  - The payload is built on the loop as today; `list(zdeque)` already yields fresh unpickled copies.
  - Also on the loop: `globalstatusmodel` and the three histories are copied (`model_copy(deep=True)` / `deepcopy`).
  - `pickle.dump`, the file write and the prune of old exports run in `to_thread`.
  - Import (startup with `restore_queues_on_startup`): `pickle.load` runs in `to_thread`; re-appending into the deques stays on the loop.
- **Existing thread-safety bug:** `/export_queues`, `/import_queues`, `/get_histories`, `/get_history_page` and `/get_queue_object` are sync `def` routes, so Starlette runs them in its threadpool, where they read and (for import) mutate live queue state without a lock. They become `async def` routes that snapshot on the loop and offload only the file IO.
- **Deepcopies:**
  - `deepcopy` of a whole sequence or experiment in `orch_lifecycle` stays on the loop; it copies live state, so that is the safe place.
  - Its cost is noted, not changed (non-goal).
- **Tests:**
  - The writer's dump and replace run off the loop thread.
  - Two overlapping writes to one path land in snapshot order.
  - The existing E-STOP race tests (`test_estop_finish_race.py`, `test_plan_write_estop_window.py`, `test_estop_clear_race.py`) still pass.
  - The queue routes no longer run on a worker thread.

## 7. ANA (`helao/core/drivers/data/analysis_driver.py`)

- `batch_calc`: build `LocalLoader(sequence_path)` and run `select_process_uuids` together in one `to_thread` call, as `recover_journal` already does.
- `recover_journal`: the per-entry `read_journal_entry`, `os.path.exists(target)` and `remove_journal_entry` run in a thread, batched per pass. `list_journal_entries` and the idle drain's `_journal_signature()` (both `listdir` of a directory holding thousands of entries) also run in a thread.
- `enqueue_calc`'s single small `journal_write` stays on the loop.
- Tests:
  - `batch_calc`'s loader and select run off the loop thread.
  - The recovery pass does its file reads off the loop thread.
  - `test_analysis_recovery.py` still passes.

## 8. Finish hooks

- Pre-finish: the two legacy adapters in `helao/core/hooks/loader.py` construct the processor on the loop and run only `.process()` in a thread. The constructor (it does `meta_glob`) moves into the same `to_thread` call, giving one change per adapter.
- Native async hooks keep the rule from `hooks/__init__.py`: each one offloads its own blocking work.
- Post-finish: covered by section 5. The `.prg` `write_dict()` calls between hooks move into `to_thread`; the chain still runs in order.
- Found during the survey; fixes belong in the owning deployment repos and are out of scope here:
  - a calibration helper writes `interpolation.json` into the process's working directory, so two concurrent runs collide;
  - a scaler JSON shared between two servers through `STATES` is written without an atomic replace.

## 9. Operator and visualizer servers

Reflex runs sync handlers, background tasks and computed vars on its loop. Each site below splits into:

- a pure compute or IO function run in `to_thread`;
- assignment of the result under `async with self`.

Sync handlers that do heavy work become `@rx.event(background=True)` handlers with a `_busy` guard, following the `logs.py` template and its test. The sites:

- **Data browser:** `scan` (whole-tree `get_index`) and `add_selected` (`load_selected`: full data file reads). Add async twins in `helao/ui/shared/data_browser` (`aget_index`, `aload_selected`) so the Bokeh browser keeps the sync API.
- **Data browser redraw:** `_rebuild` and the sync column/kind handlers, which downsample and publish charts.
- **Spectra pages:** `_load_and_draw`, `_draw` and the slider/text handlers that redraw. This is one change in `SpectraPageState`.
- **Wafer photo:**
  - `plate_photo.load_image` (boto3 GET, PIL decode) gets an async wrapper.
  - `_underlay_arg` becomes "cached image, otherwise fetch in a thread, then redraw".
  - `composition.plot` and the photo handlers follow.
- **Reflex operator:**
  - The first `session_backend()` build (`import_autolibs`) runs in a thread, and the app lifespan pre-warms it.
  - `param_store` read/write and `spec_parser` (`load_parser`, `spec_files`, `spec_fields`, `build_spec_sequence`) get async wrappers for the Reflex page.
  - The Bokeh operator keeps the sync API.
  - `test_standalone_operator.py` is the gate for the shared operator layers.
- **Bokeh:**
  - The document factory stays on the loop (it starts asyncio tasks).
  - `bokeh_launcher` pre-warms `import_autolibs` at startup, so the operator factory's first page load does not pay for it.
  - `get_sample_infos` (a sync, uncached plate-API call in a widget callback) reuses the platemap that `_fetch_then` already fetched.
- **Small reads that stay:** the `versions` launch-record read, the `has_credentials` `isfile`, the runner log open.
- **Tests:**
  - Each moved site's IO function runs off the loop thread (the `test_reflex_logs_page.py` pattern).
  - The existing page tests and browser checks still pass.

## 10. BATCH (batch-convert server, in a private deployment)

These changes are made and committed in that deployment's own repository:

- **Watchdog scan:** `BatchWatchdog._scan_once` does discovery plus `_is_stable` (`os.walk` + `stat` of every drop folder, every 30 s). Both move into one synchronous method called through `to_thread`. One scan runs at a time, so `_sig_cache` needs no lock.
- **File-drop watchdog:** `FileDropWatchdog.scan_once` (box notes, anneal) gets the same treatment for discovery.
- **`finish_installed`:** its `meta_glob` and sidecar write move into a thread.
- **`build_converter`:** its config read on the request path moves into a thread.
- **Tests:** the scan runs off the loop thread, and the existing watchdog tests still pass.

## 11. Phases and delivery

| Phase | Scope | Repo |
|---|---|---|
| 1 | SYNC sweep off the loop, single `.prg` read, day-complete index (section 4); S3 body (section 5) | parent |
| 2 | Record writer, data-file meta, queue export/import and routes (section 6); ANA (section 7); hook adapters and `.prg` writes (section 8) | parent |
| 3 | Reflex and Bokeh operator/visualizer sites (section 9) | parent |
| 4 | BATCH (section 10) | private deployment |

- Each phase gets its own plan, its own branch of commits on `unstable`, a full `run_tests.py` sweep compared with the baseline, and a push only after the owner approves.
- Phase 1 also gets a note1 check after deploy: restart SYNC, then time how long it takes to answer a request (with a client certificate) and how long the sweep runs.

## 12. Risks

- **Thread-pool exhaustion:** every offload shares the loop's default executor (`min(32, cpu+4)` threads), which Bokeh 3.10 callbacks also use. A long hispec pre-finish hook (up to 120 s of `time.sleep`) already holds one worker. Mitigation: none in this design. If starvation shows up, give a dedicated executor to the long-wait hooks.
- **Wider await windows:**
  - E-STOP checks that re-test `orch.active_experiment is not exp` after a write keep working, but the window between write and re-check grows.
  - The E-STOP race tests are the gate.
- **Index staleness:** a day indexed complete whose records are later changed without a folder-level mtime change and without an explicit `/finish_yml` would be missed by the sweep. Only the hand-back tools do this today, and they print the call. Deleting `sync_days_<key>.json` restores the full scan.
