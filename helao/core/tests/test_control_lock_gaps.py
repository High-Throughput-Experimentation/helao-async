"""Control-lock gaps: probe log flood, and Stop across processes."""

import asyncio
import logging
import threading
import time

import pytest

from helao.core.error import ErrorCodes
from helao.helpers import dispatcher
from helao.ui.shared import control_lock, motion_control
from helao.ui.shared.control_lock import ControlContext, ControlLocked, Holder, ServerState, SessionStore
from helao.ui.shared.motion_control import move_axis, stop_motion

H = Holder("reflex:a", "station", "Station console")
CFG = {"servers": {"MOTOR": {"host": "h", "port": 1, "group": "action"}}}


# -- gap 1 ------------------------------------------------------------------
def test_probe_logs_once_per_state_change(monkeypatch, caplog):
    control_lock._LAST_STATE.clear()
    mode = {"fail": True}
    seen = []

    async def _tcp(host, port, timeout):
        return "ok"

    async def _disp(**kw):
        seen.append(kw)
        if mode["fail"]:
            return None, ErrorCodes.http
        return {"endpoints": {}}, ErrorCodes.none

    monkeypatch.setattr(control_lock, "_tcp_reachable", _tcp)
    monkeypatch.setattr(control_lock, "async_private_dispatcher", _disp)
    with caplog.at_level(logging.DEBUG):
        for _ in range(5):
            asyncio.run(control_lock.probe_station(CFG))
        assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == 1
        mode["fail"] = False
        for _ in range(3):
            asyncio.run(control_lock.probe_station(CFG))
        assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == 2
    assert all(kw.get("quiet") is True for kw in seen)


def _run_failing_rpc(**kw):
    async def _rpc(*a, **k):
        raise dispatcher.RPCHandlerError("boom")

    orig = dispatcher._get_rpc_client
    dispatcher._get_rpc_client = _rpc
    try:
        return asyncio.run(
            dispatcher.async_private_dispatcher("SIM", "127.0.0.1", 1, "x", timeout=1, retries=1, **kw)
        )
    finally:
        dispatcher._get_rpc_client = orig


def test_dispatcher_default_still_logs_error(caplog):
    with caplog.at_level(logging.DEBUG, logger=dispatcher.LOGGER.name):
        _run_failing_rpc()
    assert any(r.levelno == logging.ERROR for r in caplog.records)


def test_dispatcher_quiet_suppresses_error(caplog):
    with caplog.at_level(logging.DEBUG, logger=dispatcher.LOGGER.name):
        _run_failing_rpc(quiet=True)
    assert not any(r.levelno >= logging.WARNING for r in caplog.records)


# -- gap 2 ------------------------------------------------------------------
@pytest.fixture
def env(tmp_path, monkeypatch):
    calls = []

    async def _fake(**kw):
        calls.append(kw)
        return ({}, ErrorCodes.none)

    async def _probe(cfg, timeout=3.0):
        return [ServerState("MOTOR", "ok")]

    monkeypatch.setattr(motion_control, "async_private_dispatcher", _fake)
    monkeypatch.setattr(control_lock, "probe_station", _probe)
    monkeypatch.setattr(control_lock, "_STORE", None)
    monkeypatch.setattr(control_lock, "_STOP_WRITE_FAILED", False)
    yield calls, tmp_path / "s.json"
    for t in threading.enumerate():  # no background Stop write outlives its test
        if t.name == "stop-write":
            t.join(10)
    control_lock._STOP_GEN.clear()


def test_stop_in_other_store_cancels_gate(env, monkeypatch):
    calls, path = env
    a, b = SessionStore(path), SessionStore(path)
    b.take(H)
    ctx = ControlContext({}, b, H)
    real = control_lock.probe_station

    async def _probe(cfg, timeout=3.0):
        a.note_stop("MOTOR")  # another process presses Stop mid-check
        return await real(cfg, timeout)

    monkeypatch.setattr(control_lock, "probe_station", _probe)
    with pytest.raises(ControlLocked, match="Cancelled: Stop pressed"):
        asyncio.run(move_axis("MOTOR", "h", 1, axis="x", value=1.0, ctx=ctx))
    assert calls == []
    assert a.stop_gen("MOTOR") == b.stop_gen("MOTOR") == 1


def test_stop_motion_dispatches_without_waiting_on_file_lock(env):
    calls, path = env
    store = SessionStore(path)
    control_lock.register_store(store)
    holding, release = threading.Event(), threading.Event()

    def hold():
        with control_lock._os_lock(store._lock):
            holding.set()
            release.wait(10)

    t = threading.Thread(target=hold)
    t.start()
    holding.wait(5)
    try:
        t0 = time.monotonic()
        asyncio.run(stop_motion("MOTOR", "h", 1))
        assert len(calls) == 1 and time.monotonic() - t0 < 0.5
    finally:
        release.set()
        t.join()
    for _ in range(100):  # background write lands once the lock is free
        if store.stop_gen("MOTOR") == 1:
            break
        time.sleep(0.05)
    assert store.stop_gen("MOTOR") == 1


