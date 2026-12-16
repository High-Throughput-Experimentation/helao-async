"""Control-lock rule and station probe (no Reflex, no network)."""

import asyncio
import socket

import pytest

from helao.core.error import ErrorCodes
from helao.ui.shared import control_lock
from helao.ui.shared.control_lock import ServerState, evaluate, probe_station


def ok(key, active=(), orch_state=None):
    return ServerState(key, "ok", active=tuple(active), orch_state=orch_state)


def test_idle_station_is_free():
    s = evaluate([ok("ORCH", orch_state="idle"), ok("MOTOR")], None)
    assert (s.locked, s.line, s.orch_busy) == (False, "", False)


def test_orch_busy_locks():
    s = evaluate([ok("ORCH", orch_state="busy")], None)
    assert s.locked and s.orch_busy
    assert s.line == "Locked: orchestrator busy (ORCH)"


@pytest.mark.parametrize("state", ["error", "estopped", "idle"])
def test_orch_error_and_estopped_do_not_lock(state):
    assert not evaluate([ok("ORCH", orch_state=state)], None).locked


def test_any_active_action_locks_and_is_named():
    s = evaluate([ok("PSTAT", ["run_CA"]), ok("MOTOR", ["move_axis"])], None)
    assert s.locked
    assert s.line == "Locked: PSTAT running run_CA; MOTOR running move_axis"


def test_refused_orchestrator_is_ignored():
    assert not evaluate([ServerState("ORCH", "refused")], None).locked


def test_refused_action_server_is_ignored():
    assert not evaluate([ServerState("MOTOR", "refused"), ok("PSTAT")], None).locked


def test_unknown_locks_with_reason():
    s = evaluate([ServerState("MOTOR", "unknown", reason="TimeoutError")], None)
    assert s.locked
    assert s.line == "Locked: cannot read station state (MOTOR: TimeoutError)"


def test_commanded_server_refused_locks():
    s = evaluate([ServerState("MOTOR", "refused")], "MOTOR")
    assert s.locked and s.line == "Locked: MOTOR not reachable"


def test_two_orchestrators_either_busy_locks():
    s = evaluate([ok("ORCH1", orch_state="idle"), ok("ORCH2", orch_state="busy")], None)
    assert s.locked and s.orch_busy
    assert s.line == "Locked: orchestrator busy (ORCH2)"


WORLD = {
    "servers": {
        "MOTOR": {"group": "action", "host": "h", "port": 1},
        "ORCH": {"group": "orchestrator", "host": "h", "port": 2},
        "UI": {"group": "visualizer", "host": "h", "port": 3},
    }
}


@pytest.fixture
def fakes(monkeypatch):
    calls = []
    tcp = {"MOTOR": "ok", "ORCH": "ok"}
    replies = {}

    async def _tcp(host, port, timeout):
        return tcp[{1: "MOTOR", 2: "ORCH"}[port]]

    async def _disp(**kw):
        calls.append(kw)
        return replies[kw["server_key"]]

    monkeypatch.setattr(control_lock, "_tcp_reachable", _tcp)
    monkeypatch.setattr(control_lock, "async_private_dispatcher", _disp)
    return calls, tcp, replies


def _run():
    return {s.key: s for s in asyncio.run(probe_station(WORLD))}


def test_probe_parses_active_actions_and_orch_state(fakes):
    calls, _, replies = fakes
    replies["MOTOR"] = (
        {"endpoints": {"a": {"active_dict": {"u1": {"action_name": "move_axis"}}},
                       "b": {"active_dict": {}}}},
        ErrorCodes.none,
    )
    replies["ORCH"] = ({"orch_state": "busy"}, ErrorCodes.none)
    st = _run()
    assert st["MOTOR"].active == ("move_axis",)
    assert st["ORCH"].orch_state == "busy"
    assert "UI" not in st
    assert {c["private_action"] for c in calls} == {"get_status", "get_orch_state"}
    assert all(c["retries"] == 1 for c in calls)


def test_probe_classifies_refused_vs_timeout(fakes):
    _, tcp, replies = fakes
    tcp["MOTOR"] = "refused"
    tcp["ORCH"] = "unknown:TimeoutError"
    st = _run()
    assert st["MOTOR"].reachable == "refused"
    assert (st["ORCH"].reachable, st["ORCH"].reason) == ("unknown", "TimeoutError")


