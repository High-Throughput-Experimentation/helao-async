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


def test_prewarm_settles_when_an_import_raises_systemexit(monkeypatch, tmp_path):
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

    def boom(*a):
        raise SystemExit(3)

    monkeypatch.setattr(orch_backend, "import_operator_libraries", boom)

    async def run():
        await asyncio.wait_for(opx.prewarm_libraries(), 3)

    asyncio.run(run())


def test_prewarm_and_first_build_import_each_library_once(monkeypatch, tmp_path):
    """The warm-up holds the build lock, so a first session waits for its cache
    instead of racing it (both would miss the unlocked autolib cache)."""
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
    cache, loads = {}, []

    def cached_import(*a):
        if "libs" not in cache:  # like import_autolibs: unlocked check, then work
            loads.append(1)
            time.sleep(0.1)
            cache["libs"] = ({}, {}, {}, {})
        return cache["libs"]

    monkeypatch.setattr(orch_backend, "import_operator_libraries", cached_import)
    monkeypatch.setattr(opx, "make_backend", lambda *a: cached_import() and object())

    async def run():
        warm = asyncio.create_task(opx.prewarm_libraries())
        await asyncio.sleep(0.03)  # the warm-up thread is mid-import
        backend = await opx.asession_backend(TOKEN)
        await warm
        return backend

    try:
        assert asyncio.run(run()) is not None
        assert len(loads) == 1, f"libraries imported {len(loads)} times"
    finally:
        opx.BACKENDS.drop(TOKEN)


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


def test_shutdown_does_not_wait_for_a_running_warm_up(monkeypatch, tmp_path):
    """Cancelling the warm-up task must not leave shutdown waiting on a worker
    thread (``asyncio.run`` joins the default executor); it runs as a daemon."""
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
    release = threading.Event()
    started = threading.Event()

    def slow(*a):
        started.set()
        release.wait(5)
        return {}, {}, {}, {}

    monkeypatch.setattr(orch_backend, "import_operator_libraries", slow)

    async def run():
        warm = asyncio.create_task(opx.prewarm_libraries())
        while not started.is_set():
            await asyncio.sleep(0.01)
        warm.cancel()

    try:
        t0 = time.monotonic()
        asyncio.run(run())
        assert time.monotonic() - t0 < 1.0, "shutdown waited on the warm-up thread"
    finally:
        release.set()


def test_group_backend_lookup_keeps_the_loop_ticking_during_a_build(monkeypatch):
    """``/group`` asks for a backend from the tick on the event loop; a first
    build (blocking, under the process-wide build lock) must run in a worker."""
    from helao.ui.reflex import group

    _settings(monkeypatch, {"servers": {}})
    seen = _recording(
        monkeypatch,
        opx,
        "make_backend",
        result=lambda *a: SimpleNamespace(orch_key="GROUPX"),
        delay=0.3,
    )
    ticks = []

    async def run():
        async def ticker():
            while True:
                ticks.append(1)
                await asyncio.sleep(0.02)

        t = asyncio.create_task(ticker())
        backend = await group._backend(TOKEN, "GROUPX")
        t.cancel()
        return backend, threading.get_ident()

    try:
        backend, loop_thread = asyncio.run(run())
        assert backend is not None and seen and loop_thread not in seen
        assert len(ticks) > 5, f"loop starved during the build: {len(ticks)} ticks"
    finally:
        opx.BACKENDS.drop(f"{TOKEN}|GROUPX")
