# helao/ui/reflex/composition.py
"""The `/composition` page: XRF analyses across one plate.

An operator enters a plate id; the page loads every XRF process the metadata
API has for that plate, groups them by ``run_use`` and by sequence, and plots a
chosen transition and unit as a platemap scatter and a ternary diagram.
Clicking a point shows that sample's full analysis output and its spectrum.

Three rules this stack has already paid for, restated because each fails at a
different moment:

* ``plots.chart`` is bound **once**, in :func:`build_page`. The facade functions
  are called from event handlers and their payloads assigned into state. A
  facade call in the body paints once and never updates.
* There is **no polling loop**. ``on_unmount`` does not fire on tab close, so a
  server-side ``while True`` outlives the browser. This page has no cadence:
  every render follows a button press or a click.
* Every ``rx.foreach`` var carries an element annotation. A bare ``list`` fails
  the *frontend build* with ``ForeachVarError``, not at import.
"""

from __future__ import annotations

import asyncio
import math
import threading
from dataclasses import dataclass
from typing import Optional

import reflex as rx

from helao.helpers import helao_logging as logging
from helao.ui.reflex import plots
from helao.ui.reflex.plate_photo import (
    PlatePhotoState,
    list_photos,
    photo_adjust,
    photo_select,
)
from helao.ui.shared import platemap
from helao.ui.shared.composition import api, grouping, interp, model
from helao.ui.shared.composition import ternary as _ternary
from helao.ui.shared.palette import (
    PLATEMAP_COLORMAP,
    TOTALS_COLORMAP,
    reflex_muted_text_class,
    reflex_table_class,
    REFLEX_ERROR_TEXT_CLASS,
)
from helao.ui.shared.platemap import _as_number

LOGGER = logging.make_logger(__file__) if logging.LOGGER is None else logging.LOGGER

#: Concurrent quantification fetches. Matches the bound the existing XRFS
#: lookups use against this API.
MAX_CONCURRENT_FETCHES = 30

#: How a missing value reads in the details table.
MISSING = "-"

#: Largest marker size, as a multiple of xy's default.
MAX_POINT_SCALE = 8.0

#: Units the ternary diagram can be coloured by, summed over every transition.
TOTAL_UNITS = ("nanomoles", "nanomoles_per_cm2")

#: The ternary colour option that leaves the points one colour.
NO_COLOR = "none"

#: Height of the spectrum chart. It has the full page width to itself since
#: the info panel moved into the chart row.
SPECTRUM_HEIGHT = 560

#: Height of the plate map and ternary diagram, both square. 520 is about the
#: least that keeps them out of xy's compact layout (see `plots.square_width`).
CHART_HEIGHT = 520

_SETTINGS: dict = {}
_SETTINGS_LOCK = threading.Lock()


def configure(world_cfg: dict, server_key: str) -> None:
    """Record the config this page resolves its plate API from.

    Called from ``build_app``, as ``configure_operator`` and
    ``configure_control`` already are.
    """
    with _SETTINGS_LOCK:
        _SETTINGS.update({"world_cfg": world_cfg or {}, "server_key": server_key})


def world_config() -> dict:
    """The config recorded by :func:`configure`."""
    with _SETTINGS_LOCK:
        return _SETTINGS.get("world_cfg") or {}


def parse_plate_id(raw: str) -> Optional[int]:
    """The entered plate id, or ``None`` when it is not one."""
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class Loaded:
    """What one Retrieve produced."""

    records: list
    failures: int


async def load_records(plate_id: int) -> Loaded:
    """Every XRF record for *plate_id*, with its analysis values folded in.

    The quantification fetches fan out under a semaphore and collect
    exceptions: one unreadable HLO out of several hundred must be counted and
    reported, not allowed to abort the load.
    """
    client = await api.aget_client()
    items = await api.search_processes(client, plate_id)
    uuids = sorted({str(item.get("sequence_uuid") or "") for item in items})
    sequences = await api.fetch_sequences(client, uuids)
    records = [
        record
        for record in (model.record_from_process(item, sequences) for item in items)
        if record is not None
    ]
    semaphore = asyncio.Semaphore(MAX_CONCURRENT_FETCHES)

    async def _one(record):
        async with semaphore:
            return await api.fetch_quant(
                client, record.quant_action_uuid, record.quant_file_name
            )

    payloads = await asyncio.gather(
        *(_one(record) for record in records), return_exceptions=True
    )
    loaded = []
    failures = 0
    for record, payload in zip(records, payloads):
        if isinstance(payload, BaseException):
            failures += 1
            LOGGER.warning(
                f"composition could not read {record.quant_file_name} "
                f"for action {record.quant_action_uuid}: {payload}"
            )
            continue
        record = model.with_values(record, payload)
        if record.sample_no is None:
            # Neither the PROCESS item nor its quantification names a sample,
            # so there is no platemap position to plot it at.
            failures += 1
            LOGGER.warning(
                f"composition found no sample number for process "
                f"{record.process_uuid}"
            )
            continue
        loaded.append(record)
    return Loaded(records=loaded, failures=failures)


