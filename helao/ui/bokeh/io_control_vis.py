"""The Bokeh half of the digital-output control panel.

One class, :class:`DigitalOutPanel`, which a deployment's panel module
subclasses with nothing but the ``dev_*`` group names its server uses. The
contents are built from the station config at mount time, so a station gains or
loses a control by editing that server's config block and restarting — no panel
module changes.

The Reflex half renders the same items from the same
:mod:`helao.ui.shared.io_control` layer; behaviour belongs there, not here.
"""

__all__ = ["DigitalOutPanel"]

from functools import partial

from bokeh.document import without_document_lock
from bokeh.events import ButtonClick
from bokeh.layouts import Spacer, layout, row
from bokeh.models import Button, Div

from helao.ui.bokeh.control_session import ControlSession
from helao.ui.bokeh.theme import (
    SECTION_MARGIN,
    semantic_button_stylesheet,
    stretch_section,
)
from helao.ui.shared.control_lock import ControlLocked
from helao.ui.shared.io_control import (
    discover_do_items,
    group_do_items,
    group_heading,
    read_digital_outs,
    set_digital_out,
    state_label,
)
from helao.ui.shared.palette import BODY_TEXT, HEADING_TEXT, PANEL_BG, panel_styles
from helao.helpers import helao_logging as logging
from helao.helpers.tls import http_url

LOGGER = logging.make_logger(__file__) if logging.LOGGER is None else logging.LOGGER

#: Width of one toggle. Fixed, not stretched: these are buttons, and a row of
#: page-wide buttons reads as a menu rather than as a bank of controls.
TOGGLE_WIDTH = 150

#: Controls per row before wrapping. A station with twenty lines (ccsi1) needs
#: to wrap; four across keeps a group's controls in view together.
TOGGLES_PER_ROW = 4


