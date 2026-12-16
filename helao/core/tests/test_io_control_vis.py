"""The Bokeh digital-output control panel.

Built against a fake ``Vis`` and a stubbed transport, so no hardware and no
running action server. What matters here is what an engineer sees: that a line
whose state nobody knows does not render like a line that is off, that a failed
write does not leave a control claiming success, and that a click sends the
*opposite* of the state the server last reported rather than of whatever the
button happens to look like.
"""

import asyncio

import pytest
from bokeh.document import Document
from bokeh.models import Button, Div

from helao.ui.shared import control_lock as cl
from helao.ui.shared import io_control
from helao.ui.bokeh.io_control_vis import DigitalOutPanel

_REAL_SET_DIGITAL_OUT = io_control.set_digital_out

SERVERS = {
    "IO": {
        "host": "127.0.0.1",
        "port": 8005,
        "params": {"dev_do": {"gamry_aux": 1, "Thorlab_led": 7}},
    },
    "NI": {
        "host": "127.0.0.1",
        "port": 8006,
        "params": {
            "dev_pump": {"PeriPump1": "line9"},
            "dev_gasvalve": {"CO2": "line0", "Ar": "line2"},
        },
    },
    "BARE": {"host": "127.0.0.1", "port": 8007, "params": {}},
}


@pytest.fixture(autouse=True)
def station(tmp_path, monkeypatch):
    """Idle station and a private session file; ``probe['states']`` is scriptable."""
    from helao.ui.bokeh import control_session

    probe = {"states": [cl.ServerState("IO", "ok")]}

    async def _probe(cfg, timeout=3.0):
        return list(probe["states"])

    monkeypatch.setenv("HELAO_CONTROL_SESSION_DIR", str(tmp_path))
    monkeypatch.setattr(control_session, "probe_station", _probe)
    monkeypatch.setattr(cl, "probe_station", _probe)
    return probe


class _FakeVis:
    def __init__(self, doc):
        self.doc = doc
        self.world_cfg = {"servers": SERVERS}


def _drain(doc):
    """Run whatever the panel queued on the document, including coroutines."""
    for _ in range(8):
        callbacks = list(doc.session_callbacks)
        if not callbacks:
            break
        for cb in callbacks:
            result = cb.callback()
            if asyncio.iscoroutine(result):
                asyncio.run(result)


class _Panel(DigitalOutPanel):
    DO_GROUPS = ("dev_do",)
    TITLE = "Test controls"


class _GroupedPanel(DigitalOutPanel):
    DO_GROUPS = ("dev_pump", "dev_gasvalve")
    TITLE = "Test controls"


@pytest.fixture
def transport(monkeypatch):
    """Script what the private endpoints reply, and record what was sent."""
    sent = []
    script = {"read": {}, "write": {}}

    async def _read(server_key, host, port):
        return dict(script["read"])

    async def _write(server_key, host, port, do_name, on, ctx=None):
        sent.append((do_name, on))
        return dict(script["write"])

    monkeypatch.setattr(io_control, "read_digital_outs", _read)
    monkeypatch.setattr(io_control, "set_digital_out", _write)
    # The panel imported the names directly, so patch them there too.
    import helao.ui.bokeh.io_control_vis as mod

    monkeypatch.setattr(mod, "read_digital_outs", _read)
    monkeypatch.setattr(mod, "set_digital_out", _write)
    return sent, script


def _build(cls, serv_key, doc=None):
    doc = doc or Document()
    panel = cls(_FakeVis(doc), serv_key)
    _drain(doc)
    return panel


def _buttons(panel):
    return {name: btn for name, btn in panel.buttons.items()}


# --------------------------------------------------------------------------


def test_one_control_per_configured_line(transport):
    panel = _build(_Panel, "IO")
    assert set(panel.buttons) == {"gamry_aux", "Thorlab_led"}
    assert all(isinstance(b, Button) for b in panel.buttons.values())
    print("test_one_control_per_configured_line PASS")