def platemap_for(plate_id: int) -> tuple:
    """``(rows, note)`` for *plate_id*, from the configured plate API.

    The note distinguishes three causes, because the operator's next move
    differs in each: no plate API is declared in this config, credentials are
    unavailable, or this particular plate would not load.
    """
    plate_api = platemap.plate_api_for_config(world_config())
    if plate_api is None:
        return [], "no plate API is configured, so there is no platemap to plot against"
    if not plate_api.has_access:
        return (
            [],
            "the platemap needs credentials; set HELAO_CREDENTIALS to a readable "
            "environment file",
        )
    try:
        pmdata = plate_api.get_platemap_plateid(plate_id)
    except Exception as exc:
        LOGGER.warning(f"composition could not load plate {plate_id}: {exc}")
        return [], f"plate {plate_id}'s platemap could not be read: {exc}"
    rows = platemap.platemap_rows(pmdata)
    if not rows:
        return [], f"plate {plate_id} has no platemap rows with usable coordinates"
    return rows, ""


def series_for(records, transition: str, unit: str) -> list:
    """One value per record, ``None`` where the record has no such measurement.

    The slot is kept rather than dropped because the caller indexes this
    against a parallel array of records.
    """
    out = []
    for record in records or []:
        out.append((record.values.get(transition) or {}).get(unit))
    return out


def map_arrays(records, pm_rows, transition: str, unit: str) -> tuple:
    """``(xs, ys, values, kept_records)`` for the plate-map scatter.

    Joined on the platemap's own ``sample_no``. A record with no platemap row,
    or whose selected value is ``None``, is dropped from all four outputs
    together -- ``None`` is an uncalibrated transition, and plotting it as
    ``0.0`` would read as a measurement.
    """
    by_sample = {row["sample_no"]: row for row in pm_rows or []}
    xs, ys, values, kept = [], [], [], []
    for record in records or []:
        row = by_sample.get(record.sample_no)
        if row is None:
            continue
        value = (record.values.get(transition) or {}).get(unit)
        if value is None:
            continue
        xs.append(row["x"])
        ys.append(row["y"])
        values.append(value)
        kept.append(record)
    return xs, ys, values, kept


def detail_rows(record) -> list:
    """The selected sample's whole analysis output, as table rows.

    First row is the header. Every transition is listed against every unit any
    transition carries, so a missing measurement shows as a gap rather than
    shifting the columns.
    """
    if record is None:
        return []
    units = sorted({unit for per_unit in record.values.values() for unit in per_unit})
    rows = [["transition"] + units]
    for transition in sorted(record.values):
        per_unit = record.values[transition]
        cells = []
        for unit in units:
            value = per_unit.get(unit)
            cells.append(MISSING if value is None else f"{value:g}")
        rows.append([transition] + cells)
    return rows


def ternary_fractions(record, vertices, unit: str) -> str:
    """The sample's normalized ternary fractions, as one line of text.

    The fractions are what the ternary diagram plots, so the click panel
    stands in for a tooltip xy cannot show. Empty when a vertex is unset or
    the sample lacks a finite, non-negative value for one, since such a point
    is not on the diagram.
    """
    if record is None or not all(vertices):
        return ""
    values = [(record.values.get(vertex) or {}).get(unit) for vertex in vertices]
    if any(
        not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 for v in values
    ):
        return ""
    total = sum(values)
    if total <= 0:
        return ""
    parts = "   ".join(
        f"{vertex} {value / total:.3f}" for vertex, value in zip(vertices, values)
    )
    return f"ternary fractions ({unit}):   {parts}"


def total_label(unit: str) -> str:
    """The ternary colour dropdown's entry for *unit*."""
    return f"total {unit}"


def total_for(record, unit: str) -> Optional[float]:
    """*unit* summed over every transition of *record*, or ``None``.

    ``None`` when no transition carries a finite value in *unit*: a sum over
    nothing is not zero, and colouring it as zero would read as a measurement.
    """
    values = [
        v
        for per_unit in record.values.values()
        if isinstance(v := per_unit.get(unit), (int, float)) and math.isfinite(v)
    ]
    return sum(values) if values else None


def _kept_or_first(choice: str, options: list) -> str:
    """*choice* if *options* still offers it, else the first option."""
    if choice in options:
        return choice
    return options[0] if options else ""


def _vertices(current, options: list) -> tuple:
    """Three ternary vertices: the current ones still offered, gaps refilled.

    Refilled from *options* in order, skipping names already in use, so the
    three stay distinct whenever there are three to choose from.
    """
    kept = [name if name in options else "" for name in current]
    spare = [name for name in options if name not in kept]
    return tuple(name or (spare.pop(0) if spare else "") for name in kept)


def _finite(value) -> bool:
    return isinstance(value, (int, float)) and math.isfinite(value)


