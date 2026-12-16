"""Per-document control lock for the Bokeh control panels.

Spec: docs/superpowers/specs/2026-12-16-control-lock-design.md. Mirrors
``ControlState`` in ``helao.ui.reflex.control``. One :class:`ControlSession` per
Bokeh document, shared by every panel mounted on it: one holder
(``"bokeh:" + session id``), one "Take control" toggle, one status line. Stop is
never registered here, so it is never gated or disabled.

The session store blocks on a file lock, so it only ever runs in a thread. The
station probe is awaited, one at a time, from a periodic callback.

Bokeh holds the document lock across every await of an async callback, and a
browser event (Stop included) needs that lock. So every callback that awaits a
store call, a probe or a dispatch is ``without_document_lock``; it must not touch
the document, and hands its result to a locked next-tick callback instead.
"""

from __future__ import annotations

import asyncio
import html
import ipaddress
import threading
import time
import uuid
from functools import partial

from bokeh.document import without_document_lock
from bokeh.layouts import row
from bokeh.models import Div, Toggle

from helao.helpers import helao_logging as logging
from helao.helpers.tls import tls_enabled
from helao.ui.bokeh.theme import semantic_button_stylesheet
from helao.ui.shared.control_lock import (
    ControlContext,
    Holder,
    SessionStore,
    evaluate,
    probe_station,
    register_store,
    session_path,
)
from helao.ui.shared.palette import BODY_TEXT
from helao.ui.shared.peer_identity import (
    HUB_CN,
    holder_label,
    is_station_console,
    peer_cn_from_cert,
)

LOGGER = logging.make_logger(__file__) if logging.LOGGER is None else logging.LOGGER

#: Idle refresh period, ms.
REFRESH_MS = 5000

_FREE_LINE = "Take control to send commands"


def _peer_cn(doc) -> str | None:
    """Client-cert CN of this session's browser; None without TLS or a cert."""
    try:
        if not tls_enabled():  # without TLS every page is remote
            return None
        sock = doc.session_context.request.connection.stream.socket
        return peer_cn_from_cert(sock.getpeercert())
    except Exception:
        return None


