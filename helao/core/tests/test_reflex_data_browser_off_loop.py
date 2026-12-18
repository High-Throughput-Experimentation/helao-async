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