def elements_with_fractions(records) -> list:
    """Distinct elements with a finite ``atomic_fraction`` in *records*.

    The element is a transition's part before the ``.`` (``Co`` of ``Co.K``),
    so two lines of one element count once.
    """
    return sorted(
        {
            transition.split(".")[0]
            for record in records or []
            for transition, per_unit in record.values.items()
            if _finite(per_unit.get("atomic_fraction"))
        }
    )


def composition_mode(records) -> str:
    """Which chart stands in the ternary slot for *records*.

    ``ternary`` needs three elements; two get a ``binary`` scatter, one a
    ``histogram`` of totals. None at all keeps ``ternary``, whose own message
    then says what is missing.
    """
    count = len(elements_with_fractions(records))
    return {1: "histogram", 2: "binary"}.get(count, "ternary")


def nearest_record(records, xs, ys, x: float, y: float, scale=(1.0, 1.0)):
    """The record nearest ``(x, y)`` in the plotted plane, or ``None``.

    *scale* divides each axis before measuring. The binary scatter plots a
    0-1 fraction against nanomoles, and unscaled distance there is decided by
    the y axis alone.

    The chart reports a **coordinate**, never a row id: ``xy_component`` wires
    only ``on_select``, whose payload carries ``x`` and ``y``. Matching happens
    in the plane the click is in, which on the ternary diagram is the
    transformed plane -- searching the barycentric triples would find a
    different point wherever the triangle is anisotropic on screen.
    """
    if not records or not xs:
        return None
    sx, sy = scale
    index = min(
        range(len(xs)),
        key=lambda i: ((xs[i] - x) / sx) ** 2 + ((ys[i] - y) / sy) ** 2,
    )
    return records[index] if index < len(records) else None