class ControlSession:
    """Lock state, toggle and status line of one Bokeh document."""

    @classmethod
    def for_doc(cls, vis) -> "ControlSession":
        """The document's session; the first panel to mount creates it."""
        s = getattr(vis.doc, "_helao_control_session", None)
        if s is None:
            s = vis.doc._helao_control_session = cls(vis)
        return s

    def __init__(self, vis):
        self.doc = doc = vis.doc
        host = str((getattr(vis, "server_cfg", None) or {}).get("host") or "")
        station = host.split(".")[0].lower()  # console CN is "<short host>-console"
        try:
            ipaddress.ip_address(host)
            LOGGER.warning(
                f"control page: UI host {host} is an IP address, so the station "
                "console cannot be recognised and every page counts as remote; "
                "use a hostname"
            )
        except ValueError:
            pass
        cn = _peer_cn(doc)
        sid = getattr(doc.session_context, "id", None) or uuid.uuid4().hex
        holder = Holder(
            "bokeh:" + sid,
            "station" if is_station_console(cn, station) else "remote",
            holder_label(cn, station, HUB_CN),
        )
        store = SessionStore(session_path(vis.world_cfg))
        register_store(store)
        self.ctx = ControlContext(vis.world_cfg, store, holder)
        LOGGER.info(f"control session file: {session_path(vis.world_cfg)}")

        self.holding = False
        self.lock_line = ""
        self.session_line = ""
        self.last_notice = ""  # why this document lost control; kept until it retakes
        self.checking = False  # a command's lock check is in flight
        self._busy = False  # a refresh is in flight
        self._pending = False
        self._seq = 0  # bumped by take/release; an older refresh is dropped
        self._quiet = False
        self._wanted = False  # the toggle position the unlocked take/release acts on
        self.take_msg = ""  # why the last take/release failed
        self._gated: list[tuple] = []  # (widget, usable)
        self._release_thread: threading.Thread | None = None

        self.toggle = Toggle(
            label="Take control",
            active=False,
            button_type="primary",
            width=150,
            align="center",
            stylesheets=[semantic_button_stylesheet()],
        )
        self.toggle.on_change("active", self._on_toggle)
        self.div = Div(
            text=html.escape("Locked: reading station state"),
            sizing_mode="stretch_width",
            height=15,
            align="center",  # midpoint level with the toggle's
            styles={"color": BODY_TEXT},
        )
        doc.add_root(row(self.toggle, self.div, sizing_mode="stretch_width"))
        self._periodic = doc.add_periodic_callback(self.refresh, REFRESH_MS)
        doc.add_next_tick_callback(self.refresh_now)
        doc.on_session_destroyed(self._destroyed)

    # -- command gating -----------------------------------------------------
    @property
    def can_command(self) -> bool:
        return self.holding and not self.lock_line and not self.checking

    def register(self, widget, usable: bool = True) -> None:
        """Disable ``widget`` unless commands are allowed (and ``usable``)."""
        self._gated.append((widget, usable))
        widget.disabled = True

    def begin(self) -> bool:
        """Mark a command in flight; False if one already is."""
        if self.checking:
            return False
        self.checking = True
        self._render()
        return True

    def end(self) -> None:
        self.checking = False
        self._render()

    def _render(self) -> None:
        ok = self.can_command
        for widget, usable in self._gated:
            widget.disabled = not (usable and ok)
        self._quiet = True
        try:
            self.toggle.active = self.holding
            self.toggle.label = "Release control" if self.holding else "Take control"
            self.toggle.button_type = "warning" if self.holding else "primary"
        finally:
            self._quiet = False
        parts = dict.fromkeys(
            p for p in (self.lock_line, self.session_line, self.take_msg) if p
        )
        self.div.text = html.escape(" | ".join(parts))

    # -- take / release -----------------------------------------------------
    def _on_toggle(self, attr, old, new) -> None:
        if not self._quiet:
            self._wanted = bool(new)
            self.doc.add_next_tick_callback(self._set_control)

    @without_document_lock
    async def _set_control(self) -> None:
        """Take or release in a thread, unlocked; the result is applied in a tick."""
        ctx, on = self.ctx, self._wanted
        self._seq += 1  # a refresh already running must not overwrite this
        holding, msg = False, ""
        try:
            if on:
                holding, msg = await asyncio.to_thread(ctx.store.take, ctx.holder)
            else:
                await asyncio.to_thread(ctx.store.release, ctx.holder.id)
        except Exception:
            holding, msg = False, "Locked: cannot read control session"
        self._seq += 1
        self.doc.add_next_tick_callback(partial(self._after_set, holding, msg))
        await self._refresh(force=True)

    def _after_set(self, holding: bool, msg: str) -> None:
        self.holding = holding
        self.take_msg = msg
        if holding:
            self.last_notice = ""
        self._render()

    def _destroyed(self, session_context) -> None:
        """Release only this holder; the store blocks, so not on the loop."""
        self._release_thread = threading.Thread(
            target=self.ctx.store.release, args=(self.ctx.holder.id,), daemon=True
        )
        self._release_thread.start()
        try:
            self.doc.remove_periodic_callback(self._periodic)
        except Exception:
            pass

    # -- refresh ------------------------------------------------------------
    @without_document_lock
    async def refresh(self) -> None:
        """Periodic idle refresh (unlocked)."""
        await self._refresh()

    @without_document_lock
    async def refresh_now(self) -> None:
        await self._refresh(force=True)

    async def _refresh(self, force: bool = False) -> None:
        """Re-read lock and session state. Never touches the document: the result
        goes to :meth:`_apply`. At most one in flight; fails closed."""
        if self._busy:
            self._pending = self._pending or force
            return
        self._busy = True
        seq = self._seq
        ctx = self.ctx
        cur = None
        holding, lock_line, session_line, notice = False, "", "", ""
        try:
            cur = await asyncio.to_thread(ctx.store.current)
            holding = bool(cur) and cur["holder_id"] == ctx.holder.id
            if cur and not holding:
                since = time.strftime("%H:%M", time.localtime(cur["taken_at"]))
                session_line = f"Controlled by {cur['label']} since {since}"
            elif not cur:
                notice = await asyncio.to_thread(ctx.store.notice, ctx.holder.id)
            status = evaluate(await probe_station(ctx.world_cfg), None)
            lock_line = status.line
            if status.orch_busy and cur:
                # Release the holder this refresh saw, from any document.
                await asyncio.to_thread(
                    ctx.store.release, cur["holder_id"], "Released: orchestrator started"
                )
                if holding:
                    notice = "Released: orchestrator started"
                holding, cur, session_line = False, None, ""
        except asyncio.CancelledError:
            # No half-computed result: a holding=True with no lock line would unlock.
            holding, lock_line, session_line, notice = (
                False, "Locked: reading station state", "", ""
            )
            raise
        except Exception:
            holding, lock_line = False, "Locked: cannot read station state"
        finally:
            self._busy = False
            rerun, self._pending = self._pending, False
            self.doc.add_next_tick_callback(
                partial(self._apply, seq, holding, lock_line, session_line, notice, bool(cur))
            )
        if rerun:
            await self._refresh(force=True)

    def _apply(self, seq, holding, lock_line, session_line, notice, has_holder) -> None:
        if self._seq != seq:  # a take/release since then wins
            return
        self.holding = holding
        self.lock_line = lock_line
        if holding:
            self.last_notice = ""
            self.take_msg = ""
        elif notice:
            self.last_notice = notice
        free = _FREE_LINE if not has_holder else ""
        self.session_line = "" if holding else session_line or self.last_notice or free
        self._render()