class DigitalOutPanel:
    """A bank of toggle buttons, one per configured digital output.

    Subclasses set :attr:`DO_GROUPS` and, optionally, :attr:`TITLE`. The
    constructor signature is the one ``mount_visualizers`` calls, so a panel is
    declared in a config exactly like a visualizer is.

    Attributes:
        DO_GROUPS: ``dev_*`` config blocks to read, in display order.
        TITLE: Heading shown above the controls.
    """

    #: Overridden per server. ``("dev_do",)`` for a single-block server.
    DO_GROUPS: tuple = ("dev_do",)

    #: Overridden per server.
    TITLE: str = "Digital outputs"

    def __init__(self, vis_serv, serv_key: str):
        """Build the panel for ``serv_key`` and mount it on the document.

        Args:
            vis_serv: Host :class:`Vis` server providing the Bokeh document.
            serv_key: Config key of the action server to control. A key absent
                from the config leaves ``connected`` ``False`` and mounts
                nothing, matching how the visualizers handle it.
        """
        self.vis = vis_serv
        self.serv_key = serv_key
        self.serv_config = self.vis.world_cfg["servers"].get(serv_key, None)
        self.connected = self.serv_config is not None
        if not self.connected:
            return

        self.host = self.serv_config.get("host", None)
        self.port = self.serv_config.get("port", None)
        #: Control lock shared by every panel on this document.
        self.control = ControlSession.for_doc(self.vis)
        # `getattr` rather than `self.DO_GROUPS`, because the class default
        # above is silently *wrong* for a panel that is not a digital-output
        # panel rather than absent. A sibling control panel declaring nothing
        # would inherit ("dev_do",) and render a phantom bank of outputs read
        # from a server that has none — no error, just controls for lines that
        # do not exist. An empty tuple renders the honest "none configured".
        self.items = discover_do_items(self.serv_config, getattr(self, "DO_GROUPS", ()))
        #: Last known state per line; every control starts unknown and the
        #: open-time read fills in what it can.
        self.states = {item.name: None for item in self.items}
        self.buttons = {}

        self.status_div = Div(
            text="reading current state...",
            sizing_mode="stretch_width",
            height=15,
            styles={"font-size": "100%", "color": BODY_TEXT},
        )

        docs_url = http_url(self.host, self.port, "/docs#/")
        server_link = f'<a href="{docs_url}" target="_blank">\'{self.serv_key}\'</a>'
        header = f"<b>{self.TITLE} for server {server_link}</b>"

        rows = [
            [Spacer(width=20), Div(text=header, sizing_mode="stretch_width", height=15)]
        ]
        if not self.items:
            rows.append(
                [
                    Spacer(width=20),
                    Div(
                        text="<i>no digital outputs configured</i>",
                        sizing_mode="stretch_width",
                        height=15,
                        styles={"color": BODY_TEXT},
                    ),
                ]
            )
        else:
            rows.extend(self._build_group_rows())
        # Re-read on demand. The panel reads once when it opens and otherwise
        # only learns what it has commanded itself, so after a sequence has
        # driven a line — or after a panel has been left open a while — this is
        # how an engineer gets the truth back without reloading the page.
        # `primary`, so it does not read as a fourth line state beside the
        # success/default/warning the controls use.
        self.read_button = Button(
            label="Read state",
            button_type="primary",
            width=TOGGLE_WIDTH,
            stylesheets=[semantic_button_stylesheet()],
        )
        self.read_button.on_event(ButtonClick, self._callback_read)
        if self.items:
            rows.append([Spacer(width=20), self.read_button])
        rows.append([Spacer(width=20), self.status_div])
        rows.append(Spacer(height=10))

        self.layout = stretch_section(
            layout(rows, styles=panel_styles(PANEL_BG), margin=SECTION_MARGIN)
        )
        self.vis.doc.add_root(self.layout)
        self.vis.doc.add_root(Spacer(height=10))

        # Read once, on the next tick rather than here: the document is not
        # servable until this constructor returns, and the read is a network
        # round trip to another server.
        self.vis.doc.add_next_tick_callback(self._refresh_states)

    def _build_group_rows(self) -> list:
        """Return the layout rows for the controls, grouped and wrapped."""
        rows = []
        grouped = group_do_items(self.items)
        for group, in_group in grouped:
            if len(grouped) > 1:
                # Only worth a heading when a server has more than one populated
                # group; on a single-block server it would just repeat "dev_do".
                rows.append(
                    [
                        Spacer(width=20),
                        Div(
                            text=f"<b>{group_heading(group)}:</b>",
                            sizing_mode="stretch_width",
                            height=15,
                            styles={"color": HEADING_TEXT},
                        ),
                    ]
                )
            for start in range(0, len(in_group), TOGGLES_PER_ROW):
                chunk = in_group[start : start + TOGGLES_PER_ROW]
                rows.append(
                    [
                        Spacer(width=20),
                        row(
                            *[self._make_toggle(item) for item in chunk],
                            spacing=4,
                            sizing_mode="stretch_width",
                        ),
                    ]
                )
        return rows

    def _make_toggle(self, item) -> Button:
        """Build one line's button and wire its click.

        A ``Button`` rather than a ``Toggle``: a Toggle's pressed-ness is its
        own state, which would show the *click* rather than the instrument, and
        it has no third position for unknown. This carries the state in its
        label and colour instead, and always reports what the server last said.

        Args:
            item: The :class:`~helao.ui.shared.io_control.DoItem` to render.

        Returns:
            Button: The control, already registered in ``self.buttons``.
        """
        button = Button(
            label=self._button_label(item.name),
            button_type="default",
            width=TOGGLE_WIDTH,
            stylesheets=[semantic_button_stylesheet()],
        )
        button.on_event(ButtonClick, partial(self._callback_toggle, do_name=item.name))
        self.buttons[item.name] = button
        self.control.register(button)
        self._restyle(item.name)
        return button

    def _button_label(self, do_name: str) -> str:
        """Return ``"<name>: ON|OFF|?"``."""
        return f"{do_name}: {state_label(self.states.get(do_name))}"

    def _restyle(self, do_name: str) -> None:
        """Set a button's label and semantic colour from its state."""
        button = self.buttons.get(do_name)
        if button is None:
            return
        state = self.states.get(do_name)
        button.label = self._button_label(do_name)
        # success for on, default for off, warning for unknown: unknown must
        # not look like either settled state, or the panel misreports the
        # instrument by omission.
        button.button_type = (
            "warning" if state is None else ("success" if state else "default")
        )

    def _callback_toggle(self, event, do_name: str) -> None:
        """Drive a line to the opposite of its known state.

        An unknown line is driven *off* first. That is the safe direction for a
        control whose current state nobody knows, and it makes the line's state
        definite from then on.

        Args:
            event: Bokeh ``ButtonClick`` (unused).
            do_name: The line to drive.
        """
        current = self.states.get(do_name)
        target = False if current is None else (not current)
        self.vis.doc.add_next_tick_callback(
            partial(self._apply_toggle, do_name=do_name, on=target)
        )

    async def _apply_toggle(self, do_name: str, on: bool) -> None:
        """Send one toggle and fold the server's readback into the panel."""
        if not self.control.begin():
            return
        self.status_div.text = f"setting {do_name} {'on' if on else 'off'}..."

        # Check and dispatch run without the document lock (a Stop click needs
        # it); the disabled state above flushes in this locked tick first.
        @without_document_lock
        async def send():
            states, locked = None, None
            try:
                states = await set_digital_out(
                    server_key=self.serv_key,
                    host=self.host,
                    port=self.port,
                    do_name=do_name,
                    on=on,
                    ctx=self.control.ctx,
                )
            except ControlLocked as e:
                locked = str(e)
            except Exception:
                LOGGER.error(f"'{self.serv_key}' set {do_name} failed", exc_info=True)
                locked = "set failed"
            self.vis.doc.add_next_tick_callback(
                partial(self._finish_toggle, do_name, states, locked)
            )

        self.vis.doc.add_next_tick_callback(send)

    def _finish_toggle(self, do_name: str, states, locked) -> None:
        """Locked tick after the unlocked send: re-enable and fold in the readback."""
        self.control.end()
        if locked is not None:
            self.status_div.text = f"{do_name}: {locked}"
            return
        if not states:
            # The write may or may not have landed, so the honest state is
            # unknown rather than either settled value.
            self.states[do_name] = None
            self.status_div.text = f"{do_name}: set failed, state unknown"
        else:
            self.states.update({k: v for k, v in states.items() if k in self.states})
            self.status_div.text = f"{do_name}: {state_label(self.states[do_name])}"
        self._restyle(do_name)

    def _callback_read(self, event) -> None:
        """Re-read every line on demand.

        Args:
            event: Bokeh ``ButtonClick`` (unused).
        """
        self.status_div.text = "reading current state..."
        self.vis.doc.add_next_tick_callback(self._refresh_states)

    async def _refresh_states(self) -> None:
        """Read every line once and restyle the whole bank."""
        if not self.items:
            self.status_div.text = ""
            return
        states = await read_digital_outs(
            server_key=self.serv_key, host=self.host, port=self.port
        )
        if not states:
            self.status_div.text = (
                "could not read current state; controls show unknown until used"
            )
            return
        self.states.update({k: v for k, v in states.items() if k in self.states})
        for do_name in self.states:
            self._restyle(do_name)
        unknown = [n for n, s in self.states.items() if s is None]
        self.status_div.text = (
            f"read {len(self.states) - len(unknown)} of {len(self.states)} lines"
            + (f"; unknown: {', '.join(unknown)}" if unknown else "")
        )