class CompositionState(PlatePhotoState, rx.State):
    """Everything the composition page holds."""

    plate_id: str = ""
    status: str = ""
    error: str = ""
    platemap_note: str = ""

    run_use_choice: str = grouping.ALL
    sequence_choice: str = grouping.ALL
    transition_choice: str = ""
    unit_choice: str = ""
    vertex_a: str = ""
    vertex_b: str = ""
    vertex_c: str = ""
    tern_color_choice: str = NO_COLOR
    #: What the ternary slot shows; see `composition_mode`.
    tern_mode: str = "ternary"
    interpolate: bool = False
    #: Marker size as a multiple of xy's default, from the slider.
    point_scale: float = 1.0
    overlay_spectra: bool = False

    run_use_options: list[str] = []
    sequence_options: list[str] = []
    transition_options: list[str] = []
    unit_options: list[str] = []
    tern_color_options: list[str] = [NO_COLOR]

    selected_label: str = ""
    ternary_label: str = ""
    detail_rows: list[list[str]] = []

    map_spec: dict = {}
    map_url: str = ""
    map_layout: str = ""
    tern_spec: dict = {}
    tern_url: str = ""
    tern_layout: str = ""
    spec_spec: dict = {}
    spec_url: str = ""
    spec_layout: str = ""

    version: int = 0

    #: Backend vars: the browser needs the rendered points, not the records.
    _records: list = []
    _pm_rows: list = []
    _plotted: list = []
    _plotted_xs: list = []
    _plotted_ys: list = []
    #: Same as the three above, but for the ternary diagram -- kept separate
    #: because `plot()` draws both charts, and one selection array would be
    #: clobbered by the other's coordinates.
    _tern_plotted: list = []
    _tern_plotted_xs: list = []
    _tern_plotted_ys: list = []
    _tern_scale: tuple = (1.0, 1.0)
    #: Spectra on the spectrum chart, oldest first: ``{"key": process_uuid,
    #: "label", "x", "y"}``. One entry unless ``overlay_spectra`` is on.
    _spectra: list = []

    def panel_key(self) -> str:
        """Session-scoped buffer-store key.

        The store holds one frame per key while ``version`` is per-session
        state, so a shared key would 404 two tabs into frozen charts.
        """
        return f"composition-{self.router.session.client_token}"

    @rx.event
    def set_plate_id(self, value: str):
        self.plate_id = value

    @rx.event
    def set_run_use(self, value: str):
        self.run_use_choice = value
        self._refresh_options()

    @rx.event
    def set_sequence(self, value: str):
        self.sequence_choice = value
        self._refresh_options()

    def _refresh_options(self) -> None:
        """Narrow each dropdown to what the selections above it leave.

        run_use scopes the sequences; run_use and sequence together scope the
        transitions and units. A choice the new scope no longer offers falls
        back to the first option (``All`` for sequence) rather than lingering
        as a selection that matches nothing.
        """
        by_run_use = grouping.filter_records(
            self._records, run_use=self.run_use_choice, sequence=grouping.ALL
        )
        self.sequence_options = grouping.sequence_options(by_run_use)
        if self.sequence_choice not in self.sequence_options:
            self.sequence_choice = grouping.ALL
        scoped = grouping.filter_records(
            by_run_use, run_use=grouping.ALL, sequence=self.sequence_choice
        )
        self.transition_options = model.transition_names(scoped)
        self.unit_options = model.unit_names(scoped)
        self.transition_choice = _kept_or_first(
            self.transition_choice, self.transition_options
        )
        self.unit_choice = _kept_or_first(self.unit_choice, self.unit_options)
        vertices = _vertices(
            (self.vertex_a, self.vertex_b, self.vertex_c), self.transition_options
        )
        self.vertex_a, self.vertex_b, self.vertex_c = vertices
        totals = [total_label(u) for u in TOTAL_UNITS if u in self.unit_options]
        self.tern_color_options = [NO_COLOR] + totals
        if self.tern_color_choice not in self.tern_color_options:
            self.tern_color_choice = totals[0] if totals else NO_COLOR

    @rx.event
    def set_transition(self, value: str):
        self.transition_choice = value

    @rx.event
    def set_unit(self, value: str):
        self.unit_choice = value

    @rx.event
    def set_vertex_a(self, value: str):
        self.vertex_a = value

    @rx.event
    def set_vertex_b(self, value: str):
        self.vertex_b = value

    @rx.event
    def set_vertex_c(self, value: str):
        self.vertex_c = value

    def _point_size(self) -> float:
        return plots.DEFAULT_POINT_SIZE * self.point_scale

    @rx.event
    async def set_point_scale(self, value: list[float]):
        """Resize markers on the charts already drawn, keeping the selection.

        Not a re-`plot()`: that clears the selected sample and its spectra,
        which a marker-size change has no reason to touch. Async so a photo the
        image cache evicted is refetched off the loop before the redraw.
        """
        scale = float(value[0]) if value else 1.0
        self.point_scale = min(max(scale, 1.0), MAX_POINT_SCALE)
        await self._prefetch_photo()
        self.version += 1
        self._redraw_charts()

    def _redraw_charts(self) -> None:
        """Redraw the charts already on screen from the current selections.

        Used for changes that are not a new plot -- marker size, the set of
        ringed samples -- so the selection and spectra are left alone.
        """
        if not (self.map_url or self.tern_url):
            return
        records = grouping.filter_records(
            self._records,
            run_use=self.run_use_choice,
            sequence=self.sequence_choice,
        )
        self._draw_map(records)
        self._draw_composition(records)

    async def _redraw_photo(self) -> None:
        """PlatePhotoState's hook: a photo or opacity change keeps the selection.

        The photo is already in the image cache (``_prefetch_photo``), so this
        draw stays on the loop and does no network or decode work.
        """
        self.version += 1
        self._redraw_charts()

    def _rings(self, plotted, xs, ys) -> list:
        """``(x, y, series_index)`` for each held spectrum's sample on a chart.

        The index is the spectrum's position in `_spectra`, which is the
        series index `plots.traces` colours it by, so a ring and its spectrum
        share a colour. A sample the chart does not show gets no ring.
        """
        where = {record.process_uuid: i for i, record in enumerate(plotted)}
        return [
            (xs[where[spectrum["key"]]], ys[where[spectrum["key"]]], index)
            for index, spectrum in enumerate(self._spectra)
            if spectrum["key"] in where
        ]

    @rx.event
    def set_tern_color(self, value: str):
        self.tern_color_choice = value

    @rx.event
    def set_overlay_spectra(self, value: bool):
        """Turning overlay off keeps only the most recent spectrum.

        A bool, like ``set_interpolate``, for the same reason.
        """
        self.overlay_spectra = bool(value)
        if not self.overlay_spectra and len(self._spectra) > 1:
            self._spectra = self._spectra[-1:]
            self._draw_spectra()

    def _draw_spectra(self) -> None:
        """Render every held spectrum, each on its own ev axis."""
        self.version += 1
        payload = plots.traces(
            self._spectra,
            x_label="ev",
            y_label="intensity",
            panel_id=f"{self.panel_key()}-spec",
            version=self.version,
        )
        self.spec_spec = payload.spec
        self.spec_url = payload.buffer_url
        self.spec_layout = payload.layout
        # The rings on the scatter charts follow the spectra.
        self._redraw_charts()

    @rx.event
    def set_interpolate(self, value: bool):
        """A checkbox value is a bool, never a string.

        ``bool("False")`` is ``True``, so routing this through the text
        coercion would invert every unchecked box.
        """
        self.interpolate = bool(value)

    @rx.event(background=True)
    async def retrieve(self, _tick: str = ""):
        """Load every XRF record for the entered plate id.

        The default argument is not decoration: a handler bound to a button
        receives a ``PointerEventInfo``, and one bound to anything that supplies
        a value receives that value. Binding a no-argument handler to a button
        raises ``EventHandlerArgTypeMismatchError`` **at render**.
        """
        async with self:
            plate_id = parse_plate_id(self.plate_id)
            self.error = ""
            self.status = ""
            # A new plate must not inherit the previous one's selection or
            # charts: without this, a plate with no platemap left the prior
            # plate's map on screen next to the new plate's ternary, and a
            # click on it resolved to the prior plate's record.
            self._plotted, self._plotted_xs, self._plotted_ys = [], [], []
            self._tern_plotted = []
            self._tern_plotted_xs, self._tern_plotted_ys = [], []
            self.map_spec, self.map_url, self.map_layout = {}, "", ""
            self.tern_spec, self.tern_url, self.tern_layout = {}, "", ""
            self.selected_label = ""
            self.ternary_label = ""
            self.detail_rows = []
            self.spec_spec, self.spec_url, self.spec_layout = {}, "", ""
            self._spectra = []
        if plate_id is None:
            async with self:
                self.error = f"'{self.plate_id}' is not a plate id"
            return
        async with self:
            self.status = f"loading plate {plate_id}..."
        try:
            loaded = await load_records(plate_id)
        except Exception as exc:
            LOGGER.warning(f"composition could not load plate {plate_id}: {exc}")
            async with self:
                self.error = f"plate {plate_id} could not be loaded: {exc}"
                self.status = ""
            return
        rows, note = await asyncio.to_thread(platemap_for, plate_id)
        photos_found = await asyncio.to_thread(list_photos, plate_id)
        async with self:
            self._records = loaded.records
            self._pm_rows = rows
            self.platemap_note = note
            self._load_photos(plate_id, photos_found)
            self.run_use_options = grouping.run_use_options(loaded.records)
            self.run_use_choice = grouping.ALL
            self.sequence_choice = grouping.ALL
            self.transition_choice = self.unit_choice = ""
            self.vertex_a = self.vertex_b = self.vertex_c = ""
            self.tern_color_choice = ""
            self.tern_mode = "ternary"
            self._refresh_options()
            failed = f", {loaded.failures} unreadable" if loaded.failures else ""
            self.status = (
                f"plate {plate_id}: {len(loaded.records)} XRF processes{failed}"
            )

    @rx.event
    async def plot(self, _tick: str = ""):
        """Render the plate map and the ternary diagram from the selections.

        Async: a chosen photo the image cache evicted is refetched off the loop
        first.
        """
        self.error = ""
        await self._prefetch_photo()
        # Cleared unconditionally, before either early return below: a plate
        # with no platemap (``_draw_map`` returns early) or a grouping with no
        # matching records must not leave the previous plot's chart and
        # selectable points on screen -- a click on a stale map used to
        # resolve to a stale record under the new plate's own header.
        self._plotted, self._plotted_xs, self._plotted_ys = [], [], []
        self._tern_plotted = []
        self._tern_plotted_xs, self._tern_plotted_ys = [], []
        self.map_spec, self.map_url, self.map_layout = {}, "", ""
        self.tern_spec, self.tern_url, self.tern_layout = {}, "", ""
        # A view that no longer contains the selected sample must not keep
        # showing its details panel and spectrum: without this, changing the
        # grouping to one that excludes the selected sample left its details
        # table, label and spectrum chart on screen next to the new (empty or
        # different) plot.
        self.selected_label = ""
        self.ternary_label = ""
        self.detail_rows = []
        self.spec_spec, self.spec_url, self.spec_layout = {}, "", ""
        self._spectra = []
        records = grouping.filter_records(
            self._records,
            run_use=self.run_use_choice,
            sequence=self.sequence_choice,
        )
        if not records:
            self.status = "nothing matches this grouping"
            return
        self.version += 1
        self._draw_map(records)
        self._draw_composition(records)

    def _draw_map(self, records) -> None:
        """The plate-map scatter, measured or interpolated."""
        if not self._pm_rows:
            return
        xs, ys, values, kept = map_arrays(
            records, self._pm_rows, self.transition_choice, self.unit_choice
        )
        self._plotted = kept
        self._plotted_xs = list(xs)
        self._plotted_ys = list(ys)
        rings = self._rings(kept, xs, ys)
        plot_xs, plot_ys, plot_values = xs, ys, values
        if self.interpolate:
            target_xs = [row["x"] for row in self._pm_rows]
            target_ys = [row["y"] for row in self._pm_rows]
            surface = interp.rbf_surface(xs, ys, values, target_xs, target_ys)
            if surface.size == 0:
                self.status = (
                    f"fewer than {interp.MIN_POINTS} measured points; "
                    f"showing the measured samples instead"
                )
            else:
                plot_xs, plot_ys, plot_values = target_xs, target_ys, surface.tolist()
        payload = plots.scatter_map(
            plot_xs,
            plot_ys,
            values=plot_values or None,
            x_label="x (mm)",
            y_label="y (mm)",
            value_label=f"{self.transition_choice} {self.unit_choice}",
            square=True,
            colormap=PLATEMAP_COLORMAP,
            colorbar=True,
            panel_id=f"{self.panel_key()}-map",
            version=self.version,
            size=self._point_size(),
            rings=rings,
            underlay=self._underlay_arg(),
            underlay_opacity=self.photo_opacity,
        )
        self.map_spec = payload.spec
        self.map_url = payload.buffer_url
        self.map_layout = payload.layout

    def _total_unit(self) -> Optional[str]:
        """The unit the color/quantity dropdown selects, or ``None``."""
        return next(
            (u for u in TOTAL_UNITS if total_label(u) == self.tern_color_choice), None
        )

    def _draw_composition(self, records) -> None:
        """The ternary slot: ternary, binary scatter or histogram."""
        self._tern_scale = (1.0, 1.0)
        self.tern_mode = composition_mode(records)
        if self.tern_mode == "binary":
            self._draw_binary(records)
        elif self.tern_mode == "histogram":
            self._draw_totals_histogram(records)
        else:
            self._draw_ternary(records)

    def _draw_binary(self, records) -> None:
        """Two elements: vertex A's atomic fraction against the chosen total."""
        unit = self._total_unit()
        if unit is None or not self.vertex_a:
            self.error = "pick a transition and a total to plot two elements"
            return
        kept, xs, ys = [], [], []
        for record in records:
            fraction = (record.values.get(self.vertex_a) or {}).get("atomic_fraction")
            total = total_for(record, unit)
            if _finite(fraction) and total is not None:
                kept.append(record)
                xs.append(float(fraction))
                ys.append(total)
        self._tern_plotted, self._tern_plotted_xs, self._tern_plotted_ys = kept, xs, ys
        rings = self._rings(kept, xs, ys)
        if xs:
            self._tern_scale = (
                (max(xs) - min(xs)) or 1.0,
                (max(ys) - min(ys)) or 1.0,
            )
        # Coloured by the total as well as placed by it, on the ternary's own
        # scale, so a switch between the two modes keeps one colour meaning.
        payload = plots.scatter_map(
            xs,
            ys,
            values=ys,
            x_label=f"{self.vertex_a} atomic_fraction",
            y_label=self.tern_color_choice,
            value_label=self.tern_color_choice,
            colormap=TOTALS_COLORMAP,
            colorbar=True,
            panel_id=f"{self.panel_key()}-tern",
            version=self.version,
            size=self._point_size(),
            rings=rings,
        )
        self.tern_spec = payload.spec
        self.tern_url = payload.buffer_url
        self.tern_layout = payload.layout

    def _draw_totals_histogram(self, records) -> None:
        """One element: the distribution of the chosen total. Not clickable."""
        unit = self._total_unit()
        if unit is None:
            self.error = "pick a total to plot one element"
            return
        self._tern_plotted, self._tern_plotted_xs, self._tern_plotted_ys = [], [], []
        totals = [t for r in records if (t := total_for(r, unit)) is not None]
        payload = plots.histogram(
            {self.tern_color_choice: totals},
            bins=30,
            x_label=self.tern_color_choice,
            panel_id=f"{self.panel_key()}-tern",
            version=self.version,
        )
        self.tern_spec = payload.spec
        self.tern_url = payload.buffer_url
        self.tern_layout = payload.layout

    def _draw_ternary(self, records) -> None:
        """The ternary diagram over the three chosen vertices."""
        vertices = (self.vertex_a, self.vertex_b, self.vertex_c)
        if not all(vertices):
            self.error = "pick three transitions for the ternary vertices"
            return
        unit = self.unit_choice
        components = [
            [
                value if value is not None else float("nan")
                for value in series_for(records, vertex, unit)
            ]
            for vertex in vertices
        ]
        color_unit = self._total_unit()
        totals = None
        if color_unit is not None:
            totals = [total_for(record, color_unit) for record in records]
            # A sample with no total cannot be coloured, so it leaves the
            # diagram -- through the components, so the `keep` mask below and
            # the one `plots.ternary` computes agree on which points remain.
            for index, total in enumerate(totals):
                if total is None:
                    for component in components:
                        component[index] = float("nan")
        # Same projection `plots.ternary` computes internally -- recomputed
        # here (not read back from the payload, which carries none of this)
        # so a click can be matched against the plane it lands in. `keep` is
        # a mask over `records`, so the two stay index-aligned.
        xs, ys, keep = _ternary.barycentric_to_cartesian(*components)
        self._tern_plotted = [record for record, kept in zip(records, keep) if kept]
        self._tern_plotted_xs = list(xs)
        self._tern_plotted_ys = list(ys)
        rings = self._rings(self._tern_plotted, list(xs), list(ys))
        payload = plots.ternary(
            components[0],
            components[1],
            components[2],
            labels=vertices,
            values=(
                [t if t is not None else float("nan") for t in totals]
                if totals is not None
                else None
            ),
            value_label=self.tern_color_choice if totals is not None else "",
            colormap=TOTALS_COLORMAP,
            panel_id=f"{self.panel_key()}-tern",
            version=self.version,
            size=self._point_size(),
            rings=rings,
        )
        self.tern_spec = payload.spec
        self.tern_url = payload.buffer_url
        self.tern_layout = payload.layout

    @rx.event(background=True)
    async def on_map_select(self, payload: dict):
        """Snap to the measured sample nearest a click on the plate map.

        On the interpolated surface a click may land where nothing was
        measured; it resolves to the nearest measured sample and the details
        panel names which, so an interpolated value is never shown as a
        measurement.
        """
        x = _as_number((payload or {}).get("x"))
        y = _as_number((payload or {}).get("y"))
        if x is None or y is None:
            return
        async with self:
            record = nearest_record(
                self._plotted, self._plotted_xs, self._plotted_ys, x, y
            )
        await self._select(record)

    @rx.event(background=True)
    async def on_tern_select(self, payload: dict):
        """Snap to the sample nearest a click on the ternary diagram.

        Matched against `_tern_plotted_xs`/`_ys`, the transformed plane
        `_draw_ternary` stored -- the plane the click reports, and the plane
        that plane's own triangle may be anisotropic in.
        """
        x = _as_number((payload or {}).get("x"))
        y = _as_number((payload or {}).get("y"))
        if x is None or y is None:
            return
        async with self:
            record = nearest_record(
                self._tern_plotted,
                self._tern_plotted_xs,
                self._tern_plotted_ys,
                x,
                y,
                self._tern_scale,
            )
        await self._select(record)

    async def _select(self, record) -> None:
        """Fill the details panel and load the spectrum for *record*."""
        if record is None:
            return
        async with self:
            self.error = ""
            self.selected_label = (
                f"{record.global_label}   sample {record.sample_no}   "
                f"{record.run_use or '(no run_use)'}"
            )
            self.detail_rows = detail_rows(record)
            self.ternary_label = (
                ternary_fractions(
                    record,
                    (self.vertex_a, self.vertex_b, self.vertex_c),
                    self.unit_choice,
                )
                if self.tern_mode == "ternary"
                else ""
            )
        if not record.spectrum_action_uuid or not record.spectrum_file_name:
            async with self:
                self.error = "this process recorded no spectrum file"
            return
        try:
            series = await api.fetch_spectrum(
                (await api.aget_client()),
                record.spectrum_action_uuid,
                record.spectrum_file_name,
            )
        except Exception as exc:
            LOGGER.warning(
                f"composition could not read the spectrum for "
                f"{record.process_uuid}: {exc}"
            )
            async with self:
                self.error = f"the spectrum could not be read: {exc}"
            return
        ev = series.get("ev") or []
        intensity = series.get("intensity") or []
        if not ev or not intensity:
            async with self:
                self.error = "the spectrum file carried no ev/intensity series"
            return
        entry = {
            "key": record.process_uuid,
            "label": f"sample {record.sample_no} {record.run_use or ''}".strip(),
            "x": ev,
            "y": intensity,
        }
        async with self:
            # Re-clicking a sample already overlaid moves it to the end rather
            # than drawing it twice.
            kept = (
                [s for s in self._spectra if s["key"] != entry["key"]]
                if self.overlay_spectra
                else []
            )
            self._spectra = kept + [entry]
            self._draw_spectra()


