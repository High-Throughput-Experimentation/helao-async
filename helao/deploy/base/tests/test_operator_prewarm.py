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
