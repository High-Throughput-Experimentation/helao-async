"""The Reflex control page: discovery, state transitions, and the tri-state.

The behaviour these assert is the same behaviour ``test_io_control_vis.py``
asserts for the Bokeh panel, deliberately — the two UIs share
``helao.ui.shared.io_control`` precisely so a rule cannot hold in one and
not the other, and a pair of test files is what keeps that honest.

Reflex event handlers are exercised directly rather than through a browser: the
handlers are ``background=True`` coroutines whose only job is to fold a
transport result into ``rows``, and that is what can be wrong.
"""

import asyncio
import json
import types

import pytest

from helao.ui.shared import io_control
from helao.ui.shared.io_control import set_digital_out as _real_set_digital_out
from helao.ui.shared.control_lock import ServerState
from helao.ui.reflex import control as control_mod
from helao.ui.reflex.control import ControlState, control_targets

WORLD = {
    "servers": {
        "IO": {
            "host": "127.0.0.1",
            "port": 8005,
            "control_vis": "digital_out_control",
            "params": {"dev_do": {"gamry_aux": 1, "Thorlab_led": 7}},
        },
        "NI": {
            "host": "127.0.0.1",
            "port": 8006,
            "control_vis": "sim_grouped_control",
            "params": {
                "dev_pump": {"PeriPump1": "line9"},
                "dev_gasvalve": {"CO2": "line0"},
            },
        },
        "PLAIN": {"host": "127.0.0.1", "port": 8007, "params": {}},
    }
}


# --------------------------------------------------------------------------
# discovery
# --------------------------------------------------------------------------


def test_only_servers_declaring_control_vis_get_a_block():
    targets = control_targets(WORLD)
    assert [t.server_key for t in targets] == ["IO", "NI"]
    print("test_only_servers_declaring_control_vis_get_a_block PASS")


def test_groups_come_from_the_panel_module_not_the_page():
    # The page knows nothing about which dev_* blocks a server uses; that is
    # the panel module's whole contribution, and it differs per server.
    targets = {t.server_key: t for t in control_targets(WORLD)}

    assert [i.name for i in targets["IO"].items] == ["gamry_aux", "Thorlab_led"]
    assert all(i.group == "dev_do" for i in targets["IO"].items)

    ni_names = [i.name for i in targets["NI"].items]
    assert ni_names == ["PeriPump1", "CO2"], ni_names
    assert [i.group for i in targets["NI"].items] == ["dev_pump", "dev_gasvalve"]
    print("test_groups_come_from_the_panel_module_not_the_page PASS")


def test_limit_vis_narrows_the_page():
    targets = control_targets(WORLD, limit_vis=["NI"])
    assert [t.server_key for t in targets] == ["NI"]
    print("test_limit_vis_narrows_the_page PASS")


def test_an_unresolvable_panel_module_is_skipped_not_raised():
    # A deployment's module that will not import must not take down the page
    # for every other server on it.
    world = {
        "servers": {
            "IO": dict(WORLD["servers"]["IO"]),
            "BAD": {
                "host": "h",
                "port": 1,
                "control_vis": "no_such_control_module",
                "params": {"dev_do": {"x": 1}},
            },
        }
    }
    targets = control_targets(world)
    assert [t.server_key for t in targets] == ["IO"]
    print("test_an_unresolvable_panel_module_is_skipped_not_raised PASS")


# --------------------------------------------------------------------------
# state
# --------------------------------------------------------------------------


@pytest.fixture
def page(monkeypatch, tmp_path):
    """Configure the page and script what the endpoints reply."""
    monkeypatch.setenv("HELAO_CONTROL_SESSION_DIR", str(tmp_path))

    async def _idle(cfg, timeout=3.0):
        return [ServerState("IO", "ok"), ServerState("NI", "ok")]

    monkeypatch.setattr(control_mod, "probe_station", _idle)
    sent = []
    script = {"read": {}, "write": {}}

    async def _read(server_key, host, port):
        return dict(script["read"].get(server_key, {}))

    async def _write(server_key, host, port, do_name, on, ctx=None):
        sent.append((server_key, do_name, on))
        return dict(script["write"])

    monkeypatch.setattr(io_control, "read_digital_outs", _read)
    monkeypatch.setattr(io_control, "set_digital_out", _write)
    monkeypatch.setattr(control_mod, "read_digital_outs", _read)
    monkeypatch.setattr(control_mod, "set_digital_out", _write)
    control_mod.configure_control(WORLD, "REFLEX")
    return sent, script