def _controls():
    """The plate-id field, the four dropdowns and the two buttons."""
    return rx.vstack(
        rx.hstack(
            rx.input(
                placeholder="plate id",
                value=CompositionState.plate_id,
                on_change=CompositionState.set_plate_id,
                width="10em",
            ),
            rx.button("Retrieve", on_click=CompositionState.retrieve("")),
            rx.text(CompositionState.status, size="1"),
            spacing="3",
            align="center",
        ),
        rx.hstack(
            rx.text("run_use", size="1", class_name=reflex_muted_text_class()),
            rx.select(
                CompositionState.run_use_options,
                value=CompositionState.run_use_choice,
                on_change=CompositionState.set_run_use,
                width="12em",
            ),
            rx.text("sequence", size="1", class_name=reflex_muted_text_class()),
            rx.select(
                CompositionState.sequence_options,
                value=CompositionState.sequence_choice,
                on_change=CompositionState.set_sequence,
                width="24em",
            ),
            spacing="3",
            align="center",
        ),
        rx.hstack(
            rx.text("transition", size="1", class_name=reflex_muted_text_class()),
            rx.select(
                CompositionState.transition_options,
                value=CompositionState.transition_choice,
                on_change=CompositionState.set_transition,
                width="10em",
            ),
            rx.text("unit", size="1", class_name=reflex_muted_text_class()),
            rx.select(
                CompositionState.unit_options,
                value=CompositionState.unit_choice,
                on_change=CompositionState.set_unit,
                width="14em",
            ),
            rx.button("Plot", on_click=CompositionState.plot("")),
            spacing="3",
            align="center",
        ),
        width="100%",
        spacing="2",
    )


