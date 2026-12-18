# Off-Loop IO Phase 3 (Reflex and Bokeh operator/visualizer sites) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Reflex and Bokeh UI servers stay responsive while they scan run trees, read data files, fetch wafer photos, build spectra charts, import operator libraries and parse spec files: that work runs in `asyncio.to_thread`, never on the server's event loop.

**Architecture:** Each site splits into a blocking function over plain values (run with `await asyncio.to_thread(...)`) and an assignment of its result to state on the loop. Reflex handlers that redraw or read once per click become **foreground** `async def` handlers: Reflex 0.11 holds the tab's state lock across their awaits (`reflex_base/event/processor/base_state_processor.py:946`), so the tab's events stay in order while the loop is free. Existing background handlers (`scan`, `add_selected`, the pages' `plot`) copy state under `async with self`, compute in the thread, and drop a result whose chart `version` has moved on. The operator's library import is pre-warmed in a worker thread at startup (Reflex lifespan, Bokeh launcher), and the first per-session backend build runs in a thread.

**Tech Stack:** Python 3.14, asyncio (`asyncio.to_thread` only), Reflex 0.11.0, Bokeh 3.10, pytest.

**Spec:** `docs/superpowers/specs/2026-12-18-off-loop-io-design.md` (Phase 3 = section 9; the rule is section 3; risks are section 12).

## Open questions — defaults taken

The owner pre-authorized execution. Each default below is the safest reading; the cost if it is wrong is stated.

1. **Foreground `async def` handlers instead of `@rx.event(background=True)` + `_busy` for redraws and one-shot reads.** Spec 9 names the `logs.py` background template. That template fits a timer tick that may be dropped; a slider commit, an axis change or a spec selection may not be dropped and must not interleave with the next keystroke. A foreground async handler frees the loop (the goal, spec 2.1) and keeps today's per-tab ordering, so it adds no new race. Cost if wrong: a slow redraw still queues that one tab's later events, exactly as today; switching one handler to background later is local.
2. **No `aget_index` / `aload_selected` / `param_store` / `spec_parser` / `load_image` async twins in the shared modules.** Spec 3 says "no new wrapper module unless a site needs one twice", and each of these has one async caller. The Reflex call sites call `asyncio.to_thread` on the existing sync function (the Bokeh UIs keep the sync API untouched, which is what spec 9 wanted the twins for). Cost if wrong: none at runtime; a later second async caller adds the twin.
3. **The composition page's chart build stays on the loop; only its photo fetch moves.** Spec 9 says "`composition.plot` and the photo handlers follow" the photo change. `_underlay_arg` no longer fetches, so `plot` no longer does network or decode work on the loop. Cost if wrong: the composition draw (one scatter, one ternary, no disk) stays on the loop at its current ms scale.
4. **A wafer photo the 8-image cache has dropped is not refetched by a plain redraw.** `_underlay_arg` is a cache lookup only; on a miss it draws without the photo and says "choose it again". The photo handlers (`set_photo_choice`, `set_photo_opacity`) and the spectra pages' threaded draw fetch. Cost if wrong: an operator with more than 8 photos open across tabs re-chooses one.
5. **Sync `session_backend` callers stay sync** (`helao/ui/reflex/group.py:645` `_backend`, the spec tab's thread body). After the lifespan pre-warm the libraries are cached, so their build is cheap. Cost if wrong: a `/group` page opened in the first seconds after startup, before the pre-warm finishes, pays the import on the loop once.
6. **`previous_params.json` writes take a process-wide `threading.Lock`.** On the loop they were serialised for free; in threads, two tabs saving at once could lose one update (read-modify-write). Cost if wrong: none; the lock is held for one small JSON write.
7. **First backend builds take a process-wide `threading.Lock` with a re-check,** so two concurrent first builds for one session make one `RemoteBackend`, not two (the loser's poll tasks would leak). A sync caller that arrives while a thread holds the lock waits on the loop, no worse than building itself.
8. **The Bokeh pre-warm is a `prewarm(world_cfg, server_key)` coroutine on the app module,** called by `bokeh_launcher.py` only when the module defines it. Only `helao/deploy/base/servers/operator/standalone_operator.py` defines it. Cost if wrong: a deployment's own operator module (none known in this repo) would not be pre-warmed.
9. **The pre-existing failures in `test_reflex_plate_photo.py` (6) are fixed in Task 2,** because Task 2 rewrites the handlers they call. Their fake bound `EventHandler` objects instead of `.fn`. Cost if wrong: none; the baseline shrinks by 6.
10. **`dataset_rows`, `_refresh_index` (index filtering on a keystroke), `_refresh_axes` stay on the loop.** Spec 9 does not name them and they touch no disk. Cost if wrong: ms-scale pandas work on the loop for very large indexes.

## Spec conflicts

- Spec 9 asks for background handlers with a `_busy` guard; this plan uses foreground async handlers for redraws and one-shot reads (default 1).
- Spec 9 asks for async twins in `helao/ui/shared/data_browser` and async wrappers for `param_store`, `spec_parser` and `plate_photo.load_image`; spec 3 forbids wrappers with one caller. This plan follows spec 3 (default 2).

## Out of scope: private deployments

Reflex panels and Bokeh visualizer modules that live in private nested deployment repos under `helao/deploy/` are not surveyed or changed here. A heavy-IO site there is fixed in that deployment's own repo.

## Global Constraints

- Repo: `/mnt/STORAGE/repos/helao/helao-async`, branch `unstable`. Every git call uses `git -C /mnt/STORAGE/repos/helao/helao-async`.
- Offload idiom: `await asyncio.to_thread(...)` only. No new executor, no new wrapper module.
- Snapshot on the loop, work in the thread: only plain copies cross into a thread. Reflex hands list items back wrapped in `MutableProxy` (dataclasses included, `reflex/istate/proxy.py:588`); unwrap each with `getattr(x, "__wrapped__", x)` before it crosses.
- `encoding="utf-8"` on every text open/read/write.
- Never touch `/mnt/wd4` or any other `/mnt` network mount. Tests use `tmp_path` only.
- Public repo: never name private deployments (anything under `helao/deploy/*` except `base`, `test`, `hte`) in tracked files.
- Colours: none added. `helao/ui/shared/palette.py` stays the only source (`test_palette.py`).
- Reflex rules (`helao/ui/reflex/CLAUDE.md`): panel/page state bases stay mixins; no `while True` refresh loops; a handler bound to a button and to `rx.moment` takes its tick argument explicitly. No `class_name=` changes, so no manual bundle rebuild: the bundle stamp hashes every changed `helao/` module and the next launch rebuilds (warm `node_modules`, ~4 s). `helao/core/tests/test_reflex_bundle.py` is unaffected.
- Plan-authored tests must be falsifiable: each test step states why it fails against the current code.
- Test command: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest <files> -q -p no:cacheprovider` (from the repo root).
- Formatting: `.helao-env/.pixi/envs/default/bin/python -m black <changed files>` right before each commit.
- Commit trailers, on every commit:
  ```
  Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
  Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh
  ```
- Commits happen on the main thread only. No push until the owner approves.
- Known pre-existing failures (baseline): `test_reflex_bundle::test_server_links_hidden_in_hub_bundle`, `test_reflex_plate_photo` (x6, fixed by Task 2), one private-deployment E-STOP parity test.

## Review Focus

1. **A background draw finishing after a newer foreground redraw** (e.g. `add_selected` or a page's Plot still in its thread while the operator moves a slider) must not paint the older chart over the newer one. Covered in Task 1 (`test_a_rebuild_overtaken_by_a_newer_one_is_dropped`) and Task 3 (`test_a_draw_overtaken_by_a_newer_one_is_dropped`).
2. **A wafer photo whose S3 read fails** must leave the map drawn without the photo and the reason in `photo_note`, never raise out of the handler. Covered in Task 2 (`test_a_failed_image_fetch_draws_without_a_photo_and_names_it`, adapted).
3. **Two tabs saving parameters at the same moment** must both land in `previous_params.json`. Covered in Task 4 (`test_concurrent_saves_keep_both_entries`).
4. **Two events of one new session building its backend at once** must produce one `RemoteBackend`. Covered in Task 4 (`test_concurrent_first_builds_make_one_backend`).
5. **The spec tab on a station with no spec parser** must still say so and render, now that its handlers are async. Covered in Task 4 (`test_spec_tab_without_a_parser_says_so`).

---

## Before Task 1: capture the baseline

- [ ] **Step 0.1: Start the full sweep on the untouched tree (background command 1)**

```bash
D="${CLAUDE_JOB_DIR:-/mnt/STORAGE/repos/helao/helao-async/.omc/state}/offloop-p3"; mkdir -p "$D"
( cd /mnt/STORAGE/repos/helao/helao-async && PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python run_tests.py --json "$D/baseline.json" > "$D/baseline.log" 2>&1; echo $? > "$D/baseline.done" )
```

- [ ] **Step 0.2: Watch for the marker file (background command 2, started separately)**

```bash
D="${CLAUDE_JOB_DIR:-/mnt/STORAGE/repos/helao/helao-async/.omc/state}/offloop-p3"
for i in $(seq 1 720); do [ -f "$D/baseline.done" ] && break; sleep 15; done; echo "rc=$(cat "$D/baseline.done" 2>/dev/null || echo TIMEOUT)"; tail -5 "$D/baseline.log"
```

Expected: the watcher fires with `rc=` and a summary tail. Record the FAIL/TIMEOUT set from `baseline.json`; it should be the known pre-existing set. Task 1 may start while the sweep runs; if a sweep file collides with an edit, rerun that file.

---

### Task 1: Data browser scan, add and redraw off the loop (spec 9, "Data browser" and "Data browser redraw")

**Files:**
- Modify: `helao/ui/reflex/data_browser.py` (imports :31; `__all__` :13-29; new `rebuild_chart` after `dataset_rows` ~:256; `BrowserState.on_trace_kind/on_xcol/on_ycol` :344-360, `scan` :383-413, `add_selected` :415-438, `clear_plot` :440-446, `_rebuild` :485-508)
- Create: `helao/core/tests/test_reflex_data_browser_off_loop.py`
- Regression set: `helao/core/tests/test_reflex_data_browser.py`, `helao/deploy/test/tests/test_data_browser.py`, `helao/core/tests/test_reflex_routes_e2e.py`, `helao/core/tests/test_palette.py`

**Interfaces:**
- Consumes: `dbstate.chart_series`, `plots.traces`, `summary_rows` (all existing).
- Produces:
  - `data_browser.rebuild_chart(datasets: list, xcol: str, ycol: str, kind: str, panel_id: str, version: int) -> dict` with keys `version`, `payload` (`plots.ChartPayload`), `summary` (`list`), `unplottable` (`list[tuple[str, str]]`). Blocking.
  - `BrowserState._rebuild_args(self) -> tuple` (bumps `version`; call with the state lock held), `BrowserState._apply_rebuild(self, built: dict) -> None` (no-op when `built["version"] != self.version`), `async BrowserState._rebuild(self) -> None` (foreground handlers only).
  - `on_trace_kind`, `on_xcol`, `on_ycol`, `clear_plot` become `async def` foreground handlers.

- [ ] **Step 1: Write the failing tests**

Create `helao/core/tests/test_reflex_data_browser_off_loop.py`:

```python
"""Data browser I/O and redraws off the event loop (off-loop IO spec section 9).

Reflex 0.11 runs a background handler's code between ``async with self`` blocks
on its event loop, and a sync handler inline on it, so a run-tree walk, a data
file read or a whole-dataset downsample there stalls every tab on the server.
"""

import asyncio
import threading
from types import SimpleNamespace

from helao.core.tests.test_reflex_data_browser import run_tree  # noqa: F401 (fixture)
from helao.ui.reflex import data_browser as dbx

TOKEN = "t-off-loop"


def _bind(name):
    """The real handler or helper, or ``None`` where it does not exist yet."""
    fn = getattr(dbx.BrowserState, name, None)
    return getattr(fn, "fn", fn)


class _FakeBrowser:
    """Stands in for ``BrowserState`` and its background-event proxy."""

    def __init__(self):
        self.router = SimpleNamespace(session=SimpleNamespace(client_token=TOKEN))
        self.group, self.source = "RUNS", "RUNS_FINISHED"
        self.date_start = self.date_end = ""
        self.index_filter = ""
        self.index_rows_view, self.selected_positions = [], []
        self.index_total, self.index_truncated = 0, False
        self.status = self.error = ""
        self.scanning = False
        self._datasets = []
        self.xcol = self.ycol = ""
        self.axis_choices = []
        self.trace_kind = "line"
        self.chart_spec, self.chart_url, self.chart_layout = {}, "", ""
        self.version = 0
        self.summary_view = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def panel_key(self):
        return f"browser-{TOKEN}"

    _refresh_index = _bind("_refresh_index")
    _refresh_axes = _bind("_refresh_axes")
    _rebuild = _bind("_rebuild")
    _rebuild_args = _bind("_rebuild_args")
    _apply_rebuild = _bind("_apply_rebuild")
    scan = _bind("scan")
    add_selected = _bind("add_selected")
    on_xcol = _bind("on_xcol")


def _recording(monkeypatch, owner, name):
    """Wrap ``owner.name`` so each call records the thread it ran on."""
    seen = []
    real = getattr(owner, name)

    def wrapper(*a, **k):
        seen.append(threading.get_ident())
        return real(*a, **k)

    monkeypatch.setattr(owner, name, wrapper)
    return seen


async def _on_loop(coro):
    """Await ``coro`` and return the loop thread's ident."""
    loop_thread = threading.get_ident()
    await coro
    return loop_thread


def test_scan_walks_the_tree_off_the_event_loop(run_tree, monkeypatch):
    monkeypatch.setattr(dbx, "_config_root", lambda: run_tree)
    seen = _recording(monkeypatch, dbx.sources, "get_index")
    state = _FakeBrowser()
    try:
        loop_thread = asyncio.run(_on_loop(state.scan()))
        assert seen and loop_thread not in seen, "scan walked the tree on the loop"
        assert state.index_total >= 1 and state.scanning is False
    finally:
        dbx.INDEX_CACHE.drop(TOKEN)


def test_add_selected_reads_and_rebuilds_off_the_event_loop(run_tree, monkeypatch):
    df, _ = dbx.scan_index(run_tree, "RUNS_FINISHED", None, None)
    dbx.INDEX_CACHE.put(TOKEN, df)
    reads = _recording(monkeypatch, dbx.dbstate, "load_selected")
    draws = _recording(monkeypatch, dbx, "chart_series")
    state = _FakeBrowser()
    state.selected_positions = [0]
    try:
        loop_thread = asyncio.run(_on_loop(state.add_selected()))
        assert reads and loop_thread not in reads, "datasets read on the loop"
        assert draws and loop_thread not in draws, "chart rebuilt on the loop"
        assert len(state._datasets) == 1 and state.chart_url
    finally:
        dbx.INDEX_CACHE.drop(TOKEN)
        dbx.plots.STORE.drop(f"browser-{TOKEN}")


def test_choosing_an_axis_redraws_off_the_event_loop(run_tree, monkeypatch):
    df, _ = dbx.scan_index(run_tree, "RUNS_FINISHED", None, None)
    datasets, _ = dbx.load_positions(df, [0])
    state = _FakeBrowser()
    state._datasets = datasets
    state.axis_choices = dbx.axis_options(datasets)
    state.xcol = state.ycol = state.axis_choices[0]
    draws = _recording(monkeypatch, dbx, "chart_series")
    try:
        loop_thread = asyncio.run(_on_loop(state.on_xcol(state.axis_choices[-1])))
        assert draws and loop_thread not in draws, "chart rebuilt on the loop"
        assert state.xcol == state.axis_choices[-1] and state.chart_url
    finally:
        dbx.plots.STORE.drop(f"browser-{TOKEN}")


def test_a_rebuild_overtaken_by_a_newer_one_is_dropped():
    """Review focus 1: add_selected's thread finishing after an axis change
    must not paint the older chart over the newer one."""
    state = _FakeBrowser()
    older = state._rebuild_args()
    state._rebuild_args()  # a newer rebuild started meanwhile
    try:
        state._apply_rebuild(dbx.rebuild_chart(*older))
        assert state.chart_url == "" and state.summary_view == []
    finally:
        dbx.plots.STORE.drop(f"browser-{TOKEN}")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_reflex_data_browser_off_loop.py -q -p no:cacheprovider`
Expected: 4 failed.
- `test_scan_...`: `AssertionError: scan walked the tree on the loop` (`scan_index` is called inline in the background handler, on the loop thread).
- `test_add_selected_...`: `AssertionError: datasets read on the loop`.
- `test_choosing_an_axis_...`: `TypeError: object NoneType can't be used in 'await' expression` (`on_xcol` is a sync handler).
- `test_a_rebuild_overtaken_...`: `TypeError: 'NoneType' object is not callable` (`_rebuild_args` does not exist).

- [ ] **Step 3: Implement**

In `helao/ui/reflex/data_browser.py`:

1. Add `import asyncio` above `import threading` (:31), and `"rebuild_chart",` to `__all__` after `"dataset_rows",`.

2. After `dataset_rows` (ends ~:256), add:

```python
def rebuild_chart(datasets, xcol: str, ycol: str, kind: str, panel_id: str, version):
    """Downsample, publish and summarise the selected datasets.

    Blocking (whole-dataset numpy work and the chart's buffer build), so the
    page runs it through ``asyncio.to_thread``. Every argument is a plain value
    copied off the state on the loop.

    Returns:
        dict: ``version``, ``payload`` (a ``plots.ChartPayload``), ``summary``
        (table rows) and ``unplottable`` (``[(label, why)]``).
    """
    series, unplottable = chart_series(datasets, xcol, ycol, DEFAULT_MAX_POINTS)
    payload = plots.traces(
        series,
        kind=kind,
        x_label=xcol,
        y_label=ycol,
        panel_id=panel_id,
        version=version,
    )
    return {
        "version": version,
        "payload": payload,
        "summary": summary_rows(datasets, xcol, ycol),
        "unplottable": unplottable,
    }
```

3. Replace the three handlers `on_trace_kind`, `on_xcol`, `on_ycol` (:344-360) with:

```python
    @rx.event
    async def on_trace_kind(self, value: str):
        """Switch between line and scatter."""
        self.trace_kind = value
        await self._rebuild()

    @rx.event
    async def on_xcol(self, value: str):
        """Choose the x column."""
        self.xcol = value
        await self._rebuild()

    @rx.event
    async def on_ycol(self, value: str):
        """Choose the y column."""
        self.ycol = value
        await self._rebuild()
```

4. In `scan`, replace

```python
        df, error = scan_index(root, source, start.strip() or None, end.strip() or None)
```

with

```python
        # Off the loop (off-loop IO spec 9): the walk reads every record.
        df, error = await asyncio.to_thread(
            scan_index, root, source, start.strip() or None, end.strip() or None
        )
```

5. Replace the body of `add_selected` after its docstring with:

```python
        async with self:
            token = self.router.session.client_token
            positions = list(self.selected_positions)
            query = self.index_filter
        cached = INDEX_CACHE.get(token)
        # Off the loop (off-loop IO spec 9): each dataset is a whole-file read.
        datasets, skipped = await asyncio.to_thread(
            lambda: load_positions(filter_index(cached, query), positions)
        )

        async with self:
            self._datasets = self._datasets + datasets
            # Named, not silently dropped: an omitted trace with no explanation
            # is the worst way to present an unreadable file.
            self.error = (
                "; ".join(f"skipped {lbl}: {why}" for lbl, why in skipped)
                if skipped
                else ""
            )
            self._refresh_axes()
            args = self._rebuild_args()
        built = await asyncio.to_thread(rebuild_chart, *args)
        async with self:
            self._apply_rebuild(built)
```

6. Replace `clear_plot` (:440-446) with:

```python
    @rx.event
    async def clear_plot(self):
        """Drop every selected dataset."""
        self._datasets = []
        self.error = ""
        self._refresh_axes()
        await self._rebuild()
```

7. Replace `_rebuild` (:485-508) with:

```python
    def _rebuild_args(self) -> tuple:
        """Bump the chart version and copy what a rebuild reads.

        Call with the state lock held. The datasets are unwrapped from Reflex's
        ``MutableProxy`` so only plain objects cross into the worker thread.
        """
        self.version += 1
        datasets = [getattr(d, "__wrapped__", d) for d in self._datasets]
        return (
            datasets,
            self.xcol,
            self.ycol,
            self.trace_kind,
            self.panel_key(),
            self.version,
        )

    def _apply_rebuild(self, built: dict) -> None:
        """Assign a finished rebuild, unless a later one started since."""
        if built["version"] != self.version:
            return
        payload = built["payload"]
        self.chart_spec = payload.spec
        self.chart_url = payload.buffer_url
        self.chart_layout = payload.layout
        self.summary_view = built["summary"]
        self.status = f"{len(self._datasets)} dataset(s) selected"
        # Said out loud: a dataset that silently never appears on the chart is
        # indistinguishable from a broken plot.
        if built["unplottable"]:
            self.error = "; ".join(f"{lbl}: {why}" for lbl, why in built["unplottable"])

    async def _rebuild(self) -> None:
        """Recompute the chart and summary table in a worker thread.

        Foreground handlers only: Reflex holds the tab's state lock across the
        await, so the copy and the assignment see the same state.
        """
        built = await asyncio.to_thread(rebuild_chart, *self._rebuild_args())
        self._apply_rebuild(built)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_reflex_data_browser_off_loop.py helao/core/tests/test_reflex_data_browser.py helao/deploy/test/tests/test_data_browser.py helao/core/tests/test_reflex_routes_e2e.py helao/core/tests/test_palette.py -q -p no:cacheprovider`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
cd /mnt/STORAGE/repos/helao/helao-async
.helao-env/.pixi/envs/default/bin/python -m black helao/ui/reflex/data_browser.py helao/core/tests/test_reflex_data_browser_off_loop.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/ui/reflex/data_browser.py helao/core/tests/test_reflex_data_browser_off_loop.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "fix(reflex): data browser scans, reads and redraws off the event loop

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh"
```

---

### Task 2: Wafer photo fetched in a thread; `_underlay_arg` never fetches (spec 9, "Wafer photo")

**Files:**
- Modify: `helao/ui/shared/plate_photo.py` (imports :19; `__all__` :28-36; `load_image` :184-199; `_fetch_rgba` :202-214)
- Modify: `helao/ui/reflex/plate_photo.py` (imports :17-23; new `fetch_underlay` after `list_photos` ~:68; `PlatePhotoState._redraw_photo` :83-88, `_underlay_arg` :102-119, `set_photo_choice` :121-129, `set_photo_opacity` :131-137; new `_chosen_photo`, `_prefetch_photo`)
- Modify: `helao/ui/reflex/composition.py` (`_redraw_photo` :531-534)
- Modify: `helao/ui/reflex/spectra_page.py` (`_redraw_photo` :232-238; Task 3 replaces its body again)
- Modify: `helao/core/tests/_plate_photo_fakes.py` (`FakePhotoState` :98-129)
- Modify: `helao/core/tests/test_plate_photo.py` (fixture :19-23), `helao/core/tests/test_reflex_plate_photo.py` (fixture :23-27; tests :93-168), `helao/core/tests/test_reflex_composition.py` (fake :343-347; :906, :912), `helao/core/tests/test_reflex_uvvis.py` (imports; fake :102-105; :211, :216), `helao/core/tests/test_xafs.py` (fake :168), `helao/core/tests/test_xrds.py` (fake :181)
- Regression set: `helao/core/tests/test_plate_photo.py`, `helao/core/tests/test_reflex_plate_photo.py`, `helao/core/tests/test_reflex_plate_photo_pages.py`, `helao/core/tests/test_reflex_composition.py`, `helao/core/tests/test_reflex_uvvis.py`, `helao/core/tests/test_xafs.py`, `helao/core/tests/test_xrds.py`, `helao/core/tests/test_reflex_plots.py`

**Interfaces:**
- Consumes: nothing new.
- Produces:
  - `helao.ui.shared.plate_photo.cached_image(plate_api, underlay, max_px: int = UNDERLAY_MAX_PX) -> Optional[np.ndarray]`. Never fetches.
  - `helao.ui.shared.plate_photo._IMAGES` (module `OrderedDict`, the image cache; tests clear it). `_fetch_rgba(plate_api, uri, max_px)` loses its `created_at` argument and its `lru_cache`.
  - `helao.ui.reflex.plate_photo.fetch_underlay(chosen) -> tuple[Optional[tuple], Optional[str]]`: `((rgba, extent), "")` on success, `(None, reason)` on a failed read, `(None, None)` for no photo. Blocking on a cache miss; never raises.
  - `PlatePhotoState._chosen_photo(self) -> Optional[Underlay]`, `async PlatePhotoState._prefetch_photo(self) -> None`, `async PlatePhotoState._redraw_photo(self) -> None` (now a coroutine in every page), `async set_photo_choice`, `async set_photo_opacity` (foreground).

- [ ] **Step 1: Repair the photo fake and write the failing tests**

In `helao/core/tests/_plate_photo_fakes.py`, `FakePhotoState.__init__`: replace the binding loop and `_redraw_photo` with

```python
        for name in (
            "_load_photos",
            "_underlay_arg",
            "_chosen_photo",
            "_prefetch_photo",
            "set_photo_choice",
            "set_photo_opacity",
        ):
            fn = getattr(rpp.PlatePhotoState, name, None)
            if fn is not None:
                # @rx.event wraps a mixin's handlers in an EventHandler too;
                # .fn is the plain function.
                setattr(self, name, types.MethodType(getattr(fn, "fn", fn), self))

    async def _redraw_photo(self):
        self.redraws += 1
```

In `helao/core/tests/test_plate_photo.py` and `helao/core/tests/test_reflex_plate_photo.py`, change both lines of the `_fresh_cache` fixture from `plate_photo._fetch_rgba.cache_clear()` to `plate_photo._IMAGES.clear()`.

In `helao/core/tests/test_reflex_plate_photo.py`: add `import asyncio` and `import threading` at the top; wrap every `state.set_photo_choice(...)` and `state.set_photo_opacity(...)` call as `asyncio.run(state.set_photo_choice(...))` / `asyncio.run(state.set_photo_opacity(...))`:

```bash
cd /mnt/STORAGE/repos/helao/helao-async
perl -0pi -e 's/^(\s*)state\.(set_photo_choice|set_photo_opacity)\((.*?)\)(\s*#.*)?$/$1asyncio.run(state.$2($3))$4/mg' helao/core/tests/test_reflex_plate_photo.py
```

Then replace the last four lines of `test_a_successful_read_clears_a_previous_read_error` (from `api.loader = good` on) with

```python
    api.loader = good
    asyncio.run(state.set_photo_choice(state.photo_options[1]))  # choosing again refetches
    assert state._underlay_arg() is not None
    assert state.photo_note == ""
```

and append:

```python
def test_choosing_a_photo_fetches_it_off_the_event_loop(monkeypatch):
    """Off-loop IO spec 9: the S3 GET and PIL decode ran on the loop."""
    api = _with_api(monkeypatch, serving(top_row_red()))
    seen = []
    real = api.loader.get_bytes

    def recording(bucket, key):
        seen.append(threading.get_ident())
        return real(bucket, key)

    api.loader.get_bytes = recording
    state = FakePhotoState()
    state._load_photos(10197)

    async def run():
        await state.set_photo_choice(state.photo_options[1])
        return threading.get_ident()

    loop_thread = asyncio.run(run())
    assert seen and loop_thread not in seen, "photo fetched on the event loop"
    assert state._underlay_arg() is not None and state.redraws == 1


def test_underlay_arg_never_fetches(monkeypatch):
    """It runs inside a draw on the loop: a photo not yet fetched is skipped."""
    api = _with_api(monkeypatch, serving(top_row_red()))
    state = FakePhotoState()
    state._load_photos(10197)
    state.photo_choice = state.photo_options[1]  # chosen, never fetched
    assert state._underlay_arg() is None
    assert api.loader.calls == []
    assert "choose it again" in state.photo_note
```

In `helao/core/tests/test_reflex_composition.py`, in `_FakeCompositionState` after `_underlay_arg = ...` (:344) add

```python
    _chosen_photo = composition.CompositionState._chosen_photo
    _prefetch_photo = composition.CompositionState._prefetch_photo
```

and change :906 and :912 to `asyncio.run(state.set_photo_choice(state.photo_options[1]))` and `asyncio.run(state.set_photo_choice("off"))`.

In `helao/core/tests/test_reflex_uvvis.py`, add `import asyncio` after the module docstring; in `_FakeUvvisState` after `_underlay_arg = ...` (:103) add

```python
    _chosen_photo = page.UvvisState._chosen_photo
    _prefetch_photo = page.UvvisState._prefetch_photo
```

and change :211 and :216 to `asyncio.run(state.set_photo_choice(state.photo_options[1]))` and `asyncio.run(state.set_photo_choice("off"))`.

In `helao/core/tests/test_reflex_uvvis.py:207` and `helao/core/tests/test_reflex_composition.py:895`, the photo tests build a new plate API on every `_plate_api()` call; the image cache is keyed on the API object (as before, and production returns one cached instance), so the prefetch and the draw must see the same one. Replace each

```python
    monkeypatch.setattr(rpp, "_plate_api", lambda: serving(top_row_red()))
```

with

```python
    api = serving(top_row_red())
    monkeypatch.setattr(rpp, "_plate_api", lambda: api)
```

In `helao/core/tests/test_xafs.py` `_FakeXafsState` and `helao/core/tests/test_xrds.py` `_FakeXrdsState`, after their `_underlay_arg = ...` line add `_chosen_photo = page.XafsState._chosen_photo` / `_chosen_photo = page.XrdsState._chosen_photo` (the new `_underlay_arg` calls it on every map draw).

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_reflex_plate_photo.py helao/core/tests/test_plate_photo.py -q -p no:cacheprovider`
Expected: failures, among them
- `test_choosing_a_photo_fetches_it_off_the_event_loop`: `TypeError: object NoneType can't be used in 'await' expression` (`set_photo_choice` is sync and fetches inline);
- `test_underlay_arg_never_fetches`: `AssertionError` (`_underlay_arg` fetches and returns the photo);
- every `test_plate_photo.py` test: `AttributeError: module ... has no attribute '_IMAGES'`.

- [ ] **Step 3: Implement the shared cache**

In `helao/ui/shared/plate_photo.py`: replace `import functools` with `import threading` and add `from collections import OrderedDict` beside it; add `"cached_image",` to `__all__`. Replace `load_image` and `_fetch_rgba` (:184-214) with:

```python
#: Decoded photos, least recently used first; bounded by IMAGE_CACHE_SIZE.
#: A dict under a lock rather than functools.lru_cache, so cached_image can
#: answer without fetching.
_IMAGES: "OrderedDict[tuple, np.ndarray]" = OrderedDict()
_IMAGES_LOCK = threading.Lock()


def _image_key(plate_api, underlay: Underlay, max_px) -> tuple:
    # created_at is in the key: a re-post overwrites the same S3 key.
    return (plate_api, underlay.image_s3_uri, int(max_px), underlay.created_at)


def cached_image(plate_api, underlay: Underlay, max_px: int = UNDERLAY_MAX_PX):
    """The photo if :func:`load_image` already holds it, else ``None``.

    Never fetches, so code on an event loop may call it; on ``None``, fetch with
    :func:`load_image` in a worker thread.
    """
    key = _image_key(plate_api, underlay, max_px)
    with _IMAGES_LOCK:
        if key in _IMAGES:
            _IMAGES.move_to_end(key)
        return _IMAGES.get(key)


def load_image(plate_api, underlay: Underlay, max_px: int = UNDERLAY_MAX_PX):
    """The photo as a read-only ``(rows, cols, 4)`` uint8 RGBA array.

    Fetched with the plate API's own credentialed loader and downsampled with
    an area filter so the longer edge is at most *max_px* (never upscaled).
    Cached per ``(plate_api, image_s3_uri, max_px, created_at)``, so a redraw never
    refetches; a failure is not cached, so the next call retries. Blocking on a
    miss (an S3 GET and a PIL decode): code on an event loop calls it through
    ``asyncio.to_thread``.

    Raises:
        RuntimeError: When the plate API has no credentials loaded.
        Whatever the fetch or the decode raises.
    """
    hit = cached_image(plate_api, underlay, max_px)
    if hit is not None:
        return hit
    rgba = _fetch_rgba(plate_api, underlay.image_s3_uri, int(max_px))
    key = _image_key(plate_api, underlay, max_px)
    with _IMAGES_LOCK:
        _IMAGES[key] = rgba
        _IMAGES.move_to_end(key)
        while len(_IMAGES) > IMAGE_CACHE_SIZE:
            _IMAGES.popitem(last=False)
    return rgba


def _fetch_rgba(plate_api, uri: str, max_px: int) -> np.ndarray:
    loader = getattr(plate_api, "loader", None)
    if loader is None:
        raise RuntimeError("the plate API has no credentials loaded")
    bucket, key = split_s3_uri(uri)
    with Image.open(loader.get_bytes(bucket, key)) as img:
        rgba = img.convert("RGBA")
    rgba.thumbnail((max_px, max_px), Image.Resampling.BOX)
    array = np.array(rgba, dtype=np.uint8)
    # Shared by every caller through the cache, so no caller may edit it.
    array.setflags(write=False)
    return array
```

- [ ] **Step 4: Implement the Reflex mixin**

In `helao/ui/reflex/plate_photo.py`, add `import asyncio` above `import reflex as rx`. After `list_photos`, add:

```python
def fetch_underlay(chosen):
    """``(underlay, note)`` for the chosen ``Underlay``. Never raises.

    ``((rgba, extent), "")`` on success, ``(None, why)`` when the fetch or decode
    fails, ``(None, None)`` with no photo chosen (a ``None`` note means leave the
    note alone). Blocking on a cache miss (an S3 GET and a PIL decode), so pages
    call it through ``asyncio.to_thread``.
    """
    if chosen is None:
        return None, None
    try:
        rgba = plate_photo.load_image(_plate_api(), chosen)
    except Exception as exc:
        LOGGER.warning(f"could not read wafer photo {chosen.image_s3_uri}: {exc}")
        return None, f"wafer photo '{chosen.label}' could not be read: {exc}"
    return (rgba, chosen.extent), ""
```

In `PlatePhotoState`, replace `_redraw_photo` with

```python
    async def _redraw_photo(self) -> None:
        """Redraw the map; each page supplies its own."""
        raise NotImplementedError(
            f"{type(self).__name__} mixes in PlatePhotoState but defines no "
            f"_redraw_photo"
        )
```

replace `_underlay_arg`, `set_photo_choice` and `set_photo_opacity` with

```python
    def _chosen_photo(self):
        """The chosen ``Underlay``, or ``None`` with the photo off or stale."""
        if self.photo_choice == PHOTO_OFF:
            return None
        chosen = next((u for u in self._photos if u.label == self.photo_choice), None)
        # Unwrapped from Reflex's MutableProxy: it may cross into a thread.
        return getattr(chosen, "__wrapped__", chosen)

    def _underlay_arg(self):
        """``(rgba, extent)`` for the chosen photo if already fetched, or ``None``.

        Never fetches: this runs inside a draw on the event loop. The photo
        handlers fetch first (``_prefetch_photo``), so a miss means the image
        cache dropped it; the map is drawn without it and the note says so.
        """
        chosen = self._chosen_photo()
        if chosen is None:
            return None
        rgba = plate_photo.cached_image(_plate_api(), chosen)
        if rgba is None:
            if not self.photo_note:
                self.photo_note = (
                    f"wafer photo '{chosen.label}' is not loaded; "
                    f"choose it again to draw it"
                )
            return None
        self.photo_note = ""
        return rgba, chosen.extent

    async def _prefetch_photo(self) -> None:
        """Fetch the chosen photo into the image cache in a worker thread.

        Foreground handlers only (Reflex holds the state lock across the await).
        A failed read puts its reason in ``photo_note``.
        """
        chosen = self._chosen_photo()
        if chosen is None:
            return
        _underlay, note = await asyncio.to_thread(fetch_underlay, chosen)
        if note:
            self.photo_note = note

    @rx.event
    async def set_photo_choice(self, value: str):
        """Draw the chosen photo (or none) under the map.

        Async so the photo's S3 read and decode run in a worker thread
        (off-loop IO spec 9); foreground, so the redraw sees this choice.
        """
        self.photo_choice = value if value in self.photo_options else PHOTO_OFF
        if self._photos:
            # Clears a previous photo's read error; "no notes" and "no API"
            # notes only occur with nothing to choose, so they stay.
            self.photo_note = ""
        await self._prefetch_photo()
        await self._redraw_photo()

    @rx.event
    async def set_photo_opacity(self, value: list[float]):
        """Bound to the slider's ``on_value_commit``, so a drag redraws once."""
        opacity = float(value[0]) if value else plots.UNDERLAY_OPACITY
        self.photo_opacity = min(max(opacity, 0.0), 1.0)
        if self.photo_choice != PHOTO_OFF:
            await self._prefetch_photo()
            await self._redraw_photo()
```

In `helao/ui/reflex/composition.py`, replace `_redraw_photo` (:531-534) with

```python
    async def _redraw_photo(self) -> None:
        """PlatePhotoState's hook: a photo or opacity change keeps the selection.

        The photo is already in the image cache (``_prefetch_photo``), so this
        draw stays on the loop and does no network or decode work.
        """
        self.version += 1
        self._redraw_charts()
```

In `helao/ui/reflex/spectra_page.py`, change `def _redraw_photo(self) -> None:` (:232) to `async def _redraw_photo(self) -> None:`; its body stays `self._redraw()` until Task 3.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_plate_photo.py helao/core/tests/test_reflex_plate_photo.py helao/core/tests/test_reflex_plate_photo_pages.py helao/core/tests/test_reflex_composition.py helao/core/tests/test_reflex_uvvis.py helao/core/tests/test_xafs.py helao/core/tests/test_xrds.py helao/core/tests/test_reflex_plots.py -q -p no:cacheprovider`
Expected: all passed (the 6 baseline failures in `test_reflex_plate_photo.py` now pass).

- [ ] **Step 6: Commit**

```bash
cd /mnt/STORAGE/repos/helao/helao-async
F="helao/ui/shared/plate_photo.py helao/ui/reflex/plate_photo.py helao/ui/reflex/composition.py helao/ui/reflex/spectra_page.py helao/core/tests/_plate_photo_fakes.py helao/core/tests/test_plate_photo.py helao/core/tests/test_reflex_plate_photo.py helao/core/tests/test_reflex_composition.py helao/core/tests/test_reflex_uvvis.py helao/core/tests/test_xafs.py helao/core/tests/test_xrds.py"
.helao-env/.pixi/envs/default/bin/python -m black $F
git -C /mnt/STORAGE/repos/helao/helao-async add $F
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "fix(reflex): fetch wafer photos in a worker thread; draws only read the cache

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh"
```

---

### Task 3: Spectra pages draw off the loop (spec 9, "Spectra pages")

**Files:**
- Modify: `helao/ui/reflex/spectra_page.py` (imports :22-46; new `DrawInput`, `Drawn`, `draw_charts`, `_map_payload`, `_hist_payload`, `_spec_payload` before `class SpectraPageState` :80; `_load_and_draw` :171-210; `_redraw` :225-230; `_redraw_photo` :232-238; handlers `commit_wl_lo/hi` :252-260, `apply_wl_text` :270-277, `set_point_scale` :279-283, `set_overlay_spectra` :285-291; replace `_draw`, `_draw_map`, `_draw_histogram`, `_draw_spectra` :294-390; `on_map_select` :392-433)
- Modify: `helao/ui/reflex/xafs.py` (`set_x`, `set_y`, `_repair` :109-137)
- Modify: `helao/core/tests/test_reflex_uvvis.py` (fake :44-105; calls; new tests), `helao/core/tests/test_xafs.py` (fake :151-168; calls), `helao/core/tests/test_xrds.py` (fake :170-181; calls)
- Regression set: `helao/core/tests/test_reflex_uvvis.py`, `helao/core/tests/test_xafs.py`, `helao/core/tests/test_xrds.py`, `helao/core/tests/test_reflex_plate_photo_pages.py`, `helao/core/tests/test_uvvis_shared.py`, `helao/core/tests/test_reflex_routes_e2e.py`, `helao/core/tests/test_reflex_plots.py`

**Interfaces:**
- Consumes: `fetch_underlay(chosen)` and `PlatePhotoState._chosen_photo()` from Task 2.
- Produces:
  - `spectra_page.DrawInput` (frozen dataclass: `loaded`, `pm_rows`, `selected`, `wl_lo`, `wl_hi`, `point_scale`, `window_label`, `x_label`, `y_label`, `panel_key`, `version`, `photo`, `photo_opacity`).
  - `spectra_page.Drawn` (frozen dataclass: `version`, `map_payload`, `hist_payload`, `spec_payload`, `plotted`, `plotted_xs`, `plotted_ys`, `photo_note`).
  - `spectra_page.draw_charts(d: DrawInput) -> Drawn`. Blocking.
  - `SpectraPageState._draw_input(self) -> DrawInput`, `SpectraPageState._apply_drawn(self, drawn: Drawn) -> None`, `async SpectraPageState._draw(self)`, `async SpectraPageState._redraw(self)`. `commit_wl_lo`, `commit_wl_hi`, `apply_wl_text`, `set_point_scale`, `set_overlay_spectra`, `on_map_select` become `async def` foreground handlers; in `xafs.py`, `set_x`, `set_y`, `_repair` become async. `_draw_map`, `_draw_histogram`, `_draw_spectra` are removed.

- [ ] **Step 1: Update the page fakes and write the failing tests**

In `helao/core/tests/test_reflex_uvvis.py`:
- add `import threading` and `from helao.ui.reflex import spectra_page` to the imports;
- in `_FakeUvvisState.__init__`, add `self.status = self.error = ""`;
- in `_FakeUvvisState`, add after `def panel_key`:

```python
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False
```

- in its bindings, delete the `_draw_map`, `_draw_histogram`, `_draw_spectra` lines and add

```python
    _draw_input = getattr(page.UvvisState, "_draw_input", None)
    _apply_drawn = getattr(page.UvvisState, "_apply_drawn", None)
    _fit_window = page.UvvisState._fit_window
    _load_and_draw = page.UvvisState._load_and_draw
    set_point_scale = page.UvvisState.set_point_scale.fn  # type: ignore[attr-defined]
```

In `helao/core/tests/test_xafs.py` `_FakeXafsState` and `helao/core/tests/test_xrds.py` `_FakeXrdsState`: delete the `_draw_map`, `_draw_histogram`, `_draw_spectra` bindings and add (with `XafsState` / `XrdsState` as the class)

```python
    _draw_input = getattr(page.XafsState, "_draw_input", None)
    _apply_drawn = getattr(page.XafsState, "_apply_drawn", None)
```

Wrap the now-async calls in all three files:

```bash
cd /mnt/STORAGE/repos/helao/helao-async
perl -0pi -e 's/^(\s*)state\.(_draw|_redraw|commit_wl_lo|commit_wl_hi|apply_wl_text|set_point_scale|set_overlay_spectra|on_map_select|set_x|set_y|_repair)\((.*?)\)(\s*#.*)?$/$1asyncio.run(state.$2($3))$4/mg' helao/core/tests/test_reflex_uvvis.py helao/core/tests/test_xafs.py helao/core/tests/test_xrds.py
grep -nE "^\s*state\.(_draw|_redraw|commit_wl|apply_wl_text|set_point_scale|set_overlay_spectra|on_map_select|set_x|set_y)\(" helao/core/tests/test_reflex_uvvis.py helao/core/tests/test_xafs.py helao/core/tests/test_xrds.py
```

Expected from the grep: no output.

Append to `helao/core/tests/test_reflex_uvvis.py`:

```python
def _record_threads(monkeypatch, name):
    seen = []
    real = getattr(spectra_page.spectra, name)

    def wrapper(*a, **k):
        seen.append(threading.get_ident())
        return real(*a, **k)

    monkeypatch.setattr(spectra_page.spectra, name, wrapper)
    return seen


def test_a_window_change_redraws_off_the_event_loop(loaded, monkeypatch) -> None:
    """Off-loop IO spec 9: the stack, window means and three payload builds
    ran inline in a sync handler, on the loop."""
    seen = _record_threads(monkeypatch, "window_means")
    state = _FakeUvvisState(loaded)

    async def run():
        await state.commit_wl_lo([500.0])
        return threading.get_ident()

    loop_thread = asyncio.run(run())
    assert seen and loop_thread not in seen, "spectra drawn on the event loop"
    assert state.map_spec and state.hist_spec and state.spec_spec


def test_plot_stacks_and_draws_off_the_event_loop(loaded, monkeypatch) -> None:
    stacks = _record_threads(monkeypatch, "stack_for")
    state = _FakeUvvisState(loaded)

    async def fetch(chosen, progress):
        return 0, chosen

    async def run():
        await state._load_and_draw(loaded, None, fetch=fetch)
        return threading.get_ident()

    loop_thread = asyncio.run(run())
    assert stacks and loop_thread not in stacks, "spectra stacked on the loop"
    assert state.status == f"{len(loaded)} spectra loaded" and state.map_spec


def test_a_draw_overtaken_by_a_newer_one_is_dropped(loaded) -> None:
    """Review focus 1: a Plot still in its thread when a slider redraws must
    not paint its older charts over the newer ones."""
    state = _FakeUvvisState(loaded)
    older = state._draw_input()
    state.version += 1  # a newer draw started meanwhile
    state._apply_drawn(spectra_page.draw_charts(older))
    assert state.map_spec == {} and state._plotted == []
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_reflex_uvvis.py helao/core/tests/test_xafs.py helao/core/tests/test_xrds.py -q -p no:cacheprovider`
Expected: failures, because the current code draws synchronously on the loop through the per-chart methods the fakes no longer bind:
- `test_a_window_change_redraws_off_the_event_loop`: `TypeError: object NoneType can't be used in 'await' expression` (`commit_wl_lo` is sync);
- `test_plot_stacks_and_draws_off_the_event_loop`: `AttributeError: '_FakeUvvisState' object has no attribute '_draw_map'` (the current `_load_and_draw` stacks on the loop, then calls the sync `_draw`);
- `test_a_draw_overtaken_...`: `TypeError: 'NoneType' object is not callable` (`_draw_input` does not exist);
- the wrapped existing calls: `ValueError: a coroutine was expected, got None` or the same `_draw_map` `AttributeError`.

After Step 4, `test_plot_stacks_...`'s thread assertion is the one that fails if `stack_for` moves back onto the loop.

- [ ] **Step 3: Implement the pure draw**

In `helao/ui/reflex/spectra_page.py`, add `import asyncio` and `from dataclasses import dataclass` above `from typing import ...`, change that line to `from typing import Any, ClassVar, Optional`, and change the plate-photo import to `from helao.ui.reflex.plate_photo import PlatePhotoState, fetch_underlay, photo_controls`. Before `class SpectraPageState`, add:

```python
@dataclass(frozen=True)
class DrawInput:
    """Everything one redraw reads, copied off the page state on the loop."""

    loaded: tuple
    pm_rows: tuple
    #: ``({"key", "label"}, ...)``: copies of the clicked samples.
    selected: tuple
    wl_lo: float
    wl_hi: float
    point_scale: float
    window_label: str
    x_label: str
    y_label: str
    panel_key: str
    version: int
    #: The chosen ``Underlay``, or ``None``.
    photo: Any
    photo_opacity: float


@dataclass(frozen=True)
class Drawn:
    """One redraw's results. ``map_payload`` is ``None`` with no platemap,
    which leaves the map and the plotted samples as they were."""

    version: int
    map_payload: Any
    hist_payload: Any
    spec_payload: Any
    plotted: tuple
    plotted_xs: tuple
    plotted_ys: tuple
    #: ``None``: leave ``photo_note`` alone.
    photo_note: Optional[str]


def draw_charts(d: DrawInput) -> Drawn:
    """The map, histogram and spectrum charts for one redraw.

    Blocking (numpy over every loaded spectrum, three payload builds, and a
    wafer-photo fetch on a cache miss), so pages run it through
    ``asyncio.to_thread``.
    """
    grid, stack, loaded = spectra.stack_for(d.loaded)
    means = spectra.window_means(grid, stack, d.wl_lo, d.wl_hi)
    map_payload, plotted, xs, ys, note = _map_payload(d, loaded, means)
    return Drawn(
        version=d.version,
        map_payload=map_payload,
        hist_payload=_hist_payload(d, means),
        spec_payload=_spec_payload(d, grid, stack, loaded),
        plotted=tuple(plotted),
        plotted_xs=tuple(xs),
        plotted_ys=tuple(ys),
        photo_note=note,
    )


def _map_payload(d: DrawInput, loaded, means) -> tuple:
    if not d.pm_rows:
        return None, (), (), (), None
    by_sample = {row["sample_no"]: row for row in d.pm_rows}
    kept, xs, ys, values = [], [], [], []
    for record, mean in zip(loaded, means):
        row = by_sample.get(record.sample_no)
        if row is None or not np.isfinite(mean):
            continue
        kept.append(record)
        xs.append(row["x"])
        ys.append(row["y"])
        values.append(float(mean))
    where = {spectra.record_key(r): i for i, r in enumerate(kept)}
    rings = [
        (xs[where[s["key"]]], ys[where[s["key"]]], index)
        for index, s in enumerate(d.selected)
        if s["key"] in where
    ]
    underlay, note = fetch_underlay(d.photo)
    payload = plots.scatter_map(
        xs,
        ys,
        values=values or None,
        x_label="x (mm)",
        y_label="y (mm)",
        value_label=d.window_label,
        square=True,
        colormap=WINDOW_COLORMAP,
        colorbar=True,
        size=plots.DEFAULT_POINT_SIZE * d.point_scale,
        rings=rings,
        underlay=underlay,
        underlay_opacity=d.photo_opacity,
        panel_id=f"{d.panel_key}-map",
        version=d.version,
    )
    return payload, kept, xs, ys, note


def _hist_payload(d: DrawInput, means):
    return plots.histogram(
        {d.window_label: list(means)},
        bins=30,
        x_label=d.window_label,
        panel_id=f"{d.panel_key}-hist",
        version=d.version,
    )


def _spec_payload(d: DrawInput, grid, stack, loaded):
    rows = {spectra.record_key(r): i for i, r in enumerate(loaded)}
    series = [
        {"label": s["label"], "x": grid, "y": stack[rows[s["key"]]]}
        for s in d.selected
        if s["key"] in rows
    ]
    # Pad a zero-width window by half a grid step each side, so the band
    # shows the one point the window mean then reads.
    step = float(np.median(np.diff(grid))) if grid.size > 1 else 0.0
    lo, hi = sorted((d.wl_lo, d.wl_hi))
    if hi - lo < step:
        lo, hi = lo - step / 2, hi + step / 2
    return plots.spectra_over_background(
        (grid, stack.mean(axis=0)),
        series,
        window=(lo, hi),
        x_label=d.x_label,
        y_label=d.y_label,
        panel_id=f"{d.panel_key}-spec",
        version=d.version,
    )
```

- [ ] **Step 4: Implement the state side**

In `SpectraPageState`:

1. In `_load_and_draw`, replace everything from `grid, _stack, loaded = spectra.stack_for(chosen)` to the end of the method with

```python
        plain = [getattr(r, "__wrapped__", r) for r in chosen]
        grid, _stack, loaded = await asyncio.to_thread(spectra.stack_for, plain)
        async with self:
            self._loaded = loaded
            if not loaded:
                self.error = "none of these spectra could be read"
                self.status = ""
                return
            self._fit_window(grid)
            failed = f", {failures} unreadable" if failures else ""
            self.status = f"{len(loaded)} spectra loaded{failed}"
            self.version += 1
            todo = self._draw_input()
        drawn = await asyncio.to_thread(draw_charts, todo)
        async with self:
            self._apply_drawn(drawn)
```

2. Replace `_redraw` and `_redraw_photo` with

```python
    async def _redraw(self) -> None:
        """Redraw after a window, size or selection change, keeping selection."""
        if not self._loaded:
            return
        self.version += 1
        await self._draw()

    async def _redraw_photo(self) -> None:
        """PlatePhotoState's hook for the three spectra pages.

        This mixin inherits PlatePhotoState, so this overrides its raising
        default by ordinary inheritance.
        """
        await self._redraw()
```

3. Make these handlers `async def` and `await` their redraw: `commit_wl_lo`, `commit_wl_hi` (`self._redraw()` -> `await self._redraw()`), `apply_wl_text`, `set_point_scale`, `set_overlay_spectra`, and `on_map_select` (its final `self._redraw()`). The `@rx.event` decorator stays; nothing else in their bodies changes. Add to the docstring of `commit_wl_lo` one line: `Async: the redraw runs in a worker thread (off-loop IO spec 9).`

4. Replace `_draw`, `_draw_map`, `_draw_histogram`, `_draw_spectra` (keep `_window_label` between them) with

```python
    def _draw_input(self) -> DrawInput:
        """Copy what a redraw reads. Call with the state lock held."""
        return DrawInput(
            loaded=tuple(getattr(r, "__wrapped__", r) for r in self._loaded),
            pm_rows=tuple(dict(row) for row in self._pm_rows),
            selected=tuple(dict(s) for s in self._selected),
            wl_lo=self.wl_lo,
            wl_hi=self.wl_hi,
            point_scale=self.point_scale,
            window_label=self._window_label(),
            x_label=self._x_label(),
            y_label=self._y_label(),
            panel_key=self.panel_key(),
            version=self.version,
            photo=self._chosen_photo(),
            photo_opacity=self.photo_opacity,
        )

    def _apply_drawn(self, drawn: Drawn) -> None:
        """Assign a finished redraw, unless a later one started since."""
        if drawn.version != self.version:
            return
        if drawn.map_payload is not None:
            self._plotted = list(drawn.plotted)
            self._plotted_xs = list(drawn.plotted_xs)
            self._plotted_ys = list(drawn.plotted_ys)
            self.map_spec, self.map_url, self.map_layout = (
                drawn.map_payload.spec,
                drawn.map_payload.buffer_url,
                drawn.map_payload.layout,
            )
        self.hist_spec, self.hist_url, self.hist_layout = (
            drawn.hist_payload.spec,
            drawn.hist_payload.buffer_url,
            drawn.hist_payload.layout,
        )
        self.spec_spec, self.spec_url, self.spec_layout = (
            drawn.spec_payload.spec,
            drawn.spec_payload.buffer_url,
            drawn.spec_payload.layout,
        )
        if drawn.photo_note is not None:
            self.photo_note = drawn.photo_note

    async def _draw(self) -> None:
        """Draw the three charts in a worker thread (off-loop IO spec 9).

        Foreground handlers only: Reflex holds the tab's state lock across the
        await, so the copy and the assignment see the same state.
        """
        self._apply_drawn(await asyncio.to_thread(draw_charts, self._draw_input()))
```

In `helao/ui/reflex/xafs.py`, replace `set_x`, `set_y` and `_repair` (:109-137) with

```python
    @rx.event
    async def set_x(self, value: str):
        self.x_choice = value
        await self._repair()

    @rx.event
    async def set_y(self, value: str):
        self.y_choice = value
        await self._repair()

    async def _repair(self) -> None:
        """Re-pair the loaded arrays after an x or y change; no refetch.

        The re-pair (a sort and a cache write per analysis) and the stack run
        in a worker thread (off-loop IO spec 9).
        """
        self.x_unit = unit_of(self.x_choice)
        if not self._base:
            return
        base = [getattr(r, "__wrapped__", r) for r in self._base]
        x_choice, y_choice = self.x_choice, self.y_choice

        def _pair():
            loaded = xafs.with_series(base, x_choice, y_choice)
            return loaded, spectra.stack_for(loaded)[0]

        loaded, grid = await asyncio.to_thread(_pair)
        self._loaded = loaded
        if not self._loaded:
            self.error = f"no loaded analysis has both {x_choice} and {y_choice}"
            return
        self.error = ""
        # Keep the clicked samples, now keyed by the new pair.
        pair = f"{x_choice}|{y_choice}"
        for s in self._selected:
            s["key"] = f"{s['key'].split(':', 1)[0]}:{pair}"
        self._fit_window(grid)
        await self._redraw()
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_reflex_uvvis.py helao/core/tests/test_xafs.py helao/core/tests/test_xrds.py helao/core/tests/test_reflex_plate_photo_pages.py helao/core/tests/test_reflex_plate_photo.py helao/core/tests/test_uvvis_shared.py helao/core/tests/test_reflex_routes_e2e.py helao/core/tests/test_reflex_plots.py -q -p no:cacheprovider`
Expected: all passed.

- [ ] **Step 6: Commit**

```bash
cd /mnt/STORAGE/repos/helao/helao-async
F="helao/ui/reflex/spectra_page.py helao/ui/reflex/xafs.py helao/core/tests/test_reflex_uvvis.py helao/core/tests/test_xafs.py helao/core/tests/test_xrds.py"
.helao-env/.pixi/envs/default/bin/python -m black $F
git -C /mnt/STORAGE/repos/helao/helao-async add $F
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "fix(reflex): spectra pages stack and draw in a worker thread

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh"
```

---

### Task 4: Reflex operator: library import, backend build, saved parameters and spec tab off the loop (spec 9, "Reflex operator")

**Files:**
- Modify: `helao/ui/shared/operator/orch_backend.py` (new `import_operator_libraries` before `class RemoteBackend` :47; `RemoteBackend.__init__` :66-77)
- Modify: `helao/ui/reflex/operator.py` (`__all__` :30-80; `save_values` :684-691; new `_SAVE_LOCK`, `_BUILD_LOCK`, `asession_backend`, `prewarm_libraries`, `spec_view` near `session_backend` :872-899; call sites in `select_queue_row` :1087, `poll_once` :1168, `control` :1206, `move` :1224, `remove` :1236, `enqueue` :1901, `_add` :2284, `flush` :2371, `refresh_history` :2400; `OperatorLibState._remember` :1691-1725, `load_libraries` :1747-1773, `load_last_params` :1845-1869, `enqueue` :1909-1913; `OperatorPlanState._add` :2309; `OperatorSpecState` :3518-3636)
- Modify: `helao/ui/reflex/app.py` (operator import :138-144; `_ingest_lifespan` :1012-1035)
- Create: `helao/core/tests/test_reflex_operator_off_loop.py`
- Regression set: `helao/core/tests/test_reflex_operator.py`, `helao/core/tests/test_operator_param_store.py`, `helao/core/tests/test_operator_spec_parser.py`, `helao/core/tests/test_operator_param_forms.py`, `helao/core/tests/test_orch_backend_group.py`, `helao/core/tests/test_reflex_group.py`, `helao/core/tests/test_reflex_group_multi.py`, `helao/core/tests/test_reflex_config.py`, `helao/core/tests/test_reflex_routes_e2e.py`, `helao/deploy/base/tests/test_standalone_operator.py`, `helao/deploy/base/tests/test_standalone_operator_mount.py`

**Interfaces:**
- Consumes: `import_autolibs` (unchanged; its process cache `_AUTOLIB_CACHE` is what the pre-warm fills).
- Produces:
  - `orch_backend.import_operator_libraries(world_cfg: dict, helaodirs) -> tuple` returning `(experiment_lib, experiment_codehash, sequence_lib, sequence_codehash)`. Blocking. Task 5 uses it.
  - `operator.asession_backend(token: str, orch_key: Optional[str] = None)` (coroutine; same result as `session_backend`).
  - `operator.prewarm_libraries() -> None` (coroutine; never raises).
  - `operator.spec_view(server_cfg: dict, selected: str, token: str, paths: Optional[dict] = None) -> dict` with keys `enabled`, and when enabled `parser_note`, `paths`, `selected`, `fields`, `status` (`None` = leave the status). Blocking.
  - `OperatorLibState._remember_args(self, kind, name, fields=None) -> Optional[tuple]` replaces `_remember`.
  - `OperatorLibState.load_last_params`, `OperatorSpecState.on_mount`, `reload_specs`, `select_spec` become `async def` foreground handlers; `OperatorSpecState._parser`, `_refresh`, `_select` are removed (replaced by `_load_view`, `_apply_view`).

- [ ] **Step 1: Write the failing tests**

Create `helao/core/tests/test_reflex_operator_off_loop.py`:

```python
"""Reflex operator I/O off the event loop (off-loop IO spec section 9).

The first backend build imports every experiment and sequence library the
config names; the spec tab executes the deployment's parser file and parses
spec files; saved parameters are a JSON read-modify-write. All of it ran on
the Reflex loop.
"""

import asyncio
import threading
import time
from types import SimpleNamespace

from helao.ui.reflex import operator as opx
from helao.ui.shared.operator import orch_backend, param_store, spec_parser

TOKEN = "t-op-off-loop"


def _recording(monkeypatch, owner, name, result=None, delay=0.0):
    """Replace ``owner.name``; record each call's thread. ``result`` callable or value."""
    seen = []
    real = getattr(owner, name)

    def wrapper(*a, **k):
        seen.append(threading.get_ident())
        if delay:
            time.sleep(delay)
        if result is None:
            return real(*a, **k)
        return result(*a, **k) if callable(result) else result

    monkeypatch.setattr(owner, name, wrapper)
    return seen


async def _loop_thread_of(coro):
    loop_thread = threading.get_ident()
    await coro
    return loop_thread


def _bind(cls, name):
    fn = getattr(cls, name, None)
    return getattr(fn, "fn", fn)


def _settings(monkeypatch, world_cfg):
    monkeypatch.setitem(opx._SETTINGS, "world_cfg", world_cfg)
    monkeypatch.setitem(opx._SETTINGS, "server_key", "OP")


def test_first_backend_build_runs_off_the_event_loop(monkeypatch):
    _settings(monkeypatch, {"servers": {}})
    built = object()
    seen = _recording(monkeypatch, opx, "make_backend", result=lambda *a: built)
    try:
        backend = None

        async def run():
            nonlocal backend
            backend = await opx.asession_backend(TOKEN)

        loop_thread = asyncio.run(_loop_thread_of(run()))
        assert backend is built
        assert seen and loop_thread not in seen, "backend built on the loop"
    finally:
        opx.BACKENDS.drop(TOKEN)


def test_concurrent_first_builds_make_one_backend(monkeypatch):
    """Review focus 4: two events of a new session must share one backend."""
    _settings(monkeypatch, {"servers": {}})
    seen = _recording(
        monkeypatch, opx, "make_backend", result=lambda *a: object(), delay=0.05
    )
    try:

        async def run():
            return await asyncio.gather(
                opx.asession_backend(TOKEN), opx.asession_backend(TOKEN)
            )

        first, second = asyncio.run(run())
        assert first is second and len(seen) == 1
    finally:
        opx.BACKENDS.drop(TOKEN)


def test_prewarm_imports_the_libraries_off_the_event_loop(monkeypatch, tmp_path):
    _settings(
        monkeypatch,
        {"root": str(tmp_path), "servers": {"ORCH": {"group": "orchestrator"}}},
    )
    monkeypatch.setattr(
        opx,
        "_VisShim",
        lambda cfg, key: SimpleNamespace(
            world_cfg=cfg, helaodirs=SimpleNamespace(user_exp=None, user_seq=None)
        ),
    )
    seen = _recording(
        monkeypatch,
        orch_backend,
        "import_operator_libraries",
        result=lambda *a: ({}, {}, {}, {}),
    )
    loop_thread = asyncio.run(_loop_thread_of(opx.prewarm_libraries()))
    assert seen and loop_thread not in seen, "libraries imported on the loop"


class _FakeLib:
    def __init__(self):
        self.router = SimpleNamespace(session=SimpleNamespace(client_token=TOKEN))
        self.mode, self.selected_name = "sequence", "seq_a"
        self._items = {"sequence": [], "experiment": []}
        self._fields = [
            {"name": "alpha", "kind": "int", "default": "1", "help": "", "argtype": int}
        ]
        self._values = {("sequence", "seq_a"): {"alpha": "4"}}
        self.param_rows = [["alpha", "int", "1", ""]]
        self.sequence_label = self.campaign_name = self.campaign_uuid = ""
        self.save_params = True
        self.status = self.error = ""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    _record_param = _bind(opx.OperatorLibState, "_record_param")
    _remember = _bind(opx.OperatorLibState, "_remember")
    _remember_args = _bind(opx.OperatorLibState, "_remember_args")
    load_last_params = _bind(opx.OperatorLibState, "load_last_params")
    enqueue = _bind(opx.OperatorLibState, "enqueue")


def test_load_last_params_reads_the_store_off_the_event_loop(monkeypatch, tmp_path):
    param_store.write_params(
        str(tmp_path), "seq", "seq_a", {"alpha": 7}, meta={"sequence_label": "L"}
    )
    monkeypatch.setattr(opx, "config_root", lambda: str(tmp_path))
    seen = _recording(monkeypatch, param_store, "_load")
    state = _FakeLib()
    loop_thread = asyncio.run(_loop_thread_of(state.load_last_params()))
    assert seen and loop_thread not in seen, "previous_params.json read on the loop"
    assert state.sequence_label == "L" and state.param_rows[0][2] == "7"


def test_enqueue_saves_parameters_off_the_event_loop(monkeypatch, tmp_path):
    monkeypatch.setattr(opx, "config_root", lambda: str(tmp_path))

    async def fake_enqueue(*a, **k):
        return "enqueued seq_a", ""

    async def fake_backend(*a, **k):
        return object()

    monkeypatch.setattr(opx, "enqueue_sequence", fake_enqueue)
    monkeypatch.setattr(opx, "asession_backend", fake_backend, raising=False)
    monkeypatch.setattr(opx, "session_backend", lambda *a: object())
    seen = _recording(monkeypatch, param_store, "write_params")
    state = _FakeLib()
    loop_thread = asyncio.run(_loop_thread_of(state.enqueue()))
    assert seen and loop_thread not in seen, "previous_params.json written on the loop"
    assert param_store.read_params(str(tmp_path), "seq", "seq_a") == {"alpha": 4}


def test_concurrent_saves_keep_both_entries(tmp_path, monkeypatch):
    """Review focus 3: two tabs saving at once must not lose one update."""
    real_load = param_store._load

    def slow_load(root):
        store = real_load(root)
        time.sleep(0.05)  # widen the read-modify-write window
        return store

    monkeypatch.setattr(param_store, "_load", slow_load)
    root = str(tmp_path)
    threads = [
        threading.Thread(
            target=opx.save_values, args=(root, "sequence", name, {"v": 1})
        )
        for name in ("seq_a", "seq_b")
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert param_store.read_params(root, "seq", "seq_a") == {"v": 1}
    assert param_store.read_params(root, "seq", "seq_b") == {"v": 1}


class _FakeSpec:
    def __init__(self, server_cfg):
        self.router = SimpleNamespace(session=SimpleNamespace(client_token=TOKEN))
        self._cfg = server_cfg
        self.spec_names, self.selected_spec = [], ""
        self.param_rows = []
        self.enabled = False
        self.parser_note = self.status = self.error = ""
        self._paths, self._fields, self._values = {}, [], {}

    def _server_cfg(self):
        return self._cfg

    for _name in ("_parser", "_refresh", "_select", "_load_view", "_apply_view"):
        locals()[_name] = _bind(opx.OperatorSpecState, _name)
    on_mount = _bind(opx.OperatorSpecState, "on_mount")
    select_spec = _bind(opx.OperatorSpecState, "select_spec")


SPEC_CFG = {
    "params": {
        "seqspec_parser_path": "/abs/parser.py",
        "seqspec_folder_path": "/abs/specs",
    }
}


def test_spec_tab_loads_parser_and_fields_off_the_event_loop(monkeypatch):
    loads = _recording(monkeypatch, spec_parser, "load_parser", result=object())
    lists = _recording(
        monkeypatch, spec_parser, "spec_files", result=["/abs/specs/a.json"]
    )
    parses = _recording(
        monkeypatch,
        spec_parser,
        "spec_fields",
        result=[{"name": "p", "kind": "str", "default": "1", "help": ""}],
    )
    monkeypatch.setattr(opx, "session_backend", lambda *a: None)
    state = _FakeSpec(SPEC_CFG)
    loop_thread = asyncio.run(_loop_thread_of(state.on_mount()))
    for seen in (loads, lists, parses):
        assert seen and loop_thread not in seen, "spec tab work ran on the loop"
    assert state.enabled and state.spec_names == ["a.json"]
    assert state.param_rows == [["p", "str", "1", ""]]


def test_spec_tab_without_a_parser_says_so(monkeypatch):
    """Review focus 5: an unconfigured station still renders its note."""
    monkeypatch.setattr(spec_parser, "load_parser", lambda path: None)
    state = _FakeSpec({"params": {}})
    asyncio.run(_loop_thread_of(state.on_mount()))
    assert state.enabled is False
    assert state.status == "no spec parser is configured for this station"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_reflex_operator_off_loop.py -q -p no:cacheprovider`
Expected: 9 failed.
- the two backend tests: `AttributeError: module 'helao.ui.reflex.operator' has no attribute 'asession_backend'`;
- prewarm: `AttributeError: ... has no attribute 'import_operator_libraries'`;
- `load_last_params`, `on_mount` (x2): `TypeError: object NoneType can't be used in 'await' expression` (sync handlers);
- `enqueue`: `AssertionError: previous_params.json written on the loop` (`_remember` writes inside `async with self`);
- `test_concurrent_saves_keep_both_entries`: `AssertionError` (one entry lost: no lock around the read-modify-write).

- [ ] **Step 3: Implement the shared library import**

In `helao/ui/shared/operator/orch_backend.py`, before `class RemoteBackend`, add:

```python
def import_operator_libraries(world_cfg: dict, helaodirs) -> tuple:
    """``(experiment_lib, experiment_codehash, sequence_lib, sequence_codehash)``.

    Blocking the first time: it imports every library module the config names.
    ``import_autolibs`` caches the result per process, so both operator UIs call
    this in a worker thread at startup (``prewarm``) and every later backend
    build hits the cache.
    """
    exp_lib, exp_hash, _ = import_autolibs(
        world_config_dict=world_cfg,
        lib_dir=None,
        user_lib_dir=helaodirs.user_exp,
        lib_type="experiment",
    )
    seq_lib, seq_hash, _ = import_autolibs(
        world_config_dict=world_cfg,
        lib_dir=None,
        user_lib_dir=helaodirs.user_seq,
        lib_type="sequence",
    )
    return exp_lib, exp_hash, seq_lib, seq_hash
```

and in `RemoteBackend.__init__`, replace the two `import_autolibs(...)` assignments with

```python
        (
            self.experiment_lib,
            self.experiment_codehash,
            self.sequence_lib,
            self.sequence_codehash,
        ) = import_operator_libraries(vis.world_cfg, vis.helaodirs)
```

- [ ] **Step 4: Implement backend build, pre-warm and saved parameters**

In `helao/ui/reflex/operator.py`:

1. Add `"asession_backend",`, `"prewarm_libraries",` and `"spec_view",` to `__all__` after `"session_backend",`.

2. Replace `save_values` (:684-691) with

```python
#: Serialises previous_params.json's read-modify-write across worker threads.
_SAVE_LOCK = threading.Lock()


def save_values(root: str, kind: str, name: str, params: dict, meta=None) -> bool:
    """Remember the parameters used for one library item.

    Blocking (a JSON read-modify-write), so handlers call it through
    ``asyncio.to_thread``; the lock keeps two tabs' saves from losing one.
    """
    from helao.ui.shared.operator import param_store

    key = store_kind(kind)
    if not key:
        return False
    with _SAVE_LOCK:
        return param_store.write_params(root, key, name, params, meta=meta)
```

3. Under `_SETTINGS_LOCK = threading.Lock()` (:810) add

```python
#: Serialises first backend builds, so one session never gets two backends.
_BUILD_LOCK = threading.Lock()
```

and in `session_backend` replace everything from `with _SETTINGS_LOCK:` to the final `return backend` with

```python
    with _BUILD_LOCK:
        backend = BACKENDS.get(reg_key)  # built by a concurrent caller meanwhile
        if backend is not None:
            return backend
        with _SETTINGS_LOCK:
            settings = dict(_SETTINGS)
        if not settings.get("world_cfg"):
            return None
        try:
            backend = make_backend(
                settings["world_cfg"],
                settings["server_key"],
                orch_key or settings.get("orch_key"),
            )
        except Exception as exc:
            LOGGER.warning(f"operator backend could not be built: {exc}")
            return None
        BACKENDS.put(reg_key, backend)
        return backend


async def asession_backend(token: str, orch_key: Optional[str] = None):
    """:func:`session_backend` for async callers.

    A registered backend comes back at once; a first build (it imports every
    experiment and sequence library the config names) runs in a worker thread
    (off-loop IO spec 9).
    """
    reg_key = token if orch_key is None else f"{token}|{orch_key}"
    backend = BACKENDS.get(reg_key)
    if backend is not None:
        return backend
    return await asyncio.to_thread(session_backend, token, orch_key)


async def prewarm_libraries() -> None:
    """Import the operator's libraries once, in a worker thread. Never raises.

    Started from the app lifespan, so the first /operator session finds them in
    ``import_autolibs``' cache. A config with no orchestrator has nothing to
    warm.
    """
    with _SETTINGS_LOCK:
        settings = dict(_SETTINGS)
    world_cfg = settings.get("world_cfg") or {}
    servers = world_cfg.get("servers") or {}
    if not any((s or {}).get("group") == "orchestrator" for s in servers.values()):
        return

    def _work():
        from helao.ui.shared.operator import orch_backend

        shim = _VisShim(world_cfg, settings["server_key"])
        orch_backend.import_operator_libraries(shim.world_cfg, shim.helaodirs)

    try:
        await asyncio.to_thread(_work)
    except Exception:
        LOGGER.exception("operator library pre-warm failed; first session imports")
```

4. In the nine async functions `select_queue_row` (:1087), `poll_once` (:1168), `control` (:1206), `move` (:1224), `remove` (:1236), `OperatorLibState.enqueue` (:1901), `OperatorPlanState._add` (:2284), `flush` (:2371) and `refresh_history` (:2400), change the call `session_backend(` to `await asession_backend(` (arguments unchanged).

5. Replace the body of `OperatorLibState.load_libraries` after its docstring with

```python
        async with self:
            token = self.router.session.client_token
            world_cfg = self._world_cfg()
        backend = await asession_backend(token)
        # Introspection reads every library function's signature and source
        # hash: a worker thread too (off-loop IO spec 9).
        libraries = await asyncio.to_thread(
            lambda: {
                kind: library_items(backend, kind, world_cfg)
                for kind in ("sequence", "experiment")
            }
        )
        async with self:
            self._items = {kind: items for kind, (items, _) in libraries.items()}
            self.seq_names = libraries["sequence"][1]
            self.exp_names = libraries["experiment"][1]
            self.position_options = custom_positions(world_cfg)
            if self.seq_names and self.selected_sequence not in self.seq_names:
                self.selected_sequence = self.seq_names[0]
            if self.exp_names and self.selected_experiment not in self.exp_names:
                self.selected_experiment = self.exp_names[0]
            self._select(self.mode, self.selected_name)
            if not self.seq_names and not self.exp_names:
                self.error = "no sequence or experiment library is loaded"
```

6. Replace `_remember` (:1691-1725) with `_remember_args`:

```python
    def _remember_args(self, kind: str, name: str, fields=None):
        """The ``save_values`` arguments for the parameters just used, or ``None``.

        ``None`` when saving is off or the values do not coerce. Built on the
        loop from state; the caller writes them with
        ``await asyncio.to_thread(save_values, *args)``.

        Args:
            kind: Library kind the parameters belong to.
            name: Library item the parameters belong to.
            fields: The descriptors captured with ``name``. Passed explicitly
                because an enqueue is a background event: by the time it
                returns, ``self._fields`` may describe a different item the
                operator selected meanwhile, and those fields would be saved
                under this name.
        """
        if not self.save_params:
            return None
        values = dict(self._values.get((kind, name), {}))
        params, errors = coerce_params(
            self._fields if fields is None else fields, values
        )
        if errors:
            return None
        meta = {
            "sequence_label": self.sequence_label,
            "campaign_name": self.campaign_name,
            "campaign_uuid": self.campaign_uuid,
        }
        return (config_root(), kind, name, params, meta)
```

7. In `OperatorLibState.enqueue`, replace the final block

```python
        async with self:
            self.status = message
            self.error = error
            if not error:
                self._remember(kind, name, fields)
```

with

```python
        async with self:
            self.status = message
            self.error = error
            remember = None if error else self._remember_args(kind, name, fields)
        if remember is not None:
            await asyncio.to_thread(save_values, *remember)
```

8. In `OperatorPlanState._add`, replace `lib._remember(kind, name, fields)` with

```python
        remember = lib._remember_args(kind, name, fields)
        if remember is not None:
            await asyncio.to_thread(save_values, *remember)
```

9. Replace `load_last_params` (decorator, signature and the two blocking lines) so it reads:

```python
    @rx.event
    async def load_last_params(self):
        """Fill the form from the parameters last saved for this selection.

        Shared with the Bokeh operator through ``param_store``: values saved
        from one UI load in the other. Only fields the current library item
        still declares are filled -- a saved parameter the function no longer
        takes would be passed straight through to it. The store is read in a
        worker thread (off-loop IO spec 9).
        """
        kind, name = self.mode, self.selected_name
        root = config_root()
        saved, meta = await asyncio.to_thread(
            lambda: (saved_values(root, kind, name), _last_meta())
        )
        if not saved:
            self.status = f"nothing saved for {name}"
            return
        known = {f["name"] for f in self._fields}
        for field_name, value in saved.items():
            if field_name in known:
                self._record_param(field_name, value)
        self.sequence_label = meta.get("sequence_label", self.sequence_label)
        self.campaign_name = meta.get("campaign_name", self.campaign_name)
        self.campaign_uuid = meta.get("campaign_uuid", self.campaign_uuid)
        skipped = sorted(set(saved) - known)
        self.status = f"loaded last parameters for {name}"
        if skipped:
            # Named rather than dropped: a parameter that no longer exists is
            # usually a renamed one, and silence makes it look like it loaded.
            self.status += f" (ignored {', '.join(skipped)}: no longer a parameter)"
```

- [ ] **Step 5: Implement the spec tab**

1. After `_build_spec` (:735-739) add

```python
#: The spec tab's note on a station with no parser.
NO_SPEC_PARSER = "no spec parser is configured for this station"


def spec_view(server_cfg: dict, selected: str, token: str, paths=None) -> dict:
    """Load the parser, list the spec folder, parse the selected file's fields.

    Blocking (it executes the deployment's parser file and reads spec files),
    so the spec tab calls it through ``asyncio.to_thread``. ``paths`` given
    means "keep this listing"; ``None`` re-reads the folder.

    Returns:
        dict: ``{"enabled": False}`` with no parser, else ``enabled``,
        ``parser_note``, ``paths`` (base name -> path), ``selected``,
        ``fields`` and ``status`` (``None`` leaves the status alone).
    """
    from helao.ui.shared.operator import spec_parser

    parser_path = spec_parser_path(server_cfg)
    parser = spec_parser.load_parser(parser_path)
    if parser is None:
        return {"enabled": False}
    status = None
    if paths is None:
        folder = spec_folder_path(server_cfg)
        found = spec_parser.spec_files(parser, folder)
        paths = {os.path.basename(p): p for p in found}
        if paths and selected not in paths:
            selected = next(iter(paths))
        status = (
            f"{len(paths)} specification file(s) in {folder}"
            if paths
            else f"no specification files in {folder}"
        )
    path = paths.get(selected, "")
    fields = (
        spec_parser.spec_fields(parser, path, session_backend(token)) if path else []
    )
    return {
        "enabled": True,
        "parser_note": parser_path,
        "paths": paths,
        "selected": selected,
        "fields": fields,
        "status": status,
    }
```

2. In `OperatorSpecState`, replace `_parser`, `on_mount`, `_refresh`, `_select`, `reload_specs` and `select_spec` (:3523-3585; `set_param` stays) with

```python
    async def _load_view(self, selected: str, paths=None) -> None:
        """Run :func:`spec_view` in a worker thread and assign it.

        Foreground handlers only: Reflex holds the tab's state lock across the
        await, so a ``set_param`` cannot land between the read and the form.
        """
        view = await asyncio.to_thread(
            spec_view,
            self._server_cfg(),
            selected,
            self.router.session.client_token,
            paths,
        )
        self._apply_view(view)

    def _apply_view(self, view: dict) -> None:
        self.enabled = view["enabled"]
        if not self.enabled:
            self.status = NO_SPEC_PARSER
            return
        self.parser_note = view["parser_note"]
        self._paths = view["paths"]
        self.spec_names = list(self._paths)
        self.selected_spec = view["selected"]
        if view["status"] is not None:
            self.status = view["status"]
        self._fields = view["fields"]
        entered = self._values.get(self.selected_spec, {})
        self.param_rows = [
            [f["name"], f["kind"], entered.get(f["name"], f["default"]), f["help"]]
            for f in self._fields
        ]

    @rx.event
    async def on_mount(self):
        """Report whether this station has a spec parser, and list the specs."""
        await self._load_view(self.selected_spec)

    @rx.event
    async def reload_specs(self):
        """Re-read the folder, picking up files added since the page loaded."""
        await self._load_view(self.selected_spec)

    @rx.event
    async def select_spec(self, name: str):
        """Choose a specification file."""
        self.selected_spec = name
        await self._load_view(name, dict(self._paths))
```

3. In `OperatorSpecState.enqueue`, add `server_cfg = self._server_cfg()` inside the first `async with self:` block, and replace

```python
        parser = self._parser()
        sequence, error = _build_spec(
            parser, path, session_backend(token), params, kwargs
        )
```

with

```python
        def _build():
            from helao.ui.shared.operator import spec_parser

            parser = spec_parser.load_parser(spec_parser_path(server_cfg))
            return _build_spec(parser, path, session_backend(token), params, kwargs)

        sequence, error = await asyncio.to_thread(_build)
```

and the following `backend = session_backend(token)` with `backend = await asession_backend(token)`.

4. Check that no blocking `session_backend(` call is left on the loop:

Run: `grep -n "session_backend(" helao/ui/reflex/operator.py`
Expected: only the `def session_backend`/`def asession_backend` lines, docstrings, the `await asession_backend(` sites, `asyncio.to_thread(session_backend, ...)`, and the two thread bodies (`spec_view`, `_build`).

- [ ] **Step 6: Pre-warm from the Reflex app lifespan**

In `helao/ui/reflex/app.py`, add `prewarm_libraries as prewarm_operator_libraries,` to the `from helao.ui.reflex.operator import (...)` block (:138-144). In `_ingest_lifespan`, after `start_feed()` add

```python
        # Off the loop (off-loop IO spec 9): the first /operator session would
        # otherwise import every library inside its backend build.
        warm = asyncio.create_task(prewarm_operator_libraries())
```

and make the first statement of its `finally:` block `warm.cancel()`.

- [ ] **Step 7: Run the tests to verify they pass**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_reflex_operator_off_loop.py helao/core/tests/test_reflex_operator.py helao/core/tests/test_operator_param_store.py helao/core/tests/test_operator_spec_parser.py helao/core/tests/test_operator_param_forms.py helao/core/tests/test_orch_backend_group.py helao/core/tests/test_reflex_group.py helao/core/tests/test_reflex_group_multi.py helao/core/tests/test_reflex_config.py helao/core/tests/test_reflex_routes_e2e.py helao/deploy/base/tests/test_standalone_operator.py helao/deploy/base/tests/test_standalone_operator_mount.py -q -p no:cacheprovider`
Expected: all passed. `test_reflex_operator.py` renders `build_page()`, which catches any event-binding error from the handlers made async.

- [ ] **Step 8: Commit**

```bash
cd /mnt/STORAGE/repos/helao/helao-async
F="helao/ui/shared/operator/orch_backend.py helao/ui/reflex/operator.py helao/ui/reflex/app.py helao/core/tests/test_reflex_operator_off_loop.py"
.helao-env/.pixi/envs/default/bin/python -m black $F
git -C /mnt/STORAGE/repos/helao/helao-async add $F
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "fix(reflex): operator imports, backend builds, saved params and spec tab off the loop

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh"
```

---

### Task 5: Bokeh operator: pre-warm at launch, reuse the fetched platemap (spec 9, "Bokeh")

**Files:**
- Modify: `helao/deploy/base/servers/operator/standalone_operator.py` (imports :1-8; new `prewarm`)
- Modify: `bokeh_launcher.py` (after `bokehapp.start()` ~:181)
- Modify: `helao/ui/bokeh/operator.py` (`callback_clicked_pmplot` :1934-1939; `get_sample_infos` :2938 and :2963)
- Create: `helao/deploy/base/tests/test_operator_prewarm.py`
- Modify: `helao/core/tests/test_bokeh_operator_low_fixes.py` (append)
- Regression set: `helao/deploy/base/tests/test_standalone_operator.py`, `helao/deploy/base/tests/test_standalone_operator_mount.py`, `helao/core/tests/test_bokeh_operator_low_fixes.py`, `helao/hexagon/tests/test_app_ui_host.py`, `helao/deploy/base/tests/test_base_modules_unique.py`

**Interfaces:**
- Consumes: `orch_backend.import_operator_libraries(world_cfg, helaodirs)` from Task 4.
- Produces:
  - `standalone_operator.prewarm(world_cfg: dict, server_key: str) -> None` (coroutine; never raises). `bokeh_launcher.py` calls any app module's `prewarm` this way.
  - `BokehOperator.get_sample_infos(self, PMnum=None, sender=None, pmdata=None)`: a given `pmdata` is used instead of a plate-API call.

- [ ] **Step 1: Write the failing tests**

Create `helao/deploy/base/tests/test_operator_prewarm.py`:

```python
"""The Bokeh operator imports its libraries off the loop at launch (off-loop IO
spec 9). Its document factory runs on the loop (``ui_host.on_loop_thread``), so
without a pre-warm the first page load paid for ``import_autolibs`` there."""

import asyncio
import threading
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[4]


def test_prewarm_imports_the_libraries_off_the_event_loop(monkeypatch):
    op = import_module("helao.deploy.base.servers.operator.standalone_operator")
    seen = []

    def recording(world_cfg, helaodirs):
        seen.append(threading.get_ident())
        return {}, {}, {}, {}

    monkeypatch.setattr(op, "import_operator_libraries", recording, raising=False)
    monkeypatch.setattr(
        op,
        "helao_dirs",
        lambda cfg, key: SimpleNamespace(user_exp=None, user_seq=None),
        raising=False,
    )

    async def run():
        await op.prewarm({"servers": {}}, "OP")
        return threading.get_ident()

    loop_thread = asyncio.run(run())
    assert seen and loop_thread not in seen, "libraries imported on the loop"


def test_launcher_schedules_an_app_modules_prewarm():
    source = (REPO / "bokeh_launcher.py").read_text(encoding="utf-8")
    assert 'getattr(app_module, "prewarm", None)' in source
```

Append to `helao/core/tests/test_bokeh_operator_low_fixes.py`:

```python
def test_a_plate_map_tap_fetches_the_platemap_once_off_the_loop():
    """Spec 9: the tap fetched the platemap in a thread, then get_sample_infos
    fetched it again, synchronously, in the next-tick callback on the loop."""
    import threading

    pm = [{"x": 0.0, "y": 0.0, "code": 1, **{k: 0 for k in "ABCDEFGH"}}]
    calls = []

    def fetch(_plate_id):
        calls.append(threading.get_ident())
        return pm

    op, sender, ticks = _sample_op("6284", pm)
    op.dataAPI = SimpleNamespace(get_platemap_plateid=fetch)
    queued = threading.Event()

    def next_tick(cb):
        ticks.append(cb)
        queued.set()

    op.vis.doc.add_next_tick_callback = next_tick
    op.callback_clicked_pmplot(SimpleNamespace(x=0.0, y=0.0), sender)
    assert queued.wait(5), "the platemap never reached the next-tick queue"
    ticks.pop(0)()  # the apply, as the document runs it on the loop
    assert len(calls) == 1, "platemap fetched again inside the next-tick callback"
    assert calls[0] != threading.get_ident()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/deploy/base/tests/test_operator_prewarm.py helao/core/tests/test_bokeh_operator_low_fixes.py -q -p no:cacheprovider`
Expected: 3 failed.
- prewarm: `AttributeError: module ... has no attribute 'prewarm'`;
- launcher: `AssertionError` (no hook in `bokeh_launcher.py`);
- tap: `AssertionError: platemap fetched again inside the next-tick callback` (`calls` has 2 entries, the second on the main thread).

- [ ] **Step 3: Implement**

In `helao/deploy/base/servers/operator/standalone_operator.py`, change `__all__` to `["makeBokehApp", "prewarm"]`, add `import asyncio` as the first import, and add `from helao.helpers.helao_dirs import helao_dirs` and `from helao.ui.shared.operator.orch_backend import import_operator_libraries` beside the existing imports. Append:

```python
async def prewarm(world_cfg: dict, server_key: str) -> None:
    """Import the experiment and sequence libraries in a worker thread.

    ``bokeh_launcher.py`` schedules this at startup. The document factory runs
    on the server loop, so without it the first page load would import every
    library there. ``import_autolibs`` caches per process, so the factory's own
    ``RemoteBackend`` then hits the cache. Never raises.
    """
    try:
        await asyncio.to_thread(
            lambda: import_operator_libraries(
                world_cfg, helao_dirs(world_cfg, server_key)
            )
        )
    except Exception:
        LOGGER.exception("operator library pre-warm failed; first page load imports")
```

In `bokeh_launcher.py`, right after `bokehapp.start()` add

```python
    prewarm = getattr(app_module, "prewarm", None)
    if prewarm is not None:
        # Off the loop, before the first page load (off-loop IO spec 9). Tornado
        # runs a coroutine callback to completion on the server loop.
        bokehapp.io_loop.add_callback(prewarm, CONFIG, server_key)
```

In `helao/ui/bokeh/operator.py`:
- change the signature `def get_sample_infos(self, PMnum: Optional[list] = None, sender=None):` to `def get_sample_infos(self, PMnum: Optional[list] = None, sender=None, pmdata=None):`, add `pmdata`, when given, is used instead of a plate-API call (a caller that already fetched it in a thread passes it).` to its docstring, and replace `            pmdata = self.dataAPI.get_platemap_plateid(plate_id)` with

```python
            if pmdata is None:
                pmdata = self.dataAPI.get_platemap_plateid(plate_id)
```

- in `callback_clicked_pmplot`, change the lambda to pass it on:

```python
            lambda pmdata: self.get_sample_infos(
                self._samples_from_pm([platex], [platey], pmdata),
                sender,
                pmdata=pmdata,
            ),
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/deploy/base/tests/test_operator_prewarm.py helao/core/tests/test_bokeh_operator_low_fixes.py helao/deploy/base/tests/test_standalone_operator.py helao/deploy/base/tests/test_standalone_operator_mount.py helao/hexagon/tests/test_app_ui_host.py helao/deploy/base/tests/test_base_modules_unique.py -q -p no:cacheprovider`
Expected: all passed.

- [ ] **Step 5: Commit**

```bash
cd /mnt/STORAGE/repos/helao/helao-async
F="helao/deploy/base/servers/operator/standalone_operator.py bokeh_launcher.py helao/ui/bokeh/operator.py helao/deploy/base/tests/test_operator_prewarm.py helao/core/tests/test_bokeh_operator_low_fixes.py"
.helao-env/.pixi/envs/default/bin/python -m black $F
git -C /mnt/STORAGE/repos/helao/helao-async add $F
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "fix(bokeh): pre-warm operator libraries off the loop; reuse the fetched platemap

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh"
```

---

### Task 6: Document the rule, then sweep and compare with the baseline

**Files:**
- Modify: `helao/ui/reflex/CLAUDE.md` (append one bullet after the `/logs` bullet, the file's last line)

- [ ] **Step 1: Add the Reflex rule**

Append to `helao/ui/reflex/CLAUDE.md`:

```markdown
- **Heavy work in a handler runs in `asyncio.to_thread`, never inline** (spec `docs/superpowers/specs/2026-12-18-off-loop-io-design.md` §3, §9). Reflex 0.11 runs sync handlers, and a background handler's code between its `async with self` blocks, on the server's one event loop, so a tree walk, a data-file read, a photo fetch or a whole-dataset numpy pass there stalls every tab. Redraws and one-shot reads are foreground `async def` handlers: Reflex holds the tab's state lock across their awaits, so the tab's events stay in order while the loop is free. Background handlers copy state under `async with self`, compute in the thread, and drop a result whose `version` moved on (`_apply_rebuild`, `_apply_drawn`). Only plain values cross into the thread: list items come back from state wrapped in `MutableProxy` (dataclasses too), so unwrap them with `getattr(x, "__wrapped__", x)`. `PlatePhotoState._underlay_arg` reads the image cache only; the photo handlers fetch.
```

- [ ] **Step 2: Full sweep (background command 1)**

```bash
D="${CLAUDE_JOB_DIR:-/mnt/STORAGE/repos/helao/helao-async/.omc/state}/offloop-p3"
( cd /mnt/STORAGE/repos/helao/helao-async && PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python run_tests.py --json "$D/after.json" > "$D/after.log" 2>&1; echo $? > "$D/after.done" )
```

- [ ] **Step 3: Watch for the marker (background command 2, started separately)**

```bash
D="${CLAUDE_JOB_DIR:-/mnt/STORAGE/repos/helao/helao-async/.omc/state}/offloop-p3"
for i in $(seq 1 720); do [ -f "$D/after.done" ] && break; sleep 15; done; echo "rc=$(cat "$D/after.done" 2>/dev/null || echo TIMEOUT)"; tail -5 "$D/after.log"
```

- [ ] **Step 4: Compare with the baseline**

```bash
D="${CLAUDE_JOB_DIR:-/mnt/STORAGE/repos/helao/helao-async/.omc/state}/offloop-p3"
.helao-env/.pixi/envs/default/bin/python - "$D" <<'EOF'
import json, sys
d = sys.argv[1]
bad = {"FAIL", "TIMEOUT"}
before = {k for k, v in json.load(open(f"{d}/baseline.json", encoding="utf-8")).items() if v in bad}
after = {k for k, v in json.load(open(f"{d}/after.json", encoding="utf-8")).items() if v in bad}
print("new failures:", sorted(after - before))
print("fixed:", sorted(before - after))
EOF
```

Expected: `new failures: []`; `fixed:` lists `helao/core/tests/test_reflex_plate_photo.py`. Any new failure goes back to the task that owns its file.

- [ ] **Step 5: Commit**

```bash
git -C /mnt/STORAGE/repos/helao/helao-async add helao/ui/reflex/CLAUDE.md
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "docs(reflex): heavy handler work runs in asyncio.to_thread

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh"
```

- [ ] **Step 6: Live check (after owner approval to launch)**

`bash ./helao.sh launch goldenreflex` (the next launch rebuilds the Reflex bundle from the stamp). On `/browser`: scan, add a dataset, change an axis. On `/uvvis` (credentials needed; skip if absent): move a window slider. In a second tab during each action, `/logs` keeps ticking. Stop with `helao stop goldenreflex`. No push until the owner approves.
