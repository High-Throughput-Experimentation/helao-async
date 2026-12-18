"""The Bokeh operator imports its libraries off the loop at launch (off-loop IO
spec 9). Its document factory runs on the loop (``ui_host.on_loop_thread``), so
without a pre-warm the first page load paid for ``import_autolibs`` there."""

import asyncio
import importlib.util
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


def test_prewarm_runs_on_a_daemon_thread_and_survives_systemexit(monkeypatch):
    op = import_module("helao.deploy.base.servers.operator.standalone_operator")
    seen = []

    def boom(world_cfg, helaodirs):
        seen.append(threading.current_thread())
        raise SystemExit(3)

    monkeypatch.setattr(op, "import_operator_libraries", boom, raising=False)
    monkeypatch.setattr(
        op, "helao_dirs", lambda cfg, key: SimpleNamespace(), raising=False
    )

    async def run():
        await asyncio.wait_for(op.prewarm({"servers": {}}, "OP"), 3)

    asyncio.run(run())
    assert seen and seen[0].daemon, "pre-warm must not use the default executor"


def test_launcher_schedules_an_app_modules_prewarm():
    spec = importlib.util.spec_from_file_location(
        "_bokeh_launcher_under_test", REPO / "bokeh_launcher.py"
    )
    launcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    calls = []
    loop = SimpleNamespace(add_callback=lambda *a: calls.append(a))

    async def prewarm(cfg, key):
        pass

    launcher.schedule_prewarm(SimpleNamespace(prewarm=prewarm), loop, {"c": 1}, "OP")
    assert calls == [(prewarm, {"c": 1}, "OP")]
    launcher.schedule_prewarm(SimpleNamespace(), loop, {}, "OP")  # none: no-op
    assert len(calls) == 1
    # The __main__ block is not importable; pin that it calls the scheduler.
    source = (REPO / "bokeh_launcher.py").read_text(encoding="utf-8")
    assert "schedule_prewarm(app_module, bokehapp.io_loop," in source


def test_prewarm_and_first_page_load_import_each_library_once(monkeypatch):
    """The prewarm thread and the first page load (on the loop) both call
    ``import_operator_libraries``; ``import_autolibs``' cache is unlocked, so
    without one shared lock both miss it and execute every library twice."""
    import time

    from helao.ui.shared.operator import orch_backend

    cache, loads = {}, []

    def cached_autolibs(**kw):
        key = kw["lib_type"]
        if key not in cache:  # like import_autolibs: unlocked check, then work
            loads.append(key)
            time.sleep(0.1)
            cache[key] = ({}, {}, {})
        return cache[key]

    monkeypatch.setattr(orch_backend, "import_autolibs", cached_autolibs)
    dirs = SimpleNamespace(user_exp=None, user_seq=None)
    threads = [
        threading.Thread(target=orch_backend.import_operator_libraries, args=({}, dirs))
        for _ in range(2)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(loads) == ["experiment", "sequence"], loads