def _map_panel():
    """The plate map, or the note saying why there is none."""
    return rx.vstack(
        rx.hstack(
            rx.checkbox(
                "RBF interpolate",
                checked=CompositionState.interpolate,
                on_change=CompositionState.set_interpolate,
            ),
            photo_select(CompositionState),
            spacing="3",
            align="center",
            flex_wrap="wrap",
        ),
        rx.hstack(
            rx.text("point size", size="1", class_name=reflex_muted_text_class()),
            # Commit, not change: each value redraws both charts, and a drag
            # would otherwise redraw them on every step.
            rx.slider(
                default_value=[1.0],
                min=1.0,
                max=MAX_POINT_SCALE,
                step=0.5,
                on_value_commit=CompositionState.set_point_scale,
                width="10em",
            ),
            photo_adjust(CompositionState),
            spacing="3",
            align="center",
            flex_wrap="wrap",
        ),
        rx.cond(
            CompositionState.platemap_note != "",
            rx.text(
                CompositionState.platemap_note,
                size="1",
                class_name=reflex_muted_text_class(),
            ),
            plots.chart(
                CompositionState.map_spec,
                CompositionState.map_url,
                CompositionState.map_layout,
                height=CHART_HEIGHT,
                width=plots.square_width(CHART_HEIGHT),
                on_select=CompositionState.on_map_select,
            ),
        ),
        spacing="2",
    )