class _FakeState:
    """A stand-in carrying the three vars and two helpers the handlers touch.

    Deliberately *not* a ``ControlState`` subclass: Reflex intercepts attribute
    assignment on a real state and forwards it to a parent state that does not
    exist outside a session, so every write raises. Duck-typing keeps the
    handlers themselves under test — the transitions are the whole point — with
    none of the session machinery in the way.

    ``async with self`` is how a background handler takes the state lock; here
    it is a no-op.
    """

    def __init__(self):
        self.rows = []
        self.motion_rows = []
        self.status = ""
        self.loaded = False
        self.tick_ms = control_mod.IDLE_TICK_MS
        self.followup_server = ""
        self.followup_since = 0.0
        self.followup_busy = False
        self.holding = False
        self.lock_line = "Locked: reading station state"
        self.session_line = ""
        self.last_notice = ""
        self.checking = False
        self.lock_busy = False
        self.lock_seq = 0
        self.lock_pending = False
        self.lock_at = -1e9
        self.router = types.SimpleNamespace(
            session=types.SimpleNamespace(client_token="tok"),
            headers=types.SimpleNamespace(raw_headers={}),
        )

    _ctx = ControlState._ctx
    _refresh_lock = ControlState._refresh_lock
    _refresh_positions = ControlState._refresh_positions
    _rewrite_motion = ControlState._rewrite_motion
    _begin_followup = ControlState._begin_followup

    # The real implementations, exercised rather than reimplemented. Every
    # non-event method the handlers reach through `self` has to be listed:
    # duck-typing buys isolation from Reflex's session machinery and costs this
    # line, which is why a missing one fails loudly on the next run rather than
    # quietly passing.
    _state_of = ControlState._state_of
    _apply = ControlState._apply
    _read_into_rows = ControlState._read_into_rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _load(state):
    asyncio.run(ControlState.load.fn(state))


def _toggle(state, server_key, do_name):
    asyncio.run(ControlState.toggle.fn(state, server_key, do_name))


def test_every_configured_line_gets_a_row(page):
    state = _FakeState()
    _load(state)

    assert [(r[0], r[1]) for r in state.rows] == [
        ("IO", "gamry_aux"),
        ("IO", "Thorlab_led"),
        ("NI", "PeriPump1"),
        ("NI", "CO2"),
    ]
    print("test_every_configured_line_gets_a_row PASS")


def test_unread_lines_render_unknown_not_off(page):
    _, script = page
    script["read"] = {"IO": {"gamry_aux": True, "Thorlab_led": False}}
    state = _FakeState()
    _load(state)

    by_name = {r[1]: r for r in state.rows}
    assert by_name["gamry_aux"][4] == "on"
    assert by_name["gamry_aux"][3] == "gamry_aux: ON"
    assert by_name["Thorlab_led"][4] == "off"
    # NI answered nothing, so its controls stay unknown rather than off.
    assert by_name["PeriPump1"][4] == "unknown"
    assert by_name["CO2"][3] == "CO2: ?"
    assert "could not read: NI" in state.status, state.status
    print("test_unread_lines_render_unknown_not_off PASS")


def test_toggle_sends_the_opposite_of_the_reported_state(page):
    sent, script = page
    script["read"] = {"IO": {"gamry_aux": True, "Thorlab_led": False}}
    state = _FakeState()
    _load(state)

    script["write"] = {"gamry_aux": False}
    _toggle(state, "IO", "gamry_aux")
    assert sent[-1] == ("IO", "gamry_aux", False), sent

    script["write"] = {"Thorlab_led": True}
    _toggle(state, "IO", "Thorlab_led")
    assert sent[-1] == ("IO", "Thorlab_led", True), sent
    print("test_toggle_sends_the_opposite_of_the_reported_state PASS")