def test_a_server_absent_from_the_config_mounts_nothing():
    doc = Document()
    panel = _Panel(_FakeVis(doc), "NOT_IN_CONFIG")
    assert panel.connected is False
    assert not doc.roots, "an absent server must not put anything on the page"
    print("test_a_server_absent_from_the_config_mounts_nothing PASS")


def test_a_server_with_no_outputs_says_so(transport):
    panel = _build(_Panel, "BARE")
    assert panel.buttons == {}
    text = " ".join(
        d.text for d in panel.layout.select({"type": Div})  # type: ignore[arg-type]
    )
    assert "no digital outputs configured" in text, text
    print("test_a_server_with_no_outputs_says_so PASS")


def test_controls_start_unknown_and_look_different_from_off(transport):
    # Nothing scripted for the read, so the panel learns nothing.
    panel = _build(_Panel, "IO")
    button = panel.buttons["gamry_aux"]

    assert panel.states["gamry_aux"] is None
    assert button.label.endswith(": ?"), button.label
    unknown_type = button.button_type

    # Now drive it off and compare: the two must not render the same.
    transport[1]["write"] = {"gamry_aux": False}
    panel._callback_toggle(None, do_name="gamry_aux")
    _drain(panel.vis.doc)

    assert panel.states["gamry_aux"] is False
    assert button.label.endswith(": OFF"), button.label
    assert (
        button.button_type != unknown_type
    ), "unknown and off must be visually distinct"
    print("test_controls_start_unknown_and_look_different_from_off PASS")


def test_open_time_read_populates_every_control(transport):
    _, script = transport
    script["read"] = {"gamry_aux": True, "Thorlab_led": False}

    panel = _build(_Panel, "IO")

    assert panel.states == {"gamry_aux": True, "Thorlab_led": False}
    assert panel.buttons["gamry_aux"].label.endswith(": ON")
    assert panel.buttons["Thorlab_led"].label.endswith(": OFF")
    print("test_open_time_read_populates_every_control PASS")


def test_a_partial_read_leaves_the_rest_unknown(transport):
    _, script = transport
    script["read"] = {"gamry_aux": True, "Thorlab_led": None}

    panel = _build(_Panel, "IO")

    assert panel.states["gamry_aux"] is True
    assert panel.states["Thorlab_led"] is None
    assert "unknown: Thorlab_led" in panel.status_div.text, panel.status_div.text
    print("test_a_partial_read_leaves_the_rest_unknown PASS")


def test_click_sends_the_opposite_of_the_reported_state(transport):
    sent, script = transport
    script["read"] = {"gamry_aux": True, "Thorlab_led": False}
    panel = _build(_Panel, "IO")

    script["write"] = {"gamry_aux": False}
    panel._callback_toggle(None, do_name="gamry_aux")
    _drain(panel.vis.doc)
    assert sent[-1] == ("gamry_aux", False), sent

    script["write"] = {"Thorlab_led": True}
    panel._callback_toggle(None, do_name="Thorlab_led")
    _drain(panel.vis.doc)
    assert sent[-1] == ("Thorlab_led", True), sent
    print("test_click_sends_the_opposite_of_the_reported_state PASS")


def test_clicking_an_unknown_line_drives_it_off(transport):
    # Safe direction for a control whose state nobody knows, and it makes the
    # line definite from then on.
    sent, script = transport
    script["write"] = {"gamry_aux": False}

    panel = _build(_Panel, "IO")
    assert panel.states["gamry_aux"] is None
    panel._callback_toggle(None, do_name="gamry_aux")
    _drain(panel.vis.doc)

    assert sent == [("gamry_aux", False)]
    assert panel.states["gamry_aux"] is False
    print("test_clicking_an_unknown_line_drives_it_off PASS")