def _ternary_panel():
    """The ternary diagram and its three vertex selectors."""
    return rx.vstack(
        rx.hstack(
            rx.cond(
                CompositionState.tern_mode != "histogram",
                rx.select(
                    CompositionState.transition_options,
                    value=CompositionState.vertex_a,
                    on_change=CompositionState.set_vertex_a,
                    width="9em",
                ),
            ),
            rx.cond(
                CompositionState.tern_mode == "ternary",
                rx.select(
                    CompositionState.transition_options,
                    value=CompositionState.vertex_b,
                    on_change=CompositionState.set_vertex_b,
                    width="9em",
                ),
            ),
            rx.cond(
                CompositionState.tern_mode == "ternary",
                rx.select(
                    CompositionState.transition_options,
                    value=CompositionState.vertex_c,
                    on_change=CompositionState.set_vertex_c,
                    width="9em",
                ),
            ),
            rx.text(
                rx.cond(CompositionState.tern_mode == "ternary", "color", "plot"),
                size="1",
                class_name=reflex_muted_text_class(),
            ),
            rx.select(
                CompositionState.tern_color_options,
                value=CompositionState.tern_color_choice,
                on_change=CompositionState.set_tern_color,
                width="14em",
            ),
            spacing="3",
            align="center",
        ),
        plots.chart(
            CompositionState.tern_spec,
            CompositionState.tern_url,
            CompositionState.tern_layout,
            height=CHART_HEIGHT,
            width=plots.square_width(CHART_HEIGHT),
            on_select=CompositionState.on_tern_select,
        ),
        spacing="2",
    )


