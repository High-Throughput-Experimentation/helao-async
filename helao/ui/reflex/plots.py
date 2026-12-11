"""The HELAO plot facade over the ``xy`` charting library.

This is the only module in the repository that imports xy's charting API.
Every chart in the Reflex UI stack is built through one of the four functions
here, so an alpha-stage upstream change is confined to a single file.

Functions take plain numpy arrays, never buffers, so they are testable with
synthetic data and no ingest layer present. Each builds an ``xy`` figure,
splits it into a small JSON spec plus raw column buffers, parks the buffers in
the process-wide store, and returns the Reflex component bound to both.
"""

__all__ = [
    "PlotBackendError",
    "STORE",
    "ChartPayload",
    "layout_token",
    "chart",
    "traces",
    "TRACE_KINDS",
    "time_series",
    "spectra",
    "scatter_map",
    "histogram",
    "ternary",
    "marks_chart",
]

import hashlib
import time
from dataclasses import dataclass
from typing import Any

import numpy as np

from helao.ui.shared.composition import ternary as _ternary
from helao.ui.shared.palette import (
    AVERAGE_SPECTRUM,
    CHART_CHROME,
    SERIES,
    TRANSPARENT,
    WHITE,
    WINDOW_BAND,
)
from helao.ui.reflex.xy_component import (
    BUFFER_ROUTE_PREFIX,
    BufferStore,
    xy_chart,
)


class PlotBackendError(RuntimeError):
    """Raised when the xy backend is missing or unusable."""


try:
    import xy
    from xy import kernels as _xy_kernels
    from xy.config import DECIMATION_THRESHOLD as _XY_DECIMATION_THRESHOLD
except Exception as exc:  # pragma: no cover - import-time environment failure
    raise PlotBackendError(
        "the xy charting backend is unavailable; the Reflex UI stack cannot "
        f"start. Install it with `pip install xy==0.0.7`. Underlying error: {exc}"
    ) from exc

#: Process-wide store the buffer route serves from. Task 6 hands the router
#: built over this store to ``rx.App(api_transformer=...)``.
STORE = BufferStore()

#: Reused across series so panel colors stay stable between renders.
#: 10 entries (`SERIES`), up from the 8-entry tuple this replaces, so the
#: `idx % len(PALETTE)` wrap-around now lands on `cyan-600` (idx 8) and
#: `fuchsia-600` (idx 9) instead of repeating red -- cosmetic, and only
#: reachable by a chart with >= 9 traces (spec: "Qualitative series palette").
PALETTE = SERIES


def _as_float_array(values) -> np.ndarray:
    """Coerce ``values`` to a 1-D float64 array."""
    return np.asarray(values, dtype=np.float64).ravel()


#: Below this, an "epoch" column is not an epoch (1973), and rebasing it would
#: wreck it. Guards a panel that declares x_is_epoch but streams elapsed time.
_EPOCH_FLOOR = 1e8


def _rebase_epoch(xs: np.ndarray) -> np.ndarray:
    """Rebase epoch seconds to seconds since local midnight.

    xy encodes every column as f32, and f32 spacing near 1.75e9 is **128
    seconds**: a minute of 10 Hz telemetry collapsed onto two distinct x
    positions, which draws as a blank chart whose axis keeps widening. Under
    ~1e5 the spacing is ~8 ms instead.

    Local midnight specifically, and taken from the window's first sample. xy
    formats time axes with ``getUTC*`` and epoch 0 *is* midnight, so seconds
    since local midnight render as local clock time -- what a wall clock in the
    lab reads. Values past 86400 keep formatting correctly (86400 is 00:00:00
    the next day), so a window spanning midnight stays continuous instead of
    wrapping to zero.

    The one inaccuracy left: a window spanning a DST transition keeps the offset
    from its first sample, so labels after the change are an hour out. Twice a
    year, only while such a window is on screen.

    Args:
        xs: The x column, epoch seconds.

    Returns:
        np.ndarray: Rebased, or ``xs`` unchanged when it holds no finite value
        that looks like an epoch.
    """
    finite = xs[np.isfinite(xs)]
    if finite.size == 0 or float(finite[0]) < _EPOCH_FLOOR:
        return xs
    stamp = time.localtime(float(finite[0]))
    midnight = time.mktime(
        # -1 for isdst: let mktime resolve which offset applied on that date.
        (stamp.tm_year, stamp.tm_mon, stamp.tm_mday, 0, 0, 0, 0, 0, -1)
    )
    return xs - midnight


def _finite_pairs(x: np.ndarray, y: np.ndarray) -> tuple:
    """Drop index positions where either array is not finite."""
    if x.size == 0 or y.size == 0:
        return x, y
    keep = np.isfinite(x) & np.isfinite(y)
    return x[keep], y[keep]


