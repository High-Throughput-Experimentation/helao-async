import asyncio

import pytest

from helao.core.error import ErrorCodes
from helao.ui.shared import control_lock, motion_control
from helao.ui.shared.control_lock import (
    ControlContext,
    ControlLocked,
    Holder,
    ServerState,
    SessionStore,
)
from helao.ui.shared.motion_control import move_axis, stop_motion

H = Holder("reflex:a", "station", "Station console")
IDLE = [ServerState("MOTOR", "ok")]
BUSY = [ServerState("MOTOR", "ok", active=("move",))]
ORCH = [ServerState("MOTOR", "ok"), ServerState("ORCH", "ok", orch_state="busy")]


@pytest.fixture
def env(tmp_path, monkeypatch):
    calls = []
    probe = {"states": IDLE}

    async def _fake(**kw):
        calls.append(kw)
        return ({}, ErrorCodes.none)

    async def _probe(cfg, timeout=3.0):
        s = probe["states"]
        if isinstance(s, Exception):
            raise s
        return s

    monkeypatch.setattr(motion_control, "async_private_dispatcher", _fake)
    monkeypatch.setattr(control_lock, "probe_station", _probe)
    store = SessionStore(tmp_path / "s.json")
    return calls, probe, store, ControlContext({}, store, H)


def _move(ctx):
    return asyncio.run(move_axis("MOTOR", "h", 1, axis="x", value=1.0, ctx=ctx))


def test_refused_command_never_dispatches(env):
    calls, _, _, ctx = env
    with pytest.raises(ControlLocked, match="Take control first"):
        _move(ctx)
    assert calls == []


def test_busy_command_never_dispatches(env):
    calls, probe, store, ctx = env
    store.take(H)
    probe["states"] = BUSY
    with pytest.raises(ControlLocked, match="MOTOR running move"):
        _move(ctx)
    assert calls == []


def test_held_idle_command_dispatches_and_touches(env):
    calls, _, store, ctx = env
    store.take(H)
    t0 = store.current()["last_command_at"]
    store.now = lambda: t0 + 10
    assert _move(ctx)[0] == ErrorCodes.none
    assert len(calls) == 1
    assert store.current()["last_command_at"] == t0 + 10


def test_orch_busy_releases_session(env):
    calls, probe, store, ctx = env
    store.take(H)
    probe["states"] = ORCH
    with pytest.raises(ControlLocked, match="orchestrator busy"):
        _move(ctx)
    assert calls == [] and store.current() is None
    assert store.notice(H.id) == "Released: orchestrator started"


def test_stop_motion_ignores_lock(env):
    calls, probe, _, _ = env
    probe["states"] = RuntimeError("down")
    asyncio.run(stop_motion("MOTOR", "h", 1))
    assert len(calls) == 1


def test_move_axis_requires_ctx(env):
    with pytest.raises(TypeError):
        asyncio.run(move_axis("MOTOR", "h", 1, axis="x", value=1.0))


def test_store_failure_fails_closed(env):
    calls, _, store, ctx = env

    def boom(*a):
        raise TimeoutError("busy")

    store.current = boom
    with pytest.raises(ControlLocked, match="cannot read control session"):
        _move(ctx)
    assert calls == []


def test_stop_during_check_cancels_command(env, monkeypatch):
    calls, probe, store, ctx = env
    store.take(H)

    async def _probe(cfg, timeout=3.0):
        control_lock.note_stop("MOTOR")
        return IDLE

    monkeypatch.setattr(control_lock, "probe_station", _probe)
    with pytest.raises(ControlLocked, match="Cancelled: Stop pressed"):
        _move(ctx)
    assert calls == []


def test_session_lost_before_touch_never_dispatches(env):
    calls, _, store, ctx = env
    store.take(H)
    store.touch = lambda hid: False
    with pytest.raises(ControlLocked, match="Take control first"):
        _move(ctx)
    assert calls == []


def test_probe_failure_says_station_state(env):
    calls, probe, store, ctx = env
    store.take(H)
    probe["states"] = RuntimeError("x")
    with pytest.raises(ControlLocked, match="cannot read station state"):
        _move(ctx)
    assert calls == []


def test_invalid_value_does_not_touch_session(env):
    calls, _, store, ctx = env
    store.take(H)
    t0 = store.current()["last_command_at"]
    store.now = lambda: t0 + 10
    with pytest.raises(ValueError):
        asyncio.run(move_axis("MOTOR", "h", 1, axis="x", value="abc", ctx=ctx))
    assert store.current()["last_command_at"] == t0
