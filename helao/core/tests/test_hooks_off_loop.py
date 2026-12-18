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
