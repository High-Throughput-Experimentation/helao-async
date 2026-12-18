# helao/ui/reflex/plate_photo.py
"""The wafer-photo underlay for the Reflex plate maps: state and controls.

:class:`PlatePhotoState` is a Reflex **mixin**, and that is load-bearing (see
``state.py``): vars declared on a concrete ``rx.State`` are shared by every
subclass. ``CompositionState`` mixes it in directly, and the ``SpectraPageState``
mixin takes it as ``SpectraPageState(PlatePhotoState, rx.State, mixin=True)``, as
``LiveVisState`` inherits ``VisPanelState``, so ``UvvisState``, ``XrdsState`` and
``XafsState`` each still own their copy. Never mix it into a concrete base.

A page supplies ``_redraw_photo``, its own map-redraw path:
``CompositionState`` and ``SpectraPageState`` each override it. The default
here raises, so a page that forgets fails on first use rather than drawing
nothing.
"""

from __future__ import annotations

import asyncio

import reflex as rx

from helao.helpers import helao_logging as logging
from helao.ui.reflex import plots
from helao.ui.shared import plate_photo, platemap
from helao.ui.shared.palette import reflex_muted_text_class

LOGGER = logging.make_logger(__file__) if logging.LOGGER is None else logging.LOGGER

#: The dropdown entry that draws no photo, and the default.
PHOTO_OFF = "off"

#: The note when a plate has no wafer-photo note.
NO_PHOTOS_NOTE = "no wafer photo notes on this plate"


def _plate_api():
    """The configured plate API, or ``None``.

    Imported here, not at module scope: ``composition`` imports this module for
    the mixin, so a top-level import would be circular.
    """
    from helao.ui.reflex.composition import world_config

    return platemap.plate_api_for_config(world_config())


def list_photos(plate_id: int) -> tuple[list, str]:
    """``(photos, note)`` for *plate_id*: its wafer-photo underlays, or none
    and why. Never raises.

    Blocking (a plate-API lookup), so pages call it through
    ``asyncio.to_thread``.
    """
    plate_api = _plate_api()
    if plate_api is None:
        return [], "no plate API is configured, so there is no wafer photo to show"
    if getattr(plate_api, "loader", None) is None:
        return [], (
            "wafer photos need credentials; set HELAO_CREDENTIALS to a "
            "readable environment file"
        )
    try:
        photos = plate_photo.underlays_for(plate_api, plate_id)
    except Exception as exc:
        LOGGER.warning(f"could not list plate {plate_id}'s wafer photos: {exc}")
        return [], f"plate {plate_id}'s wafer photos could not be listed: {exc}"
    if not photos:
        return [], NO_PHOTOS_NOTE
    return photos, ""


def fetch_underlay(chosen):
    """``(underlay, note)`` for the chosen ``Underlay``. Never raises.

    ``((rgba, extent), "")`` on success, ``(None, why)`` when the fetch or decode
    fails, ``(None, None)`` with no photo chosen (a ``None`` note means leave the
    note alone). Blocking on a cache miss (an S3 GET and a PIL decode), so pages
    call it through ``asyncio.to_thread``.
    """
    if chosen is None:
        return None, None
    try:
        rgba = plate_photo.load_image(_plate_api(), chosen)
    except Exception as exc:
        LOGGER.warning(f"could not read wafer photo {chosen.image_s3_uri}: {exc}")
        return None, f"wafer photo '{chosen.label}' could not be read: {exc}"
    return (rgba, chosen.extent), ""