def _thin_in_order(x: np.ndarray, y: np.ndarray, limit: int) -> tuple:
    """Thin a line whose x is not sorted to at most ``limit`` points, in order.

    Such a line is drawn as :func:`xy.segments` (see :func:`traces`), which
    xy ships whole: it never decimates segments, so an unthinned
    million-point CV would be four million-entry columns on every tick.

    The buckets run over sample index, not x, so the result stays in time
    order. Each bucket keeps its first and last points and its extremes in
    both y and x, so current peaks and turning potentials both survive.

    Args:
        x: Finite x values, in acquisition order.
        y: Finite y values, the same length as ``x``.
        limit: Most points to return.

    Returns:
        tuple: ``(x, y)``, unchanged when x is sorted or already within
        ``limit``.
    """
    n = x.size
    if n <= limit or not np.any(np.diff(x) < 0):
        return x, y
    index = np.arange(n, dtype=np.float64)
    xc = np.ascontiguousarray(x, np.float64)
    yc = np.ascontiguousarray(y, np.float64)
    upper = float(n)  # past the last index, so the final sample is in range

    def pick(buckets: int) -> np.ndarray:
        return np.union1d(
            _xy_kernels.m4_indices(index, yc, 0.0, upper, buckets),
            _xy_kernels.m4_indices(index, xc, 0.0, upper, buckets),
        )

    # Each pass yields up to 4 points per bucket, but on smooth data the two
    # passes mostly agree, so start at limit // 4 buckets and shrink only if
    # the union overshoots -- limit // 8 left three quarters of the budget
    # unused on a measured CV.
    buckets = max(1, limit // 4)
    keep = pick(buckets)
    while keep.size > limit and buckets > 1:
        buckets = max(1, int(buckets * limit / keep.size * 0.95))
        keep = pick(buckets)
    if keep.size > limit:  # one bucket, still over: only for a tiny limit
        keep = keep[np.linspace(0, keep.size - 1, limit).astype(np.int64)]
    return x[keep], y[keep]


@dataclass(frozen=True)
class ChartPayload:
    """What a panel assigns into state to drive a chart.

    Attributes:
        spec: Small data-less chart spec. Rides a Reflex var.
        buffer_url: Route the browser fetches column buffers from.
        layout: Token identifying the trace set. A change means the chart must
            be rebuilt rather than updated in place.
    """

    spec: dict
    buffer_url: str
    layout: str


def layout_token(spec: dict) -> str:
    """Summarize a spec's trace set as a short stable string.

    xy's in-place update path swaps column buffers for existing traces; it
    cannot add or remove one. A live HELAO stream does exactly that -- a
    simulator starts publishing ``series_4`` and the panel gains a line -- so
    the browser needs to know when an update is no longer applicable and the
    view has to be rebuilt from scratch.

    Args:
        spec: A spec from ``Figure.build_payload_split``.

    Returns:
        str: Equal for two specs with the same traces in the same order.
    """
    traces = spec.get("traces") or []
    return "|".join(f"{t.get('id')}:{t.get('kind')}:{t.get('name')}" for t in traces)


def _publish(
    figure, panel_id: str, version: int, *, layout_extra: str = ""
) -> ChartPayload:
    """Split a figure, park its buffers, and return the state payload.

    Args:
        figure: The assembled ``xy`` chart composition (an ``xy.chart(...)``
            result). ``xy.chart`` returns a ``Chart`` component, which
            composes its marks/axes children into the data-less ``Figure``
            lazily via ``.figure()`` — that ``Figure`` is what carries
            ``build_payload_split``, not the ``Chart`` itself.
        panel_id: Stable identity for this panel across re-renders.
        version: Monotonic token; the browser refetches when it changes.
        layout_extra: Appended to the layout token. The in-place update path
            swaps columns only, so anything else that must change the view --
            a fixed axis domain -- has to force a rebuild through the token.

    Returns:
        ChartPayload: Assign this into the panel's state vars.
    """
    spec, buffers = figure.figure().build_payload_split()
    # The browser applies an update only when ``spec.append.seq`` advances:
    # xy's change handler starts with `if (!spec.append) return`, and
    # ``build_payload_split`` leaves ``append`` unset. Without this the chart
    # paints its first frame and then never moves again, however often the
    # buffers change.
    #
    # Declaring every trace affected is correct here because these payloads
    # carry full canonical columns, exactly like the ones ``Figure.append``
    # emits -- xy's own streaming path re-sends whole columns rather than
    # deltas, and the client replaces the affected traces' data with them.
    spec["append"] = {
        "seq": int(version),
        "affected": [t.get("id") for t in (spec.get("traces") or [])],
    }
    STORE.put(panel_id, version, buffers)
    return ChartPayload(
        spec=spec,
        buffer_url=f"{BUFFER_ROUTE_PREFIX}/{panel_id}?v={version}",
        layout=layout_token(spec) + (f"|{layout_extra}" if layout_extra else ""),
    )


def chart(
    spec_var,
    url_var,
    layout_var,
    *,
    height: int = 320,
    width: int | None = None,
    on_select=None,
    on_hover=None,
    pulses=None,
    nodes=None,
    progress=None,
):
    """Bind a chart component to three Reflex state vars.

    Called once from a panel's ``build``. The panel's ``pull`` then assigns
    fresh :class:`ChartPayload` values into the three vars, and the browser
    follows.

    Args:
        spec_var: Reflex var holding :attr:`ChartPayload.spec`.
        url_var: Reflex var holding :attr:`ChartPayload.buffer_url`.
        layout_var: Reflex var holding :attr:`ChartPayload.layout`. When it
            changes the browser rebuilds the chart instead of updating it.
        height: Chart height in pixels.
        width: Chart width in pixels; ``None`` fills the container. A square
            chart needs it fixed -- see :func:`square_width`.
        on_select: Optional Reflex event handler for selection. Receives the
            click's data-space ``x``/``y`` (and ``trace``/``index`` when a
            point was hit); the figure must enable clicks, as
            :func:`scatter_map` and :func:`ternary` do.
        on_hover: Optional handler for hover; receives ``{trace, index}`` of the
            point under the pointer (``trace`` is the mark's name) and
            ``{trace: "", index: -1}`` when none. The figure must ask for it
            (``marks_chart(hover_events=True)``).
        pulses: Optional Reflex var of pulse descriptors; passing it opts the
            chart into the shim's browser-side pulse overlay (see
            ``xy_component``). Charts that omit it get no overlay.
        progress: Optional Reflex var of progress-bar descriptors (the /group
            strips'); passing it opts the chart into the browser-animated bars
            on the overlay canvas. Without it nothing is created or run.
        nodes: Optional Reflex var of node descriptors; passing it opts the
            chart into the shim's browser-side hover overlay (same canvas as
            the pulses): the node under the pointer is drawn enlarged, with no
            server event. Charts that omit it add no listener.

    Returns:
        An ``rx.Component``.
    """
    # Returned unwrapped. A box around this reserving the same height did stop
    # charts overlapping, but it also truncated them -- the y axis gutter fell
    # outside it, so ticks, labels and the axis title went missing. The height
    # reservation now lives on the host div itself (minHeight plus
    # flex-shrink: 0 in the shim's JSX), which is both the element that
    # collapsed and the element xy draws into.
    extra = {} if pulses is None else {"pulses": pulses}
    if nodes is not None:
        extra["nodes"] = nodes
    if progress is not None:
        extra["progress"] = progress
    return xy_chart(
        spec=spec_var,
        buffer_url=url_var,
        layout=layout_var,
        height=f"{height}px",
        width=f"{width}px" if width else "100%",
        on_select=on_select,
        on_hover=on_hover,
        **extra,
    )


def _chart(marks, axes, **kwargs) -> Any:
    """Assemble a chart that sizes itself from its container.

    ``xy.chart`` defaults to a fixed 900x420 spec, and the renderer uses those
    numbers literally: it built a 420px-tall root inside whatever div it was
    given, overflowed it, and the card's ``overflow: hidden`` clipped the
    bottom -- so the x axis simply vanished, while nothing about the data path
    looked wrong. ``"100%"`` selects xy's fluid path, where it measures the
    element it is mounted into. That element already carries an explicit height
    from :func:`chart`, which makes the host div the single place a chart's size
    is decided rather than a figure spec and a CSS rule that can disagree.
    """
    return xy.chart(*marks, *axes, width="100%", height="100%", **kwargs)


#: xy's own default scatter marker size, in pixels.
DEFAULT_POINT_SIZE = 4.0

#: Opacity of a plate-photo underlay unless the page says otherwise.
UNDERLAY_OPACITY = 0.6

#: Plot margins ``[top, right, bottom, left]`` for a square chart. Fixed, so the
#: plot rectangle is the host size minus known gutters. Each must cover what xy
#: would otherwise reserve (tick labels plus axis title), or xy grows it and
#: the square skews.
SQUARE_PADDING = (12, 12, 48, 64)

#: Below this host width xy switches to a compact layout that clamps the left
#: and right padding (to 46 and 8), which skews the square.
_COMPACT_BELOW = 520


#: Width xy reserves right of the plot for a vertical colorbar with a title
#: (62 + 24 pad + 18 title, from the bundle's ``_layout``).
_COLORBAR_ROOM = 104


def square_width(height: int) -> int:
    """Host width that makes a square chart's plot rectangle square.

    xy has no aspect lock, so equal data spans (see :func:`_square_domain`)
    only give a 1.0 aspect if the plot rectangle is itself square. Room for a
    colorbar is always included; a square chart drawn without one pads its
    right margin by the same amount instead, so the host width does not
    depend on whether the data is coloured.

    Args:
        height: Host height in pixels, as passed to :func:`chart`.

    Returns:
        int: The width to pass to :func:`chart`.

    Raises:
        ValueError: If that width would put xy in its compact layout.
    """
    top, right, bottom, left = SQUARE_PADDING
    width = height - top - bottom + left + right + _COLORBAR_ROOM
    if width < _COMPACT_BELOW:
        raise ValueError(
            f"a square chart {height}px tall is {width}px wide, under xy's "
            f"{_COMPACT_BELOW}px compact-layout threshold; make it taller"
        )
    return width


def _square_domain(xs: np.ndarray, ys: np.ndarray, margin: float = 0.05) -> tuple:
    """Equal-span ``(x_domain, y_domain)`` centred on the data."""
    if xs.size == 0:
        return (0.0, 1.0), (0.0, 1.0)
    x0, x1 = float(xs.min()), float(xs.max())
    y0, y1 = float(ys.min()), float(ys.max())
    half = max(x1 - x0, y1 - y0, 1e-9) * (0.5 + margin)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    return (cx - half, cx + half), (cy - half, cy + half)


def _axes(x_label: str, y_label: str, x_is_epoch: bool) -> list:
    """Build the axis child components.

    Epoch seconds get ``type_="time"`` plus a ``%H:%M:%S`` format string, to
    match the ``DatetimeTickFormatter`` the Bokeh visualizers use. xy's axis
    builders take ``type_``/``format`` (verified in the Task 0 API note's
    probe of ``xy._figure.Figure.set_axis``); there is no ``scale`` or
    ``tick_format`` kwarg.
    """
    x_kwargs: dict[str, Any] = {"label": x_label}
    if x_is_epoch:
        x_kwargs["type_"] = "time"
        x_kwargs["format"] = "%H:%M:%S"
    return [xy.x_axis(**x_kwargs), xy.y_axis(label=y_label)]


def time_series(
    x,
    series: dict,
    *,
    x_label: str = "",
    y_label: str = "",
    x_is_epoch: bool = True,
    panel_id: str = "plot",
    version: int = 0,
):
    """Render one or more line traces against a shared x axis.

    Args:
        x: Shared x values. Epoch seconds when ``x_is_epoch`` is ``True``.
        series: Mapping of legend label to equal-length y values.
        x_label: X axis label.
        y_label: Y axis label.
        x_is_epoch: Format the x axis as ``HH:MM:SS``.
        panel_id: Stable panel identity for the buffer route.
        version: Monotonic data version; the browser refetches when it changes.

    Returns:
        ChartPayload: Assign into the panel state vars bound by :func:`chart`.
        An empty ``x`` yields a valid empty chart.

    Raises:
        ValueError: If a series length does not match ``len(x)``.
    """
    xs = _as_float_array(x)
    if x_is_epoch:
        # Must happen before the marks are built: f32 cannot carry an epoch.
        xs = _rebase_epoch(xs)
    marks = []
    for idx, (label, values) in enumerate(series.items()):
        ys = _as_float_array(values)
        # Checked unconditionally: gating on `xs.size` would skip validation
        # exactly when x is empty, letting a non-empty series through silently.
        if ys.size != xs.size:
            raise ValueError(
                f"series '{label}' has length {ys.size}, expected {xs.size}"
            )
        fx, fy = _finite_pairs(xs, ys)
        # Kept even with nothing finite in this window. Dropping it changed the
        # trace set, so `layout_token` changed, so the browser tore the view down
        # and rebuilt it -- and a sensor that goes briefly non-finite did that on
        # alternating ticks, which is a line that appears and disappears as you
        # watch. xy is happy with a zero-length trace: the column is empty and
        # the axis range comes from the traces that do have points.
        marks.append(xy.line(x=fx, y=fy, name=label, color=PALETTE[idx % len(PALETTE)]))
    figure = _chart(marks, _axes(x_label, y_label, x_is_epoch))
    return _publish(figure, panel_id, version)


#: Mark builders the data browser's trace-type control selects between.
#: Matches the Bokeh data browser exactly; xy also ships ``step``, but adding it
#: here would make the port a feature change rather than a re-rendering.
TRACE_KINDS = {"line": "line", "scatter": "scatter"}

#: Stroke width for a line drawn as segments; xy.line's own default, so a
#: trace looks the same whichever of the two draws it.
LINE_WIDTH = 1.5


def traces(
    series,
    *,
    kind: str = "line",
    x_label: str = "",
    y_label: str = "",
    panel_id: str = "traces",
    version: int = 0,
):
    """Render traces that each carry their own x values.

    :func:`time_series` and :func:`spectra` both take a single ``x`` shared by
    every series. The data browser overlays datasets read from unrelated files,
    so each has its own x column and a shared axis would misalign them.

    Args:
        series: Sequence of ``{"label": str, "x": array, "y": array}``. An
            item may also carry ``"kind"``, ``"color"`` and ``"size"`` (one
            scalar, pixels) to override ``kind`` and its series colour, e.g.
            markers over a line.
        kind: ``"line"`` or ``"scatter"``.
        x_label: X axis label.
        y_label: Y axis label.
        panel_id: Stable panel identity for the buffer route.
        version: Monotonic data version; the browser refetches when it changes.

    Returns:
        ChartPayload: Assign into the panel state vars bound by :func:`chart`.
        A trace with no finite points is kept as an empty trace rather than
        dropped, so the trace set -- and with it ``layout_token`` -- does not
        change from tick to tick. An empty ``series`` yields a valid empty
        chart.

    Raises:
        ValueError: If ``kind`` is unknown, or a trace's x and y differ in
            length.
    """
    if kind not in TRACE_KINDS:
        raise ValueError(
            f"unknown trace kind {kind!r}; expected one of {sorted(TRACE_KINDS)}"
        )
    marks = []
    for idx, item in enumerate(series):
        item_kind = item.get("kind", kind)
        if item_kind not in TRACE_KINDS:
            raise ValueError(
                f"unknown trace kind {item_kind!r}; "
                f"expected one of {sorted(TRACE_KINDS)}"
            )
        builder = getattr(xy, TRACE_KINDS[item_kind])
        extra = {"size": float(item["size"])} if "size" in item else {}
        xs = _as_float_array(item["x"])
        ys = _as_float_array(item["y"])
        # Checked before the finite filter: a length mismatch is a caller bug,
        # and quietly using the shorter of the two would hide it behind a plot
        # that looks entirely plausible.
        if xs.size != ys.size:
            raise ValueError(
                f"trace '{item['label']}' has x length {xs.size} "
                f"and y length {ys.size}"
            )
        fx, fy = _finite_pairs(xs, ys)
        if kind == "line" and fx.size > 1 and np.any(np.diff(fx) < 0):
            # xy.line sorts its points by x at ingest (xy/marks.py, "line x
            # must be sorted"), so a line whose x doubles back -- a CV's
            # potential every half-cycle, a PEIS Nyquist plot -- is redrawn
            # zig-zagging between branches at every x, which on screen is a
            # band of spikes the moment the sweep turns. xy has no opt-out
            # outside polar charts. Consecutive points as segments keep the
            # acquisition order; the trace is one segments trace either way,
            # so the trace set and legend do not change.
            fx, fy = _thin_in_order(fx, fy, _XY_DECIMATION_THRESHOLD)
            marks.append(
                xy.segments(
                    x0=fx[:-1],
                    y0=fy[:-1],
                    x1=fx[1:],
                    y1=fy[1:],
                    name=item["label"],
                    color=series_color(idx),
                    width=LINE_WIDTH,
                )
            )
            continue
        # Kept even when empty, so the trace set stays put; see time_series.
        marks.append(
            builder(
                x=fx,
                y=fy,
                name=item["label"],
                color=item.get("color") or series_color(idx),
                **extra,
            )
        )
    figure = _chart(marks, _axes(x_label, y_label, False))
    return _publish(figure, panel_id, version)


def spectra(
    x,
    traces: dict,
    *,
    x_label: str = "",
    y_label: str = "",
    panel_id: str = "spectra",
    version: int = 0,
):
    """Render many traces sharing one linear x axis (wavelength, energy).

    Same shape as :func:`time_series` but without epoch formatting, kept
    separate so spectrometer panels read clearly and so the two can diverge
    (trace limits, downsampling) without disturbing each other.

    Args:
        x: Shared x values.
        traces: Mapping of legend label to equal-length y values.
        x_label: X axis label.
        y_label: Y axis label.
        panel_id: Stable panel identity for the buffer route.
        version: Monotonic data version.

    Returns:
        ChartPayload: Assign into the panel state vars bound by :func:`chart`.
    """
    return time_series(
        x,
        traces,
        x_label=x_label,
        y_label=y_label,
        x_is_epoch=False,
        panel_id=panel_id,
        version=version,
    )


def spectra_over_background(
    background,
    series,
    *,
    window=None,
    x_label: str = "",
    y_label: str = "",
    panel_id: str = "spectra",
    version: int = 0,
):
    """Spectra drawn over a grey reference spectrum and a shaded x window.

    The background line comes first so everything else draws over it; the
    window is an ``xy.x_band`` annotation. The series take
    :func:`series_color` of their position in *series* -- not of their trace
    index -- so a series keeps the colour a page matches it by elsewhere.

    Args:
        background: ``(x, y)`` of the reference line, or ``None``.
        series: Sequence of ``{"label": str, "x": array, "y": array}``.
        window: ``(x0, x1)`` to shade, or ``None``.
        x_label: X axis label.
        y_label: Y axis label.
        panel_id: Stable panel identity for the buffer route.
        version: Monotonic data version.

    Returns:
        ChartPayload: Assign into the panel state vars bound by :func:`chart`.
    """
    marks = []
    if background is not None:
        bx, by = _finite_pairs(
            _as_float_array(background[0]), _as_float_array(background[1])
        )
        marks.append(xy.line(x=bx, y=by, name="average", color=AVERAGE_SPECTRUM))
    for idx, item in enumerate(series):
        fx, fy = _finite_pairs(_as_float_array(item["x"]), _as_float_array(item["y"]))
        marks.append(xy.line(x=fx, y=fy, name=item["label"], color=series_color(idx)))
    extra = ""
    if window is not None:
        x0, x1 = sorted(float(v) for v in window)
        marks.append(xy.x_band(x0, x1, color=WINDOW_BAND, opacity=0.18))
        # An annotation, not a trace: the in-place update path would keep the
        # old band, so a moved window has to rebuild.
        extra = f"window={x0:g},{x1:g}"
    figure = _chart(marks, _axes(x_label, y_label, False))
    return _publish(figure, panel_id, version, layout_extra=extra)


def scatter_map(
    x,
    y,
    *,
    values=None,
    x_label: str = "",
    y_label: str = "",
    value_label: str = "",
    size: float = DEFAULT_POINT_SIZE,
    rings=(),
    square: bool = False,
    colormap: str = "",
    colorbar: bool = False,
    underlay=None,
    underlay_opacity: float = UNDERLAY_OPACITY,
    panel_id: str = "scatter",
    version: int = 0,
):
    """Render a 2-D point cloud, optionally colored and selectable.

    Backs plate maps and any other spatial sample view.

    Args:
        x: Point x coordinates.
        y: Point y coordinates.
        values: Optional per-point scalar driving color.
        x_label: X axis label.
        y_label: Y axis label.
        value_label: Names ``values`` in the tooltip (instead of "color") and
            on the colorbar.
        size: Marker size in pixels.
        rings: ``(x, y, series_index)`` per point to circle; see
            :func:`_ring_marks`.
        square: Equal x/y data spans and fixed margins, for a 1.0 aspect when
            bound with :func:`square_width`.
        colormap: xy colormap name for ``values``; xy's default when empty.
        colorbar: Show a colour scale for ``values``, titled ``value_label``.
        underlay: ``(rgba, extent)`` to draw underneath the points, or
            ``None``. ``rgba`` is a ``(rows, cols, 4)`` uint8 image whose row 0
            is its top edge; ``extent`` is ``((x_min, x_max), (y_min, y_max))``,
            the image's outer edges in data units. See :func:`_underlay_mark`.
        underlay_opacity: Opacity of the underlay, 0-1.
        panel_id: Stable panel identity for the buffer route.
        version: Monotonic data version.

    Returns:
        ChartPayload: Assign into the panel state vars bound by :func:`chart`.

    Raises:
        ValueError: If ``x`` and ``y`` differ in length, ``values`` does not
            match them, or ``underlay`` is not an RGBA image.
    """
    xs = _as_float_array(x)
    ys = _as_float_array(y)
    # Checked before the finite filter, as in `traces`: a length mismatch is a
    # caller bug and must not be hidden by dropping points.
    if xs.size != ys.size:
        raise ValueError(f"x has length {xs.size} but y has length {ys.size}")
    vs = None
    if values is not None:
        vs = _as_float_array(values)
        if vs.size != xs.size:
            raise ValueError(f"values has length {vs.size}, expected {xs.size}")
    # Non-finite points are dropped here, as `time_series` and `traces` already
    # do. This function skipped it, and a NaN in `values` reaches the renderer
    # as a color: the browser reports "Expected color but found 'NaN'" and the
    # chart is left in a state a plain blank canvas does not explain. The mask
    # spans all three arrays, because color is per point and filtering them
    # independently would shift colors onto the wrong points.
    keep = np.isfinite(xs) & np.isfinite(ys)
    if vs is not None:
        keep &= np.isfinite(vs)
    xs, ys = xs[keep], ys[keep]
    mark_kwargs: dict[str, Any] = {"x": xs, "y": ys, "size": float(size)}
    mark_kwargs["color"] = vs[keep] if vs is not None else PALETTE[0]
    if value_label:
        mark_kwargs["name"] = value_label
    if colormap and vs is not None:
        mark_kwargs["colormap"] = colormap
    marks = [xy.scatter(**mark_kwargs)] if xs.size else []
    if value_label:
        marks.append(xy.tooltip(labels={"color": value_label}))
    show_bar = bool(colorbar and vs is not None and xs.size)
    if show_bar:
        marks.append(xy.colorbar(title=value_label))
    marks.extend(_ring_marks(rings, size))
    dom_xs, dom_ys, photo_token = xs, ys, ""
    if underlay is not None:
        photo, photo_token, ex, ey = _underlay_mark(underlay, underlay_opacity)
        # First, so it draws underneath every point and ring.
        marks.insert(0, photo)
        # The square domain covers the photo too, so the wafer is never clipped.
        dom_xs = np.concatenate([xs, ex])
        dom_ys = np.concatenate([ys, ey])
    return _publish_selectable(
        marks,
        dom_xs,
        dom_ys,
        x_label,
        y_label,
        square,
        panel_id,
        version,
        show_bar,
        size,
        extra_token=photo_token,
    )


def _underlay_mark(underlay, opacity: float) -> tuple:
    """A photo as an xy truecolor heatmap, plus what identifies it.

    Four things here fail silently if changed:

    * Image row 0 is the top edge, but xy's rows run upward from y_min, so the
      rows are flipped first.
    * xy takes cell **centres** and derives the edges from them, so the
      positions passed are centres; passing the extent's edges would shift the
      photo half a cell.
    * xy divides RGB by 255 only when it sees a value above 1, and never
      divides alpha, so all four channels are scaled here. Handed uint8, every
      partial alpha would clip to opaque.
    * The truecolor flag (a 4-channel ``z``) is load-bearing for hover. xy
      0.0.7's client skips hover on truecolor heatmaps (``_hoverAt`` needs
      ``_cpuHeatmap``, built only for non-truecolor), so the figure-level
      tooltip never labels photo pixels as the measurement. Re-check this on
      any xy upgrade.

    Returns:
        tuple: ``(mark, layout_token_suffix, (x_min, x_max), (y_min, y_max))``.
        The token carries a content digest, the shape, the extent and the
        opacity: the in-place update path swaps columns only, so a different
        photo or opacity has to force a rebuild.
    """
    rgba, ((x0, x1), (y0, y1)) = underlay
    img = np.asarray(rgba)
    if img.ndim != 3 or img.shape[2] != 4:
        raise ValueError(
            f"underlay must be an RGBA (rows, cols, 4) image, got shape {img.shape}"
        )
    rows, cols = img.shape[:2]
    z = np.flipud(img).astype(np.float64) / 255.0
    xc = x0 + (np.arange(cols) + 0.5) * (x1 - x0) / cols
    yc = y0 + (np.arange(rows) + 0.5) * (y1 - y0) / rows
    digest = hashlib.blake2b(
        np.ascontiguousarray(img).tobytes(), digest_size=8
    ).hexdigest()
    token = (
        f"|photo={digest}:{rows}x{cols}:{x0:g},{x1:g},{y0:g},{y1:g}"
        f":{float(opacity):g}"
    )
    # Truecolor (4-channel z) must stay: see the hover note above.
    mark = xy.heatmap(z, x=xc, y=yc, opacity=float(opacity), name="photo")
    return mark, token, (float(x0), float(x1)), (float(y0), float(y1))


def series_color(index: int) -> str:
    """The colour :func:`traces` and :func:`time_series` give series *index*."""
    return PALETTE[index % len(PALETTE)]


def _ring_marks(rings, size: float) -> list:
    """Hollow circles around chosen points, one trace per ring.

    Each ring is ``(x, y, series_index)`` and is stroked in
    :func:`series_color` of that index, so a ring matches the line of the
    series it stands for elsewhere on the page. Sized off the point size, so
    it still clears a marker the slider has enlarged.
    """
    return [
        xy.scatter(
            x=np.array([float(x)]),
            y=np.array([float(y)]),
            color=TRANSPARENT,
            stroke=series_color(index),
            stroke_width=2.5,
            size=float(size) + 12.0,
            opacity=1.0,
            name=f"selected_{n}",
        )
        for n, (x, y, index) in enumerate(rings)
    ]


def _publish_selectable(
    marks,
    xs,
    ys,
    x_label,
    y_label,
    square,
    panel_id,
    version,
    colorbar=False,
    size=DEFAULT_POINT_SIZE,
    extra_token: str = "",
):
    """Publish a click-selectable point chart, optionally square.

    xy emits clicks only when the spec opts in; without ``click=True`` the
    shim's ``on_select`` never fires. *colorbar* says whether *marks* carry an
    ``xy.colorbar``, which a square chart needs to know to size its margin.
    *size* joins the layout token: a constant marker size is spec, not
    column data, so the in-place update path would not apply a new one.
    *extra_token* is appended to the layout token as given (the underlay's
    identity); empty leaves the token as it always was.
    """
    axes = _axes(x_label, y_label, False)
    kwargs: dict[str, Any] = {"click": True}
    # One series of data plus rings and (on the ternary) its edges: a legend
    # would list only chrome.
    marks = [*marks, xy.legend(show=False)]
    extra = f"size={float(size)}"
    if square:
        x_dom, y_dom = _square_domain(xs, ys)
        axes = [
            xy.x_axis(label=x_label, domain=x_dom),
            xy.y_axis(label=y_label, domain=y_dom),
        ]
        top, right, bottom, left = SQUARE_PADDING
        right += 0 if colorbar else _COLORBAR_ROOM
        kwargs["padding"] = [top, right, bottom, left]
        extra += f"{x_dom}{y_dom}{colorbar}"
    extra += extra_token
    figure = _chart(marks, axes, **kwargs)
    return _publish(figure, panel_id, version, layout_extra=extra)


def histogram(
    values_by_label: dict,
    *,
    bins: int = 100,
    value_range=None,
    x_label: str = "",
    y_label: str = "density",
    panel_id: str = "histogram",
    version: int = 0,
):
    """Render one or more density histograms using xy's native ``hist`` mark.

    Args:
        values_by_label: Mapping of legend label to raw sample values.
        bins: Number of histogram bins.
        value_range: Optional ``(low, high)`` range.
        x_label: X axis label.
        y_label: Y axis label.
        panel_id: Stable panel identity for the buffer route.
        version: Monotonic data version.

    Returns:
        ChartPayload: Assign into the panel state vars bound by :func:`chart`.
        Empty or all-non-finite series are skipped.
    """
    marks = []
    for idx, (label, values) in enumerate(values_by_label.items()):
        arr = _as_float_array(values)
        arr = arr[np.isfinite(arr)]
        if arr.size == 0:
            continue
        kwargs = {
            "values": arr,
            "bins": bins,
            "name": f"{label} n={arr.size:d}",
            "color": PALETTE[idx % len(PALETTE)],
            "density": True,
        }
        if value_range is not None:
            kwargs["range"] = value_range
        marks.append(xy.hist(**kwargs))
    figure = _chart(marks, _axes(x_label, y_label, False))
    return _publish(figure, panel_id, version)


def ternary(
    a,
    b,
    c,
    *,
    labels,
    values=None,
    value_label: str = "",
    size: float = DEFAULT_POINT_SIZE,
    rings=(),
    colormap: str = "",
    panel_id: str = "ternary",
    version: int = 0,
):
    """Render a ternary diagram: three components on the unit triangle.

    xy 0.0.5 ships no ternary mark, so the diagram is assembled from
    primitives: one scatter in the transformed plane, three line segments for
    the edges, and three ``xy.text`` annotations for the vertex labels. Axis
    labels are left empty deliberately -- a ternary diagram has no meaningful x
    or y axis, and the vertex labels carry the identification instead.

    **``xy.text`` is an annotation, not a mark.** It takes scalar ``x``/``y``
    and one ``value`` string, has no ``name``, and lands under the spec's
    ``annotations`` rather than its ``traces``. So a rendered diagram with
    points carries 4 traces and 3 annotations, not 7 traces.

    Args:
        a: First component, one value per point.
        b: Second component.
        c: Third component.
        labels: Three vertex labels, in the order ``(a, b, c)``.
        values: Optional per-point scalar driving colour.
        value_label: Names ``values`` in the tooltip and titles their
            colorbar, which is shown whenever ``values`` is.
        size: Marker size in pixels.
        rings: ``(x, y, series_index)`` per point to circle; see
            :func:`_ring_marks`.
        colormap: xy colormap name for ``values``; xy's default when empty.
        panel_id: Stable panel identity for the buffer route.
        version: Monotonic data version.

    Returns:
        ChartPayload: Assign into the panel state vars bound by :func:`chart`.

    Raises:
        ValueError: If ``labels`` does not hold exactly three entries, or if
            the three component arrays differ in length.
    """
    names = tuple(labels or ())
    if len(names) != 3:
        raise ValueError(f"ternary needs exactly 3 vertex labels, got {len(names)}")
    xs, ys, keep = _ternary.barycentric_to_cartesian(a, b, c)
    marks = []
    if xs.size:
        mark_kwargs: dict[str, Any] = {
            "x": xs,
            "y": ys,
            "name": "samples",
            "size": float(size),
        }
        if values is not None:
            # Masked with the same `keep` the coordinates were: colour is per
            # point, and filtering the two independently puts a colour on the
            # wrong marker.
            colors = _as_float_array(values)
            if colors.size != keep.size:
                raise ValueError(
                    f"values has length {colors.size}, expected {int(keep.size)}"
                )
            mark_kwargs["color"] = colors[keep]
            if colormap:
                mark_kwargs["colormap"] = colormap
        else:
            mark_kwargs["color"] = PALETTE[0]
        marks.append(xy.scatter(**mark_kwargs))
        if values is not None and value_label:
            marks.append(xy.tooltip(labels={"color": value_label}))
    show_bar = values is not None and bool(xs.size)
    if show_bar:
        marks.append(xy.colorbar(title=value_label))
    marks.extend(_ring_marks(rings, size))
    # The outline is drawn as three separate segments rather than one closed
    # polyline so each edge is its own trace, which keeps `layout_token` stable
    # when the point count changes but the frame does not.
    edge_xs, edge_ys = _ternary.triangle_edges()
    edge_color = CHART_CHROME["--chart-axis"]
    for index in range(3):
        marks.append(
            xy.line(
                x=np.array([edge_xs[index], edge_xs[index + 1]]),
                y=np.array([edge_ys[index], edge_ys[index + 1]]),
                name=f"edge_{index}",
                color=edge_color,
            )
        )
    for (vx, vy), name in zip(_ternary.VERTICES, names):
        # Scalars and a single string: `xy.text` is an Annotation constructor,
        # not a Mark one. Passed as a chart child alongside the marks, it lands
        # in the spec's `annotations`.
        marks.append(xy.text(float(vx), float(vy), str(name), color=edge_color))
    # The frame, not the points, fixes the domain: the triangle stays put
    # whatever subset of samples is plotted.
    return _publish_selectable(
        marks,
        np.asarray(edge_xs, dtype=np.float64),
        np.asarray(edge_ys, dtype=np.float64),
        "",
        "",
        True,
        panel_id,
        version,
        show_bar,
        size,
    )


#: Off-domain stand-in for an empty scatter/line. xy encodes an EMPTY colour list
#: as a continuous colormap rather than direct RGBA, so a trace that empties
#: would change its column layout under an unchanged layout token.
PLACEHOLDER_XY = 1e6

#: Annotations (text, bands, rules) are spec, not columns. When True their
#: content joins the layout token and a changed label rebuilds the chart. False
#: since the browser check of 2026-11-06: xy applies a changed annotation (label,
#: band colour, rule position) in place on an append.
ANNOTATIONS_IN_TOKEN = False

#: Plot padding on every side, in px. netgraph's px <-> data scale assumes it.
CHART_PADDING_PX = 8


def marks_chart(
    marks,
    *,
    x_domain,
    y_domain,
    panel_id,
    version,
    click=False,
    hover_events=False,
    height_px: int | None = None,
) -> ChartPayload:
    """Render plain mark dicts (see ``netgraph``/``timeline_strip``) on a fixed view.

    The chart background is transparent (``--chart-bg``): the caller puts it on
    a card. Axes and grid hidden (``tick_label_strategy="none"`` too, else xy still
    reserves tick-label room and the plot rect is not the padding), pan/zoom
    off, domain fixed. Column data (x, y, per-point colours) updates in place;
    anything that is spec -- line colour and width, scatter symbol/size/opacity,
    and annotations while :data:`ANNOTATIONS_IN_TOKEN` -- joins the layout token.

    ``hover_events`` makes the chart report the point under the pointer (see
    :func:`chart`'s ``on_hover``) and silences xy's own hover feedback: the
    highlight is made fully transparent and the tooltip invisible (kept, not
    ``show_tooltip=False``: the shim reads its hiding as "pointer left every
    point"). The page draws any hover effect itself, from the event. A chart
    with neither ``hover_events`` nor ``click`` takes no pointer input at all
    (``pointer-events: none``), so a page that draws its own hover on the host
    element (the /group graph) gets no xy tooltip or highlight under it.

    ``height_px`` fixes the chart's height. Without it the chart is fluid
    (``height="100%"``), and xy then floors it at 120 px; a fixed height is
    floored at 48 px only (measured in ``standalone.js``).

    A text mark with ``max_px`` is boxed to that width: xy draws annotations as
    DOM labels, so the browser cuts an overlong one with an ellipsis.
    """
    children, style, notes = [], [], []
    for m in marks:
        kind = m.get("kind")
        if kind == "line":
            xs, ys = list(m["x"]), list(m["y"])
            if not xs:
                xs, ys = [PLACEHOLDER_XY] * 2, [PLACEHOLDER_XY] * 2
            children.append(
                xy.line(
                    x=np.asarray(xs, float),
                    y=np.asarray(ys, float),
                    name=m["name"],
                    color=m["color"],
                    width=float(m["width"]),
                )
            )
            style.append(f"{m['name']}:{m['color']}:{m['width']}")
        elif kind == "segments":
            cols = [list(m[k]) for k in ("x0", "y0", "x1", "y1")]
            if not cols[0]:
                cols = [[PLACEHOLDER_XY]] * 4
            children.append(
                xy.segments(
                    *(np.asarray(c, float) for c in cols),
                    name=m["name"],
                    color=m["color"],
                    width=float(m["width"]),
                )
            )
            style.append(f"{m['name']}:{m['color']}:{m['width']}")
        elif kind == "scatter":
            xs, ys, cs = list(m["x"]), list(m["y"]), list(m["colors"])
            if not xs:
                xs, ys, cs = [PLACEHOLDER_XY], [PLACEHOLDER_XY], [WHITE]
            opacity = float(m.get("opacity", 1.0))
            children.append(
                xy.scatter(
                    x=np.asarray(xs, float),
                    y=np.asarray(ys, float),
                    color=cs,
                    size=float(m["size"]),
                    symbol=m["symbol"],
                    opacity=opacity,
                    name=m["name"],
                )
            )
            style.append(f"{m['name']}:{m['symbol']}:{m['size']}:{opacity}")
        elif kind == "text":
            box = m.get("max_px")
            children.append(
                xy.text(
                    float(m["x"]),
                    float(m["y"]),
                    str(m["value"]),
                    dx=float(m.get("dx", 0.0)),
                    dy=float(m.get("dy", 0.0)),
                    color=m["color"],
                    anchor=m.get("anchor", "middle"),
                    style=(
                        None
                        if box is None
                        else {
                            "max_width": f"{box}px",
                            "overflow": "hidden",
                            "text_overflow": "ellipsis",
                            "white_space": "nowrap",
                        }
                    ),
                )
            )
            notes.append(repr(sorted(m.items())))
        elif kind == "band":
            children.append(
                xy.x_band(
                    float(m["x0"]),
                    float(m["x1"]),
                    color=m["color"],
                    opacity=float(m.get("opacity", 1.0)),
                )
            )
            notes.append(repr(sorted(m.items())))
        elif kind == "vline":
            children.append(
                xy.vline(
                    float(m["x"]),
                    color=m["color"],
                    width=float(m.get("width", 1.0)),
                )
            )
            notes.append(repr(sorted(m.items())))
        else:
            raise ValueError(f"unknown mark kind {kind!r}")
    axes = [
        xy.x_axis(
            show=False, grid=False, tick_label_strategy="none", domain=tuple(x_domain)
        ),
        xy.y_axis(
            show=False, grid=False, tick_label_strategy="none", domain=tuple(y_domain)
        ),
        xy.legend(show=False),
        # Pan and zoom are off, so the toolbar has nothing to offer; its invisible
        # buttons would also sit over the chart's top-left corner and swallow
        # the pointer there (measured: no hover or click reached a strip's
        # first slots).
        xy.modebar(show=False),
    ]
    if hover_events:
        axes.append(xy.tooltip(style={"opacity": "0", "pointer_events": "none"}))
    # A chart that reports neither hover nor clicks gets no pointer at all: xy
    # keeps hover state even with hover off (tooltip hidden, highlight clear),
    # and drawing it threw (null buffer) when a node's trace was swapped under
    # the pointer, which reloads the page. The host element still sees the
    # pointer, which is where the /group graph's hover and clicks both listen.
    inert = {} if hover_events or click else {"pointer_events": "none"}
    pad = CHART_PADDING_PX
    figure = xy.chart(
        *children,
        *axes,
        width="100%",
        height="100%" if height_px is None else height_px,
        padding=[pad, pad, pad, pad],
        pan=False,
        zoom=False,
        click=click,
        hover=True if hover_events else None,
        # The /group card behind the chart paints the surface; xy reads
        # ``--chart-bg`` from the chart root's computed style.
        style={"--chart-bg": TRANSPARENT, **inert},
    )
    if hover_events:
        figure.figure().set_mark_style(hover={"opacity": 0.0})
        style.append("hover-events")
    parts = style + (notes if ANNOTATIONS_IN_TOKEN else [])
    digest = hashlib.blake2b("|".join(parts).encode(), digest_size=8).hexdigest()
    return _publish(
        figure,
        panel_id,
        version,
        layout_extra=f"marks={digest}{tuple(x_domain)}{tuple(y_domain)}{click}{height_px}",
    )