def test_a_failed_write_returns_the_control_to_unknown(transport):
    _, script = transport
    script["read"] = {"gamry_aux": True, "Thorlab_led": False}
    panel = _build(_Panel, "IO")
    assert panel.states["gamry_aux"] is True

    script["write"] = {}  # the transport reports failure as an empty dict
    panel._callback_toggle(None, do_name="gamry_aux")
    _drain(panel.vis.doc)

    # NOT False, and not still True: the write may or may not have landed, so
    # the only honest state is unknown.
    assert panel.states["gamry_aux"] is None
    assert panel.buttons["gamry_aux"].label.endswith(": ?")
    assert "unknown" in panel.status_div.text, panel.status_div.text
    print("test_a_failed_write_returns_the_control_to_unknown PASS")


def test_an_unreachable_server_leaves_every_control_unknown(transport):
    _, script = transport
    script["read"] = {}  # transport reports an unreachable server this way

    panel = _build(_Panel, "IO")

    assert all(v is None for v in panel.states.values())
    assert "could not read current state" in panel.status_div.text
    print("test_an_unreachable_server_leaves_every_control_unknown PASS")


def test_a_grouped_server_renders_a_heading_per_group(transport):
    panel = _build(_GroupedPanel, "NI")

    assert set(panel.buttons) == {"PeriPump1", "CO2", "Ar"}
    text = " ".join(
        d.text for d in panel.layout.select({"type": Div})  # type: ignore[arg-type]
    )
    # Headings are the group name without the dev_ prefix; a single-group panel
    # gets none, since it would just repeat "dev_do".
    assert "pump:" in text and "gasvalve:" in text, text

    single = _build(_Panel, "IO", doc=Document())
    single_text = " ".join(
        d.text for d in single.layout.select({"type": Div})  # type: ignore[arg-type]
    )
    assert "do:" not in single_text, single_text
    print("test_a_grouped_server_renders_a_heading_per_group PASS")


def test_a_reply_about_other_lines_does_not_invent_controls(transport):
    # A server that reports more names than this panel was built for must not
    # grow the panel's state behind its back.
    _, script = transport
    script["read"] = {"gamry_aux": True, "surprise": True}

    panel = _build(_Panel, "IO")

    assert set(panel.states) == {"gamry_aux", "Thorlab_led"}
    print("test_a_reply_about_other_lines_does_not_invent_controls PASS")


def test_the_read_button_refetches_every_line(transport):
    _, script = transport
    script["read"] = {"gamry_aux": True, "Thorlab_led": True}
    panel = _build(_Panel, "IO")
    assert panel.states["gamry_aux"] is True

    # A sequence drives the line while the panel is open; the panel cannot
    # know, because it only learns what it commands itself.
    script["read"] = {"gamry_aux": False, "Thorlab_led": True}
    assert panel.states["gamry_aux"] is True, "still showing the stale value"

    panel._callback_read(None)
    _drain(panel.vis.doc)

    assert panel.states["gamry_aux"] is False
    assert panel.buttons["gamry_aux"].label.endswith(": OFF")
    print("test_the_read_button_refetches_every_line PASS")


def test_the_read_button_is_not_a_line_state_colour(transport):
    panel = _build(_Panel, "IO")
    # `primary`, so it cannot be mistaken for a fourth state beside the
    # success/default/warning the controls themselves use.
    assert panel.read_button.button_type == "primary"
    assert panel.read_button.button_type not in {
        b.button_type for b in panel.buttons.values()
    }
    print("test_the_read_button_is_not_a_line_state_colour PASS")


def test_a_server_with_no_outputs_gets_no_read_button(transport):
    panel = _build(_Panel, "BARE")
    labels = [b.label for b in panel.layout.select({"type": Button})]
    assert labels == [], labels
    print("test_a_server_with_no_outputs_gets_no_read_button PASS")


# --------------------------------------------------------------------------
# Control lock.


def _refresh(panel):
    asyncio.run(panel.control._refresh(force=True))
    _drain(panel.vis.doc)