def test_toggling_an_unknown_line_drives_it_off(page):
    sent, script = page
    script["write"] = {"CO2": False}
    state = _FakeState()
    _load(state)

    _toggle(state, "NI", "CO2")

    assert sent == [("NI", "CO2", False)]
    assert {r[1]: r[4] for r in state.rows}["CO2"] == "off"
    print("test_toggling_an_unknown_line_drives_it_off PASS")


def test_a_failed_write_returns_the_control_to_unknown(page):
    _, script = page
    script["read"] = {"IO": {"gamry_aux": True, "Thorlab_led": False}}
    state = _FakeState()
    _load(state)

    script["write"] = {}  # the transport reports failure as an empty dict
    _toggle(state, "IO", "gamry_aux")

    by_name = {r[1]: r for r in state.rows}
    assert by_name["gamry_aux"][4] == "unknown"
    assert "state unknown" in state.status, state.status
    # And only that control changed.
    assert by_name["Thorlab_led"][4] == "off"
    print("test_a_failed_write_returns_the_control_to_unknown PASS")


def test_a_toggle_leaves_every_other_row_alone(page):
    _, script = page
    script["read"] = {
        "IO": {"gamry_aux": True, "Thorlab_led": True},
        "NI": {"PeriPump1": True, "CO2": True},
    }
    state = _FakeState()
    _load(state)

    script["write"] = {"CO2": False}
    _toggle(state, "NI", "CO2")

    states = {r[1]: r[4] for r in state.rows}
    assert states == {
        "gamry_aux": "on",
        "Thorlab_led": "on",
        "PeriPump1": "on",
        "CO2": "off",
    }
    print("test_a_toggle_leaves_every_other_row_alone PASS")


def test_toggling_an_unknown_server_is_a_no_op(page):
    sent, _ = page
    state = _FakeState()
    _load(state)

    _toggle(state, "NOT_A_SERVER", "whatever")

    assert sent == [], "a server not on the page must not reach the transport"
    print("test_toggling_an_unknown_server_is_a_no_op PASS")


def test_load_is_guarded_against_firing_twice(page):
    _, script = page
    script["read"] = {"IO": {"gamry_aux": True}}
    state = _FakeState()
    _load(state)
    before = list(state.rows)

    script["read"] = {"IO": {"gamry_aux": False}}
    _load(state)

    # Reflex can fire on_mount more than once; a second read would stamp over
    # states the user has since commanded.
    assert state.rows == before
    print("test_load_is_guarded_against_firing_twice PASS")


def test_the_control_page_route_is_registered():
    from helao.ui.reflex.app import SHELL_ROUTES

    assert "/control" in SHELL_ROUTES
    print("test_the_control_page_route_is_registered PASS")


def test_every_state_key_has_a_button_class():
    from helao.ui.shared.palette import reflex_control_button_class

    # The three the rows can carry, and nothing else -- an unmapped key would
    # render a control whose colour says nothing about the line it drives.
    for key in ("on", "off", "unknown"):
        assert reflex_control_button_class(key)
    with pytest.raises(KeyError):
        reflex_control_button_class("maybe")
    print("test_every_state_key_has_a_button_class PASS")


def _reread(state):
    asyncio.run(ControlState.reread.fn(state))


def test_reread_refetches_where_load_would_not(page):
    _, script = page
    script["read"] = {"IO": {"gamry_aux": True, "Thorlab_led": True}}
    state = _FakeState()
    _load(state)
    assert {r[1]: r[4] for r in state.rows}["gamry_aux"] == "on"

    # A sequence drives the line while the page is open. `load` is guarded and
    # would do nothing; `reread` is the path that is meant to overwrite.
    script["read"] = {"IO": {"gamry_aux": False, "Thorlab_led": True}}
    _load(state)
    assert {r[1]: r[4] for r in state.rows}[
        "gamry_aux"
    ] == "on", "load must not refetch"

    _reread(state)
    assert {r[1]: r[4] for r in state.rows}["gamry_aux"] == "off"
    print("test_reread_refetches_where_load_would_not PASS")