def test_probe_dispatcher_error_is_unknown(fakes):
    _, _, replies = fakes
    replies["MOTOR"] = (None, ErrorCodes.unspecified)
    replies["ORCH"] = ({"orch_state": "idle"}, ErrorCodes.none)
    st = _run()
    assert st["MOTOR"].reachable == "unknown"
    assert st["MOTOR"].reason == "unspecified"


def test_tcp_reachable_refused_on_closed_port():
    # Windows retries a refused SYN for ~2 s, so the timeout must exceed that.
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert asyncio.run(control_lock._tcp_reachable("127.0.0.1", port, 5.0)) == "refused"


def test_tcp_reachable_ok_on_listening_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()
    try:
        port = s.getsockname()[1]
        assert asyncio.run(control_lock._tcp_reachable("127.0.0.1", port, 2.0)) == "ok"
    finally:
        s.close()


def test_commanded_server_missing_locks():
    s = evaluate([ok("PSTAT")], "MOTOR")
    assert s.locked and s.line == "Locked: MOTOR not reachable"


def test_tcp_reachable_windows_10061_is_refused(monkeypatch):
    async def _boom(host, port, **kw):
        raise OSError(10061, "refused")

    monkeypatch.setattr(control_lock.asyncio, "open_connection", _boom)
    assert asyncio.run(control_lock._tcp_reachable("h", 1, 1.0)) == "refused"


@pytest.mark.parametrize("reply", [{}, {"orch_state": None}, {"orch_state": 3}])
def test_orch_reply_without_state_is_unknown(fakes, reply):
    _, _, replies = fakes
    replies["MOTOR"] = ({"endpoints": {}}, ErrorCodes.none)
    replies["ORCH"] = (reply, ErrorCodes.none)
    st = _run()
    assert (st["ORCH"].reachable, st["ORCH"].reason) == ("unknown", "no orch_state")


@pytest.mark.parametrize("reply", [{}, [], {"endpoints": None}])
def test_action_reply_without_endpoints_is_unknown(fakes, reply):
    _, _, replies = fakes
    replies["MOTOR"] = (reply, ErrorCodes.none)
    replies["ORCH"] = ({"orch_state": "idle"}, ErrorCodes.none)
    assert _run()["MOTOR"].reachable == "unknown"


def test_bad_cfg_is_unknown_for_that_server_only(fakes):
    _, _, replies = fakes
    replies["ORCH"] = ({"orch_state": "idle"}, ErrorCodes.none)
    world = {"servers": {
        "BAD": {"group": "action", "host": "h"},
        "ORCH": WORLD["servers"]["ORCH"],
    }}
    st = {s.key: s for s in asyncio.run(probe_station(world))}
    assert (st["BAD"].reachable, st["BAD"].reason) == ("unknown", "KeyError")
    assert st["ORCH"].reachable == "ok"


def test_hanging_dispatcher_is_bounded(fakes, monkeypatch):
    async def _hang(**kw):
        await asyncio.sleep(3600)

    monkeypatch.setattr(control_lock, "async_private_dispatcher", _hang)

    async def go():
        return await asyncio.wait_for(probe_station(WORLD, timeout=0.05), 5)

    st = {s.key: s for s in asyncio.run(go())}
    assert (st["MOTOR"].reachable, st["MOTOR"].reason) == ("unknown", "TimeoutError")
    assert st["ORCH"].reachable == "unknown"


def test_tcp_reachable_refused_on_closed_port_multi_address():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert asyncio.run(control_lock._tcp_reachable("localhost", port, 5.0)) == "refused"


def _group_reachable(monkeypatch, *excs):
    async def oc(host, port, **kw):
        raise ExceptionGroup("multi", list(excs))

    monkeypatch.setattr(control_lock.asyncio, "open_connection", oc)
    return asyncio.run(control_lock._tcp_reachable("h", 1, 2.0))


def test_tcp_reachable_group_all_refused(monkeypatch):
    assert _group_reachable(
        monkeypatch, ConnectionRefusedError(), OSError(10061, "refused")
    ) == "refused"


def test_tcp_reachable_group_mixed_is_unknown(monkeypatch):
    assert _group_reachable(
        monkeypatch, ConnectionRefusedError(), TimeoutError()
    ).startswith("unknown")