def _take(panel):
    ctx = panel.control.ctx
    assert ctx.store.take(ctx.holder)[0]
    _refresh(panel)


def test_io_toggle_refused_when_busy(transport, station, monkeypatch):
    dispatched = []

    async def _dispatch(**kw):
        dispatched.append(kw)
        return {"gamry_aux": True}, cl.ErrorCodes.none

    monkeypatch.setattr(io_control, "async_private_dispatcher", _dispatch)
    import helao.ui.bokeh.io_control_vis as mod

    monkeypatch.setattr(mod, "set_digital_out", _REAL_SET_DIGITAL_OUT)
    panel = _build(_Panel, "IO")
    _take(panel)
    station["states"] = [cl.ServerState("IO", "ok", active=("run_CA",))]
    panel._callback_toggle(None, do_name="gamry_aux")
    _drain(panel.vis.doc)
    assert dispatched == []
    assert "IO running run_CA" in panel.status_div.text
    print("test_io_toggle_refused_when_busy PASS")


def test_io_toggle_sends_when_holding(transport, monkeypatch):
    sent, _ = transport
    panel = _build(_Panel, "IO")
    _take(panel)
    assert panel.buttons["gamry_aux"].disabled is False
    panel._callback_toggle(None, do_name="gamry_aux")
    _drain(panel.vis.doc)
    assert sent == [("gamry_aux", False)]
    print("test_io_toggle_sends_when_holding PASS")


def test_io_buttons_disabled_until_control_taken(transport):
    panel = _build(_Panel, "IO")
    assert panel.buttons["gamry_aux"].disabled is True
    assert panel.read_button.disabled is False
    assert "Take control to send commands" in panel.control.div.text
    print("test_io_buttons_disabled_until_control_taken PASS")


def test_toggle_reads_release_control_while_holding(transport):
    panel = _build(_Panel, "IO")
    t = panel.control.toggle
    assert (t.label, t.button_type) == ("Take control", "primary")
    assert t.align == "center" and panel.control.div.align == "center"
    _take(panel)
    assert (t.label, t.button_type) == ("Release control", "warning")
    ctx = panel.control.ctx
    ctx.store.release(ctx.holder.id)
    _refresh(panel)
    assert (t.label, t.button_type) == ("Take control", "primary")
    print("test_toggle_reads_release_control_while_holding PASS")


def test_two_panels_share_one_toggle_and_holder(transport):
    from bokeh.models import Toggle

    doc = Document()
    a = _build(_Panel, "IO", doc)
    b = _build(_GroupedPanel, "NI", doc)
    assert a.control is b.control
    assert len([m for r in doc.roots for m in r.select({"type": Toggle})]) == 1
    print("test_two_panels_share_one_toggle_and_holder PASS")


def test_session_destroyed_releases(transport):
    doc = Document()
    panel = _build(_Panel, "IO", doc)
    _take(panel)
    assert panel.control.ctx.store.current()["holder_id"] == panel.control.ctx.holder.id
    for cb in doc.session_destroyed_callbacks:
        cb(None)
    panel.control._release_thread.join(5)
    assert panel.control.ctx.store.current() is None
    print("test_session_destroyed_releases PASS")


def test_unreadable_station_fails_closed(transport, station):
    station["states"] = [cl.ServerState("IO", "unknown", reason="timeout")]
    panel = _build(_Panel, "IO")
    assert "cannot read station state" in panel.control.div.text
    print("test_unreadable_station_fails_closed PASS")


def test_orchestrator_start_releases_any_holder(transport, station):
    panel = _build(_Panel, "IO")
    _take(panel)
    station["states"] = [cl.ServerState("IO", "ok", orch_state="busy")]
    _refresh(panel)
    assert panel.control.ctx.store.current() is None
    assert "Released: orchestrator started" in panel.control.div.text
    print("test_orchestrator_start_releases_any_holder PASS")