def _info_panel():
    """The selected sample's label, ternary fractions and analysis table.

    Sits in the chart row, capped at the charts' height and scrolling past
    it, so a long transition list cannot push the row taller.
    """
    return rx.vstack(
        rx.text(CompositionState.selected_label, size="2"),
        rx.text(CompositionState.ternary_label, size="2"),
        rx.table.root(
            rx.table.body(
                rx.foreach(
                    CompositionState.detail_rows,
                    lambda row: rx.table.row(
                        rx.foreach(row, lambda cell: rx.table.cell(cell))
                    ),
                )
            ),
            class_name=reflex_table_class("action"),
            width="100%",
        ),
        flex="1",
        min_width="22em",
        max_height=f"{CHART_HEIGHT + 48}px",
        overflow_y="auto",
        spacing="2",
    )


def _spectrum_panel():
    """The spectrum chart and its overlay toggle, full width."""
    return rx.vstack(
        rx.checkbox(
            "Overlay spectra",
            checked=CompositionState.overlay_spectra,
            on_change=CompositionState.set_overlay_spectra,
        ),
        plots.chart(
            CompositionState.spec_spec,
            CompositionState.spec_url,
            CompositionState.spec_layout,
            height=SPECTRUM_HEIGHT,
        ),
        width="100%",
        spacing="2",
    )


def build_page():
    """Render the composition page.

    Returns:
        rx.Component: The page body.
    """
    return rx.vstack(
        _controls(),
        rx.cond(
            CompositionState.error != "",
            rx.text(
                CompositionState.error, class_name=REFLEX_ERROR_TEXT_CLASS, size="1"
            ),
        ),
        # Wraps rather than overflowing: on a screen too narrow for all three,
        # the info panel drops below the charts.
        rx.hstack(
            _map_panel(),
            _ternary_panel(),
            _info_panel(),
            width="100%",
            spacing="4",
            align="start",
            flex_wrap="wrap",
        ),
        _spectrum_panel(),
        width="100%",
        spacing="4",
        padding_x="1em",
    )