def test_reread_restores_unknown_for_a_server_that_stops_answering(page):
    _, script = page
    script["read"] = {"IO": {"gamry_aux": True, "Thorlab_led": False}}
    state = _FakeState()
    _load(state)

    script["read"] = {}  # both servers now unreachable
    _reread(state)

    assert all(r[4] == "unknown" for r in state.rows), state.rows
    assert "could not read" in state.status
    print("test_reread_restores_unknown_for_a_server_that_stops_answering PASS")


def test_the_read_button_colour_is_not_a_line_state_colour():
    from helao.ui.shared.palette import (
        REFLEX_CONTROL_READ_CLASS,
        REFLEX_CONTROL_STATE_CLASSES,
    )

    # An action, not a fourth state a digital output could be in.
    assert REFLEX_CONTROL_READ_CLASS not in set(REFLEX_CONTROL_STATE_CLASSES.values())
    print("test_the_read_button_colour_is_not_a_line_state_colour PASS")


def test_the_status_distinguishes_unreachable_from_unknown(page):
    """Three outcomes, because they call for different actions.

    A server that did not answer is a connectivity problem; a server that
    answered but knows nothing about a line is what a write-mirror-only server
    reports on a fresh start. Reporting the second as "read current state" hid
    exactly the fact an engineer needed on the NI panel.
    """
    _, script = page
    state = _FakeState()

    # answered, but knows nothing about anything
    script["read"] = {
        "IO": {"gamry_aux": None, "Thorlab_led": None},
        "NI": {"PeriPump1": None, "CO2": None},
    }
    _load(state)
    assert "unknown: gamry_aux" in state.status, state.status
    assert "could not read" not in state.status, state.status

    # did not answer at all
    script["read"] = {}
    _reread(state)
    assert "could not read" in state.status, state.status

    # everything known
    script["read"] = {
        "IO": {"gamry_aux": True, "Thorlab_led": False},
        "NI": {"PeriPump1": True, "CO2": False},
    }
    _reread(state)
    assert state.status == "read current state", state.status
    print("test_the_status_distinguishes_unreachable_from_unknown PASS")


# --------------------------------------------------------------------------
# grouping
# --------------------------------------------------------------------------


def _rendered(component) -> str:
    """Flatten a Reflex component to the text a build would compile.

    The grouping is a layout property, and layout is what a handler test cannot
    see: `rows` is flat and page-wide, so a group heading with a filter that
    forgot the group would render every one of a server's controls under every
    one of its headings and no state assertion would notice.
    """
    return json.dumps(component.render(), default=str)


def test_a_grouped_server_renders_a_heading_per_group(page):
    control_mod.configure_control(WORLD, "REFLEX")
    text = _rendered(control_mod.control_page())

    # Headings are the group name without the dev_ prefix, as in the Bokeh
    # panel; a single-group server gets none, since it would just repeat "do".
    assert "pump:" in text and "gasvalve:" in text, text
    assert "do:" not in text, text
    print("test_a_grouped_server_renders_a_heading_per_group PASS")


def test_a_grouped_control_is_filtered_by_group_as_well_as_server(page):
    control_mod.configure_control(WORLD, "REFLEX")
    text = _rendered(control_mod.control_page())

    # Both halves of the condition, per group. Without the group half every
    # control of that server would appear under every heading it has.
    for group in ("dev_pump", "dev_gasvalve"):
        assert group in text, f"{group} is not filtered on: {text}"
    print("test_a_grouped_control_is_filtered_by_group_as_well_as_server PASS")


def test_a_server_with_no_lines_says_so_rather_than_rendering_a_group(page):
    world = {
        "servers": {
            "EMPTY": {
                "host": "127.0.0.1",
                "port": 8008,
                "control_vis": "digital_out_control",
                "params": {},
            }
        }
    }
    control_mod.configure_control(world, "REFLEX")
    try:
        text = _rendered(control_mod.control_page())
        assert "no digital outputs configured" in text, text
    finally:
        control_mod.configure_control(WORLD, "REFLEX")
    print("test_a_server_with_no_lines_says_so_rather_than_rendering_a_group PASS")