def test_same_process_stop_during_thread_read_still_cancels(env, monkeypatch):
    calls, path = env
    store = SessionStore(path)
    store.take(H)
    ctx = ControlContext({}, store, H)
    real = store.stop_gen

    def slow(key, exclude=None):
        v = real(key, exclude)
        if not getattr(slow, "done", False):
            slow.done = True
            control_lock._STOP_GEN[key] = control_lock._STOP_GEN.get(key, 0) + 1  # Stop mid-read
        return v

    monkeypatch.setattr(store, "stop_gen", slow)
    with pytest.raises(ControlLocked, match="Cancelled: Stop pressed"):
        asyncio.run(move_axis("MOTOR", "h", 1, axis="x", value=1.0, ctx=ctx))
    assert calls == []
    control_lock._STOP_GEN.clear()


def test_own_file_write_does_not_cancel_next_move(env):
    calls, path = env
    store = SessionStore(path)
    store.take(H)
    ctx = ControlContext({}, store, H)
    store.note_stop("MOTOR", control_lock._WRITER)  # this process's own late write
    asyncio.run(move_axis("MOTOR", "h", 1, axis="x", value=1.0, ctx=ctx))
    assert len(calls) == 1


def test_stop_write_failure_warning_rearms(env, monkeypatch, caplog):
    class Bad:
        def note_stop(self, k, w=""):
            raise OSError("x")

    class Good:
        def note_stop(self, k, w=""):
            pass

    monkeypatch.setattr(control_lock, "_STOP_WRITE_FAILED", False)
    with caplog.at_level(logging.WARNING):
        control_lock._write_stop(Bad(), "M")
        control_lock._write_stop(Bad(), "M")
        n1 = len(caplog.records)
        control_lock._write_stop(Good(), "M")
        control_lock._write_stop(Bad(), "M")
    assert n1 == 1 and len(caplog.records) == 2


def test_stop_motion_dispatches_when_session_file_unwritable(env, tmp_path):
    calls, _ = env
    blocker = tmp_path / "f"
    blocker.write_text("x")  # a file where the parent dir should be
    control_lock.register_store(SessionStore(blocker / "s.json"))
    asyncio.run(stop_motion("MOTOR", "h", 1))
    assert len(calls) == 1
    assert control_lock._STOP_GEN["MOTOR"] == 1


# -- dispatcher HTTP fallback, quiet -------------------------------------------
def _run_http(status, **kw):
    import httpx
    from unittest.mock import patch

    async def _no_rpc(*a, **k):
        raise OSError("no rpc")

    async def _nosleep(*a, **k):
        return None

    real = httpx.AsyncClient

    def _client(*a, **k):
        return real(*a, transport=httpx.MockTransport(lambda r: httpx.Response(status, text="bad")), **k)

    with (
        patch.object(httpx, "AsyncClient", _client),
        patch.object(dispatcher, "_get_rpc_client", new=_no_rpc),
        patch.object(dispatcher.asyncio, "sleep", new=_nosleep),
    ):
        return asyncio.run(
            dispatcher.async_private_dispatcher("SIM", "127.0.0.1", 1, "x", timeout=1, retries=1, **kw)
        )


def test_http_non200_quiet_and_default(caplog):
    with caplog.at_level(logging.DEBUG, logger=dispatcher.LOGGER.name):
        _run_http(500, quiet=True)
        assert not any(r.levelno >= logging.WARNING or r.exc_info for r in caplog.records)
        caplog.clear()
        _run_http(500)
    errs = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errs) == 2 and any(r.exc_info for r in errs)  # status error + "could not decide"


# -- review round 2 --------------------------------------------------------------
def test_regenerated_writer_makes_old_stops_foreign(tmp_path):
    store = SessionStore(tmp_path / "s.json")
    old = control_lock._WRITER
    store.note_stop("M", old)
    assert store.stop_gen("M", old) == 0
    control_lock._new_writer()
    try:
        assert control_lock._WRITER != old
        assert store.stop_gen("M", control_lock._WRITER) == 1
    finally:
        control_lock._WRITER = old


def test_prune_keeps_total_monotonic_and_bounded(tmp_path):
    t = [0.0]
    store = SessionStore(tmp_path / "s.json", now=lambda: t[0])
    for i in range(20):
        t[0] += 1
        store.note_stop("M", f"w{i}")
        assert store.stop_gen("M", "nobody") == i + 1
    assert len(store._read()["stops"]["M"]) <= control_lock._MAX_WRITERS + 1


@pytest.mark.parametrize("bad", [5, ["x"], {"w": 3}, {"w": "a"}, {"w": [None]}])
def test_malformed_stops_fail_closed_not_crash(env, bad):
    import json

    calls, path = env
    store = SessionStore(path)
    store.take(H)
    d = json.loads(path.read_text())
    d["stops"] = {"MOTOR": bad}
    path.write_text(json.dumps(d))
    with pytest.raises(ControlLocked):
        asyncio.run(move_axis("MOTOR", "h", 1, axis="x", value=1.0, ctx=ControlContext({}, store, H)))
    assert calls == []