class PlatePhotoState(rx.State, mixin=True):
    """Which wafer photo, if any, the plate map draws underneath."""

    #: Dropdown labels, ``"off"`` first.
    photo_options: list[str] = [PHOTO_OFF]
    photo_choice: str = PHOTO_OFF
    photo_opacity: float = plots.UNDERLAY_OPACITY
    #: Why there is no photo, or why the chosen one is not drawn.
    photo_note: str = ""

    #: Backend only: the plate's ``Underlay`` records, in dropdown order.
    _photos: list = []

    async def _redraw_photo(self) -> None:
        """Redraw the map; each page supplies its own."""
        raise NotImplementedError(
            f"{type(self).__name__} mixes in PlatePhotoState but defines no "
            f"_redraw_photo"
        )

    def _load_photos(self, plate_id: int, found: tuple | None = None) -> None:
        """Show *plate_id*'s wafer photos. Never raises.

        Pages fetch with :func:`list_photos` in a worker thread before taking
        their state lock and pass the result as *found*; without it the
        (blocking) lookup runs here.
        """
        photos, note = list_photos(plate_id) if found is None else found
        self.photo_choice = PHOTO_OFF
        self.photo_note = note
        self._photos = photos
        self.photo_options = [PHOTO_OFF] + [u.label for u in photos]

    def _chosen_photo(self):
        """The chosen ``Underlay``, or ``None`` with the photo off or stale."""
        if self.photo_choice == PHOTO_OFF:
            return None
        chosen = next((u for u in self._photos if u.label == self.photo_choice), None)
        # Unwrapped from Reflex's MutableProxy: it may cross into a thread.
        return getattr(chosen, "__wrapped__", chosen)

    def _underlay_arg(self):
        """``(rgba, extent)`` for the chosen photo if already fetched, or ``None``.

        Never fetches: this runs inside a draw on the event loop. The photo
        handlers fetch first (``_prefetch_photo``), so a miss means the image
        cache dropped it since (a redraw that can prefetch does so first); the map is drawn without it and the note says so.
        """
        chosen = self._chosen_photo()
        if chosen is None:
            return None
        rgba = plate_photo.cached_image(_plate_api(), chosen)
        if rgba is None:
            if not self.photo_note:
                self.photo_note = (
                    f"wafer photo '{chosen.label}' is not loaded; "
                    f"switch the photo off and back on to draw it"
                )
            return None
        self.photo_note = ""
        return rgba, chosen.extent

    async def _prefetch_photo(self) -> None:
        """Fetch the chosen photo into the image cache in a worker thread.

        Foreground handlers only (Reflex holds the state lock across the await).
        A failed read puts its reason in ``photo_note``.
        """
        chosen = self._chosen_photo()
        if chosen is None:
            return
        _underlay, note = await asyncio.to_thread(fetch_underlay, chosen)
        if note:
            self.photo_note = note

    @rx.event
    async def set_photo_choice(self, value: str):
        """Draw the chosen photo (or none) under the map.

        Async so the photo's S3 read and decode run in a worker thread
        (off-loop IO spec 9); foreground, so the redraw sees this choice.
        """
        self.photo_choice = value if value in self.photo_options else PHOTO_OFF
        if self._photos:
            # Clears a previous photo's read error; "no notes" and "no API"
            # notes only occur with nothing to choose, so they stay.
            self.photo_note = ""
        await self._prefetch_photo()
        await self._redraw_photo()

    @rx.event
    async def set_photo_opacity(self, value: list[float]):
        """Bound to the slider's ``on_value_commit``, so a drag redraws once."""
        opacity = float(value[0]) if value else plots.UNDERLAY_OPACITY
        self.photo_opacity = min(max(opacity, 0.0), 1.0)
        if self.photo_choice != PHOTO_OFF:
            await self._prefetch_photo()
            await self._redraw_photo()


def photo_controls(S):
    """The photo dropdown, its opacity slider and the photo note, in one row.

    Args:
        S: A concrete page state class that mixes in :class:`PlatePhotoState`.
    """
    return rx.hstack(
        photo_select(S),
        photo_adjust(S),
        spacing="3",
        align="center",
        flex_wrap="wrap",
    )


def photo_select(S):
    """The photo dropdown alone, for a page that lays the controls out apart."""
    return rx.hstack(
        rx.text("photo", size="1", class_name=reflex_muted_text_class()),
        rx.select(
            S.photo_options,
            value=S.photo_choice,
            on_change=S.set_photo_choice,
            width="26em",
        ),
        spacing="3",
        align="center",
    )


def photo_adjust(S):
    """The opacity slider and the photo note, without the dropdown."""
    return rx.hstack(
        rx.text("opacity", size="1", class_name=reflex_muted_text_class()),
        # Commit, not change: each value republishes the whole photo.
        rx.slider(
            default_value=[S.photo_opacity],
            min=0.0,
            max=1.0,
            step=0.05,
            on_value_commit=S.set_photo_opacity,
            width="8em",
        ),
        rx.cond(
            S.photo_note != "",
            rx.text(S.photo_note, size="1", class_name=reflex_muted_text_class()),
        ),
        spacing="3",
        align="center",
        flex_wrap="wrap",
    )