# --------------------------------------------------------------------------
# control lock
# --------------------------------------------------------------------------


def _take(state, on=True):
    asyncio.run(ControlState.take_control.fn(state, on))


def test_toggle_refused_when_not_holding(page, monkeypatch):
    _, script = page
    calls = []

    async def _dispatch(**kw):
        calls.append(kw)
        return ({}, None)

    monkeypatch.setattr(io_control, "async_private_dispatcher", _dispatch)
    monkeypatch.setattr(control_mod, "set_digital_out", _real_set_digital_out)
    script["read"] = {"IO": {"gamry_aux": True}}
    state = _FakeState()
    _load(state)

    _toggle(state, "IO", "gamry_aux")

    assert calls == [], "a refused toggle must not reach the dispatcher"
    assert state.status == "Take control first", state.status
    assert state.checking is False
    print("test_toggle_refused_when_not_holding PASS")


def test_stop_enabled_without_session(page, monkeypatch):
    from helao.core.error import ErrorCodes
    from helao.ui.shared import motion_control

    stopped = []

    async def _stop(server_key, host, port):
        stopped.append(server_key)
        return ErrorCodes.none, {"stopped": ["x"]}

    monkeypatch.setattr(control_mod, "stop_motion", _stop)
    state = _FakeState()
    assert state.holding is False

    asyncio.run(ControlState.stop.fn(state, "IO"))

    assert stopped == ["IO"]
    print("test_stop_enabled_without_session PASS")


def test_take_control_sets_holding(page):
    state = _FakeState()
    _take(state, True)
    assert state.holding is True
    assert state.session_line == ""

    _take(state, False)
    assert state.holding is False
    print("test_take_control_sets_holding PASS")


def test_second_tab_cannot_take_a_held_session(page):
    a, b = _FakeState(), _FakeState()
    b.router.session.client_token = "other"
    _take(a)
    _take(b)
    assert a.holding and not b.holding
    assert b.session_line.startswith("Controlled by remote"), b.session_line
    print("test_second_tab_cannot_take_a_held_session PASS")


def _tls_on(monkeypatch):
    monkeypatch.setattr(control_mod, "tls_enabled", lambda: True)


def test_console_header_marks_station_side(page, monkeypatch):
    _tls_on(monkeypatch)
    state = _FakeState()
    state.router.headers.raw_headers = {"x-helao-client-cn": "STATION1-console"}
    monkeypatch.setitem(control_mod._CONFIG, "station_host", "station1")

    ctx = state._ctx()

    assert ctx.holder.side == "station"
    assert ctx.holder.label == "station console"
    assert ctx.holder.id == "reflex:tok"
    print("test_console_header_marks_station_side PASS")


def test_hub_header_labels_the_holder_remote_hub(page, monkeypatch):
    _tls_on(monkeypatch)
    state = _FakeState()
    state.router.headers.raw_headers = {"x-helao-client-cn": "hte-note-01-proxy"}
    assert state._ctx().holder.label == "remote (hub)"
    print("test_hub_header_labels_the_holder_remote_hub PASS")


def test_session_file_is_logged_at_configure(monkeypatch):
    msgs = []
    monkeypatch.setattr(control_mod.LOGGER, "info", msgs.append)
    control_mod.configure_control(WORLD, "REFLEX")
    assert any("control session file" in m and ".json" in m for m in msgs), msgs


def test_lock_line_starts_locked_and_load_refreshes_it(page, monkeypatch):
    assert ControlState.get_fields()["lock_line"].default == "Locked: reading station state"

    async def _idle(cfg, timeout=3.0):
        return []

    monkeypatch.setattr(control_mod, "probe_station", _idle)
    state = _FakeState()
    assert state.lock_line == "Locked: reading station state"
    _load(state)
    assert state.lock_line == ""  # load refreshed it without waiting for a tick


def test_cancelled_refresh_does_not_unlock_the_display(page, monkeypatch):
    state = _FakeState()
    _take(state)
    assert state.holding

    async def _cancel(cfg, timeout=3.0):
        raise asyncio.CancelledError

    monkeypatch.setattr(control_mod, "probe_station", _cancel)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(state._refresh_lock(state._ctx(), force=True))
    assert not state.holding
    assert state.lock_line == "Locked: reading station state"


def test_station_host_fqdn_is_normalised(monkeypatch):
    world = {"servers": {"REFLEX": {"host": "Station1.Example.edu", "port": 1}}}
    control_mod.configure_control(world, "REFLEX")
    assert control_mod._CONFIG["station_host"] == "station1"
    print("test_station_host_fqdn_is_normalised PASS")


def test_header_ignored_without_tls(page, monkeypatch):
    monkeypatch.setattr(control_mod, "tls_enabled", lambda: False)
    state = _FakeState()
    state.router.headers.raw_headers = {"x-helao-client-cn": "STATION1-console"}
    assert state._ctx().holder.side == "remote"
    print("test_header_ignored_without_tls PASS")


def test_refresh_shows_lock_line_and_fails_closed(page, monkeypatch):
    state = _FakeState()
    _take(state)

    async def _busy(cfg, timeout=3.0):
        return [ServerState("IO", "ok", active=("run_CA",))]

    monkeypatch.setattr(control_mod, "probe_station", _busy)
    state.lock_at = -1e9  # defeat the throttle
    asyncio.run(ControlState.follow_up.fn(state))
    assert state.lock_line == "Locked: IO running run_CA", state.lock_line
    state.lock_at = -1e9  # defeat the throttle

    async def _boom(cfg, timeout=3.0):
        raise RuntimeError("x")

    monkeypatch.setattr(control_mod, "probe_station", _boom)
    asyncio.run(ControlState.follow_up.fn(state))
    assert state.lock_line == "Locked: cannot read station state"
    print("test_refresh_shows_lock_line_and_fails_closed PASS")


def test_release_on_unmount_drops_the_session(page):
    state = _FakeState()
    _take(state)
    asyncio.run(ControlState.release_on_unmount.fn(state))
    assert state.holding is False
    assert state._ctx().store.current() is None
    print("test_release_on_unmount_drops_the_session PASS")


def test_page_has_take_control_switch_and_stop_is_ungated(page):
    text = _rendered(control_mod.control_page())
    assert "Take control" in text
    assert "can_command" in text
    print("test_page_has_take_control_switch_and_stop_is_ungated PASS")


def test_move_refused_when_not_holding_shows_the_reason(page, monkeypatch):
    async def _locked(**kw):
        raise control_mod.ControlLocked("Take control first")

    monkeypatch.setattr(control_mod, "move_axis", _locked)
    state = _FakeState()
    state.motion_rows = [["MOTOR", "x", "", "1", "relative", "mm", "ready", "enabled", "", "", ""]]
    state.followup_server = ""
    monkeypatch.setitem(control_mod._CONFIG, "servers", {"MOTOR": types.SimpleNamespace(
        server_key="MOTOR", host="h", port=1,
        axes=(types.SimpleNamespace(axis="x", move_enabled=True),))})
    monkeypatch.setattr(control_mod, "exceeds_warn_threshold", lambda *a, **k: False)
    state._motion_row_of = lambda s, a: state.motion_rows[0]
    asyncio.run(ControlState.move.fn(state, "MOTOR", "x"))
    assert "Take control first" in state.status, state.status
    assert state.checking is False
    print("test_move_refused_when_not_holding_shows_the_reason PASS")


def test_refresh_is_throttled(page, monkeypatch):
    n = []

    async def _probe(cfg, timeout=3.0):
        n.append(1)
        return []

    monkeypatch.setattr(control_mod, "probe_station", _probe)
    state = _FakeState()
    for _ in range(3):
        asyncio.run(ControlState.follow_up.fn(state))
    assert len(n) == 1, n
    print("test_refresh_is_throttled PASS")


def test_stale_refresh_cannot_undo_a_take(page, monkeypatch):
    state = _FakeState()

    async def _probe(cfg, timeout=3.0):
        # A take lands while this refresh is in flight.
        state.lock_seq += 1
        state.holding = True
        return []

    monkeypatch.setattr(control_mod, "probe_station", _probe)
    asyncio.run(state._refresh_lock(state._ctx()))
    assert state.holding is True
    print("test_stale_refresh_cannot_undo_a_take PASS")


def test_checking_never_sticks_if_ctx_fails(page):
    state = _FakeState()
    state.router = None  # _ctx() raises
    with pytest.raises(AttributeError):
        _toggle(state, "IO", "gamry_aux")
    assert state.checking is False
    print("test_checking_never_sticks_if_ctx_fails PASS")


def test_free_state_prompts_to_take_control(page):
    state = _FakeState()
    asyncio.run(state._refresh_lock(state._ctx()))
    assert state.session_line == "Take control to send commands", state.session_line
    print("test_free_state_prompts_to_take_control PASS")


def test_any_tab_releases_when_orchestrator_goes_busy(page, monkeypatch):
    a, b = _FakeState(), _FakeState()
    b.router.session.client_token = "other"
    _take(a)

    async def _busy(cfg, timeout=3.0):
        return [ServerState("ORCH", "ok", orch_state="busy")]

    monkeypatch.setattr(control_mod, "probe_station", _busy)
    asyncio.run(b._refresh_lock(b._ctx(), force=True))  # b does not hold
    assert b._ctx().store.current() is None
    asyncio.run(a._refresh_lock(a._ctx(), force=True))
    assert a.holding is False
    assert a.session_line == "Released: orchestrator started", a.session_line
    print("test_any_tab_releases_when_orchestrator_goes_busy PASS")


def test_ip_host_warns_at_configure(monkeypatch):
    msgs = []
    monkeypatch.setattr(control_mod.LOGGER, "warning", msgs.append)
    control_mod.configure_control(
        {"servers": {"REFLEX": {"host": "10.0.0.5", "port": 1}}}, "REFLEX"
    )
    assert any("IP address" in m for m in msgs), msgs
    print("test_ip_host_warns_at_configure PASS")


def test_idle_tick_with_jitter_still_refreshes(page, monkeypatch):
    n = []

    async def _probe(cfg, timeout=3.0):
        n.append(1)
        return []

    monkeypatch.setattr(control_mod, "probe_station", _probe)
    state = _FakeState()
    state.lock_at = control_mod.time.monotonic() - 4.99
    asyncio.run(ControlState.follow_up.fn(state))
    assert n == [1], n
    print("test_idle_tick_with_jitter_still_refreshes PASS")


def test_stale_busy_does_not_release_a_newer_holder(page, monkeypatch):
    a, c, b = _FakeState(), _FakeState(), _FakeState()
    c.router.session.client_token = "c"
    b.router.session.client_token = "b"
    _take(a)

    async def _busy_then_swap(cfg, timeout=3.0):
        # While b's refresh is in flight: a releases, c takes.
        store = a._ctx().store
        store.release(a._ctx().holder.id)
        store.take(c._ctx().holder)
        return [ServerState("ORCH", "ok", orch_state="busy")]

    monkeypatch.setattr(control_mod, "probe_station", _busy_then_swap)
    asyncio.run(b._refresh_lock(b._ctx(), force=True))
    assert b._ctx().store.current()["holder_id"] == "reflex:c"
    print("test_stale_busy_does_not_release_a_newer_holder PASS")


def test_unmount_bumps_the_sequence(page):
    state = _FakeState()
    asyncio.run(ControlState.release_on_unmount.fn(state))
    assert state.lock_seq == 1
    print("test_unmount_bumps_the_sequence PASS")


def test_forced_refresh_during_a_running_one_reruns_once(page, monkeypatch):
    state = _FakeState()
    n = []

    async def _probe(cfg, timeout=3.0):
        n.append(1)
        if len(n) == 1:  # a take's forced refresh arrives mid-flight
            await state._refresh_lock(state._ctx(), force=True)
            assert state.lock_pending is True
        return []

    monkeypatch.setattr(control_mod, "probe_station", _probe)
    asyncio.run(state._refresh_lock(state._ctx(), force=True))
    assert len(n) == 2 and state.lock_pending is False, n
    print("test_forced_refresh_during_a_running_one_reruns_once PASS")
