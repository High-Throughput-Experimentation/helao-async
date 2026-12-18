"""Gate on ``helao.ui.shared.palette`` and on the colour-literal sweeper.

Four things are pinned here:

1. Every ``TW`` shade is a genuine Tailwind shade, checked against
   :data:`CANONICAL_TAILWIND` — a table that lives in **this file**, authored
   separately from the one in ``palette.py``. If the table supplying the values
   were also the table the assertion checks against, the assertion would reduce
   to ``assert TW["cyan-600"] in TW.values()``, which is vacuous.
2. The full contrast matrix, computed under pinned arithmetic and published at
   2 dp, so a later shade edit that degrades contrast fails loudly instead of
   silently shipping.
3. The six-rule AST sweeper, calibrated against frozen fixture snapshots with
   **complete** manifests. A nine-of-seventeen example list is satisfied by a
   sweeper that still misses the other eight, so the manifests below enumerate
   every finding in each fixture.
4. The whole-tree sweep, which is **expected to fail** until the last sweep
   phase lands. It is deliberately not marked ``xfail``: a marker that has to
   be removed later is a stub that passes green.
"""

import ast
import math
import re
from pathlib import Path
from typing import Final

import pytest

from helao.ui.shared import palette
from helao.ui.shared.palette import SERIES, TW

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[3]
FIXTURE_DIR: Final[Path] = Path(__file__).parent / "fixtures" / "sweeper_calibration"

WHITE: Final[str] = "#ffffff"

# ===========================================================================
# 1. Canonical Tailwind table — independent of palette.TW
# ===========================================================================
# Tailwind's default palette, in sRGB hex. Tailwind v4 expresses these same
# shades in OKLCH; the sRGB round-trip differs by at most a couple of units per
# channel, and the hex values below are the ones the palette mapping was
# derived against, so they are what is pinned.
CANONICAL_TAILWIND: Final[dict[str, str]] = {
    "slate-50": "#f8fafc",
    "slate-100": "#f1f5f9",
    "slate-200": "#e2e8f0",
    "slate-300": "#cbd5e1",
    "slate-400": "#94a3b8",
    "slate-500": "#64748b",
    "slate-600": "#475569",
    "slate-700": "#334155",
    "slate-800": "#1e293b",
    "slate-900": "#0f172a",
    "slate-950": "#020617",
    "red-50": "#fef2f2",
    "red-100": "#fee2e2",
    "red-200": "#fecaca",
    "red-300": "#fca5a5",
    "red-400": "#f87171",
    "red-500": "#ef4444",
    "red-600": "#dc2626",
    "red-700": "#b91c1c",
    "red-800": "#991b1b",
    "red-900": "#7f1d1d",
    "red-950": "#450a0a",
    "orange-400": "#fb923c",
    "orange-500": "#f97316",
    "orange-600": "#ea580c",
    "orange-700": "#c2410c",
    "amber-50": "#fffbeb",
    "amber-100": "#fef3c7",
    "amber-200": "#fde68a",
    "amber-400": "#fbbf24",
    "amber-500": "#f59e0b",
    "amber-600": "#d97706",
    "amber-700": "#b45309",
    "amber-800": "#92400e",
    "yellow-400": "#facc15",
    "yellow-500": "#eab308",
    "yellow-600": "#ca8a04",
    "yellow-700": "#a16207",
    "yellow-800": "#854d0e",
    "green-400": "#4ade80",
    "green-500": "#22c55e",
    "green-600": "#16a34a",
    "green-700": "#15803d",
    "green-800": "#166534",
    "lime-50": "#f7fee7",
    "emerald-50": "#ecfdf5",
    "emerald-100": "#d1fae5",
    "emerald-500": "#10b981",
    "emerald-600": "#059669",
    "emerald-700": "#047857",
    "teal-50": "#f0fdfa",
    "teal-500": "#14b8a6",
    "teal-600": "#0d9488",
    "teal-700": "#0f766e",
    "cyan-50": "#ecfeff",
    "cyan-100": "#cffafe",
    "cyan-400": "#22d3ee",
    "cyan-500": "#06b6d4",
    "cyan-600": "#0891b2",
    "cyan-700": "#0e7490",
    "sky-50": "#f0f9ff",
    "yellow-50": "#fefce8",
    "sky-100": "#e0f2fe",
    "sky-200": "#bae6fd",
    "sky-500": "#0ea5e9",
    "sky-600": "#0284c7",
    "sky-700": "#0369a1",
    "blue-50": "#eff6ff",
    "blue-100": "#dbeafe",
    "blue-600": "#2563eb",
    "blue-700": "#1d4ed8",
    "blue-800": "#1e40af",
    "violet-50": "#f5f3ff",
    "violet-100": "#ede9fe",
    "violet-600": "#7c3aed",
    "violet-700": "#6d28d9",
    "purple-700": "#7e22ce",
    "purple-800": "#6b21a8",
    "fuchsia-600": "#c026d3",
    "fuchsia-700": "#a21caf",
    "pink-50": "#fdf2f8",
    "pink-400": "#f472b6",
    "pink-500": "#ec4899",
    "rose-50": "#fff1f2",
    "orange-50": "#fff7ed",
    "red-50": "#fef2f2",
    "indigo-50": "#eef2ff",
    "purple-50": "#faf5ff",
    # Reflex dark mode (2026-12-17)
    "amber-950": "#451a03",
    "blue-200": "#bfdbfe",
    "blue-400": "#60a5fa",
    "blue-900": "#1e3a8a",
    "blue-950": "#172554",
    "cyan-200": "#a5f3fc",
    "cyan-900": "#164e63",
    "cyan-950": "#083344",
    "emerald-200": "#a7f3d0",
    "emerald-400": "#34d399",
    "emerald-900": "#064e3b",
    "emerald-950": "#022c22",
    "indigo-950": "#1e1b4b",
    "lime-950": "#1a2e05",
    "orange-950": "#431407",
    "pink-950": "#500724",
    "purple-950": "#3b0764",
    "rose-800": "#9f1239",
    "rose-950": "#4c0519",
    "sky-300": "#7dd3fc",
    "sky-400": "#38bdf8",
    "sky-950": "#082f49",
    "teal-950": "#042f2e",
    "violet-200": "#ddd6fe",
    "violet-400": "#a78bfa",
    "violet-900": "#4c1d95",
    "violet-950": "#2e1065",
    "yellow-950": "#422006",
}

TW_KEY_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z]+-(50|[1-9]00|950)$")


def test_tw_is_a_final_mapping() -> None:
    annotation = palette.__annotations__["TW"]
    assert "Final" in str(annotation)
    assert "Mapping[str, str]" in str(annotation)


def test_tw_keys_have_tailwind_shape() -> None:
    bad = [key for key in TW if not TW_KEY_RE.match(key)]
    assert bad == [], f"keys are not <family>-<step>: {bad}"


def test_every_tw_shade_is_genuine() -> None:
    """Each ``TW`` entry appears in the canonical table at the same value."""
    missing = sorted(key for key in TW if key not in CANONICAL_TAILWIND)
    assert missing == [], f"not Tailwind shade names: {missing}"
    wrong = {
        key: (value, CANONICAL_TAILWIND[key])
        for key, value in TW.items()
        if value.lower() != CANONICAL_TAILWIND[key]
    }
    assert wrong == {}, f"value does not match the canonical shade: {wrong}"


def test_tw_values_are_lowercase_six_digit_hex() -> None:
    bad = [v for v in TW.values() if not re.fullmatch(r"#[0-9a-f]{6}", v)]
    assert bad == [], f"not lowercase 6-digit hex: {bad}"


def test_neutral_ramp_is_slate_only() -> None:
    """Constraint: slate is the neutral ramp. No other grey family may appear."""
    forbidden = {"gray", "zinc", "neutral", "stone"}
    present = {key.split("-")[0] for key in TW} & forbidden
    assert present == set(), f"non-slate grey families present: {present}"


# ===========================================================================
# 2. Exports
# ===========================================================================
def test_palette_imports_nothing_heavy() -> None:
    """The module must stay importable by both stacks and by the tests."""
    source = (REPO_ROOT / "helao/ui/shared/palette.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported <= {"typing"}, f"palette.py must be stdlib-only, got {imported}"


def test_series_has_ten_entries_in_the_pinned_order() -> None:
    assert len(SERIES) == 10
    assert SERIES == (
        TW["red-600"],
        TW["blue-600"],
        TW["green-600"],
        TW["orange-600"],
        TW["violet-600"],
        TW["amber-800"],
        TW["pink-500"],
        TW["slate-500"],
        TW["cyan-600"],
        TW["fuchsia-600"],
    )


def test_the_two_nudged_series_slots() -> None:
    assert SERIES[3] == TW["orange-600"] == "#ea580c"
    assert SERIES[6] == TW["pink-500"] == "#ec4899"


def test_both_pinks_exist_for_their_separate_roles() -> None:
    """``pink-500`` is SERIES[6]; ``pink-400`` is the ``#FF69B4`` marker swatch.

    Neither supersedes the other. An executor reading the nudge note and
    deleting ``pink-400`` breaks the marker mapping, which is why this is
    asserted rather than only documented.
    """
    assert TW["pink-400"] == "#f472b6"
    assert TW["pink-500"] == "#ec4899"
    assert palette.MARKER_SWATCH_5 == TW["pink-400"]
    assert SERIES[6] == TW["pink-500"]
    assert palette.MARKER_SWATCH_5 not in SERIES


def test_marker_swatches() -> None:
    assert palette.MARKER_SWATCHES == (
        TW["red-600"],
        TW["blue-700"],
        TW["green-500"],
        TW["amber-500"],
        TW["pink-400"],
    )


def test_condition_markers_avoid_the_pstat_line_hues() -> None:
    assert len(set(palette.CONDITION_MARKERS)) == len(palette.CONDITION_MARKERS)
    assert not set(palette.CONDITION_MARKERS) & set(SERIES[:4])


def test_semantic_button_constants() -> None:
    assert palette.BUTTON_PRIMARY_BG == TW["sky-700"]
    assert palette.BUTTON_SUCCESS_BG == TW["green-700"]
    assert palette.BUTTON_WARNING_BG == TW["amber-700"]
    assert palette.BUTTON_DANGER_BG == TW["red-700"]
    assert palette.BUTTON_LABEL == WHITE


def test_warning_text_is_amber_700_not_600() -> None:
    assert palette.WARNING_TEXT == TW["amber-700"]
    assert palette.WARNING_TEXT != CANONICAL_TAILWIND["amber-600"]


def test_two_muted_text_roles_keyed_by_surface() -> None:
    assert palette.MUTED_TEXT_ON_WHITE == TW["slate-500"]
    assert palette.MUTED_TEXT_ON_PANEL == TW["slate-600"]
    assert palette.MUTED_TEXT_ON_WHITE != palette.MUTED_TEXT_ON_PANEL


# The 22 CSS custom properties ``xy-client.js`` reads, transcribed from the
# bundled client into *this* file. Authored separately from ``CHART_CHROME`` for
# the same reason as :data:`CANONICAL_TAILWIND`: a subset check against the set
# the palette itself supplies would reduce to ``assert set(d) <= set(d)``. With
# the list held here, a mistyped variable name — which the browser accepts in
# silence and simply resolves nowhere — fails a test instead of shipping.
XY_CHART_VARS: Final[frozenset[str]] = frozenset(
    {
        "--chart-annotation-text",
        "--chart-axis",
        "--chart-badge-bg",
        "--chart-badge-text",
        "--chart-bg",
        "--chart-crosshair",
        "--chart-cursor",
        "--chart-cursor-pan",
        "--chart-focus",
        "--chart-grid",
        "--chart-legend-bg",
        "--chart-modebar-active",
        "--chart-modebar-bg",
        "--chart-modebar-focus",
        "--chart-selection",
        "--chart-selection-fill",
        "--chart-text",
        "--chart-tick-label-max-width",
        "--chart-tooltip-bg",
        "--chart-tooltip-text",
        "--chart-zoom-selection",
        "--chart-zoom-selection-fill",
    }
)

# Three of the 22 hold something other than a colour, and assigning a colour to
# any of them breaks a working feature rather than failing to theme one.
NON_COLOUR_CHART_VARS: Final[frozenset[str]] = frozenset(
    {
        "--chart-cursor",  # `cursor: var(--chart-cursor, crosshair)` — a keyword
        "--chart-cursor-pan",  # `cursor: var(--chart-cursor-pan, grab)` — a keyword
        "--chart-tick-label-max-width",  # `min(var(--…, Npx))` — a length
    }
)


def test_chart_chrome_names_are_all_read_by_xy() -> None:
    """No ``CHART_CHROME`` key may be a name ``xy-client.js`` never looks up.

    An unread custom property is a *silent* no-op: the ``:root`` block still
    parses, the page still renders, and the chart simply keeps the JS fallback.
    Nothing in either stack notices.
    """
    unread = set(palette.CHART_CHROME) - XY_CHART_VARS
    assert unread == set(), f"CHART_CHROME sets properties xy never reads: {unread}"


def test_chart_chrome_omits_the_three_non_colour_vars() -> None:
    """The regression guard against "completing the set".

    ``CHART_CHROME`` covers 19 of 22, and the three left out are left out
    *because they are not colours* — two CSS cursor keywords and a length. A
    later edit that fills the gap for symmetry would drop the pan tool's grab
    cursor and unclamp the tick labels, and neither failure surfaces anywhere:
    the properties are syntactically fine, they just no longer mean what
    ``cursor:`` and ``min()`` need them to mean.
    """
    intruders = set(palette.CHART_CHROME) & NON_COLOUR_CHART_VARS
    assert intruders == set(), (
        f"{sorted(intruders)} hold CSS keywords/lengths, not colours — setting "
        f"them to a colour breaks the feature instead of theming it"
    )
    assert set(palette.CHART_CHROME) == XY_CHART_VARS - NON_COLOUR_CHART_VARS
    assert len(palette.CHART_CHROME) == 19


def test_chart_chrome_values() -> None:
    assert palette.CHART_CHROME == {
        "--chart-bg": palette.SURFACE_WHITE,
        "--chart-grid": TW["slate-300"],
        "--chart-axis": TW["slate-400"],
        "--chart-text": TW["slate-700"],
        "--chart-annotation-text": TW["slate-700"],
        "--chart-tooltip-bg": "rgba(30, 41, 59, 0.95)",
        "--chart-tooltip-text": WHITE,
        "--chart-badge-bg": "rgba(30, 41, 59, 0.95)",
        "--chart-badge-text": WHITE,
        "--chart-crosshair": "rgba(15, 23, 42, 0.42)",
        "--chart-legend-bg": TW["slate-100"],
        "--chart-modebar-bg": WHITE,
        "--chart-modebar-active": TW["slate-100"],
        "--chart-focus": TW["sky-600"],
        "--chart-modebar-focus": TW["sky-600"],
        "--chart-selection": TW["sky-600"],
        "--chart-selection-fill": "rgba(2, 132, 199, 0.12)",
        "--chart-zoom-selection": TW["sky-700"],
        "--chart-zoom-selection-fill": "rgba(3, 105, 161, 0.12)",
    }


def test_chart_bg_matches_the_bokeh_plot_area() -> None:
    """The Reflex chart canvas and the Bokeh plot area are the same surface.

    This is the parity claim the whole change exists for: the Bokeh figures take
    their background from ``HELAO_THEME``'s ``Plot.background_fill_color``, and
    while ``--chart-bg`` sat at xy's own fallback the two stacks disagreed about
    the plot interior.
    """
    assert palette.CHART_CHROME["--chart-bg"] == palette.SURFACE_WHITE


def test_chart_crosshair_is_the_xy_default_made_palette_sourced() -> None:
    """``rgba(15, 23, 42, .42)`` is what ``xy-client.js`` already falls back to.

    ``slate-900`` *is* ``rgb(15, 23, 42)``, so this entry changes no pixel — it
    moves the value from a hardcoded fallback in a vendored JS bundle to the
    palette, where a later shade edit carries it along.
    """
    assert palette.CHART_CHROME["--chart-crosshair"] == "rgba(15, 23, 42, 0.42)"
    assert TW["slate-900"] == "#0f172a"  # == rgb(15, 23, 42)


def test_red_ramp() -> None:
    """Shape of the ramp: length, endpoints, hex form, monotonic darkening.

    Written against ``RAMP_START``/``RAMP_END`` rather than named shades. It
    previously pinned ``red-100`` literally, which meant the shade had to be
    edited in two places to move the ramp -- and this test asserts *structure*,
    so which shade sits at the end is not its business. Whether that shade is
    visible is ``test_every_red_ramp_step_clears_the_trace_floor``'s business;
    this test passing while the ramp was invisible is exactly why that one exists.
    """
    assert palette.red_ramp(1) == (palette.RAMP_START,)
    ramp = palette.red_ramp(2)
    assert ramp == (palette.RAMP_START, palette.RAMP_END)
    ramp = palette.red_ramp(5)
    assert len(ramp) == 5
    assert ramp[0] == palette.RAMP_START
    assert ramp[-1] == palette.RAMP_END
    assert all(re.fullmatch(r"#[0-9a-f]{6}", step) for step in ramp)
    # monotonically darkening: start -> end falls in every channel
    lums = [_luminance(step) for step in palette.red_ramp(12)]
    assert lums == sorted(lums, reverse=True)
    with pytest.raises(ValueError):
        palette.red_ramp(0)


# ===========================================================================
# 3. Contrast matrix, under pinned arithmetic
# ===========================================================================
# Two implementers must produce the same numbers, so the constants are fixed
# rather than left to choice.
SRGB_LINEARIZATION_THRESHOLD: Final[float] = 0.04045
D65_WHITE_POINT: Final[tuple[float, float, float]] = (0.95047, 1.0, 1.08883)
LAB_F_CUTOFF: Final[float] = 0.008856


def _channels(hex_color: str) -> tuple[int, int, int]:
    raw = hex_color.lstrip("#")
    return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))


def _linearize(channel: int) -> float:
    c = channel / 255.0
    if c <= SRGB_LINEARIZATION_THRESHOLD:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def _luminance(hex_color: str) -> float:
    r, g, b = (_linearize(c) for c in _channels(hex_color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(a: str, b: str) -> float:
    """WCAG 2.x relative-luminance contrast ratio."""
    la, lb = _luminance(a), _luminance(b)
    lighter, darker = max(la, lb), min(la, lb)
    return (lighter + 0.05) / (darker + 0.05)


def _lab(hex_color: str) -> tuple[float, float, float]:
    r, g, b = (_linearize(c) for c in _channels(hex_color))
    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / D65_WHITE_POINT[0]
    y = (0.2126729 * r + 0.7151522 * g + 0.0721750 * b) / D65_WHITE_POINT[1]
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / D65_WHITE_POINT[2]

    def f(t: float) -> float:
        return t ** (1 / 3) if t > LAB_F_CUTOFF else 7.787 * t + 16 / 116

    fx, fy, fz = f(x), f(y), f(z)
    return (116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz))


def delta_e_76(a: str, b: str) -> float:
    """CIE76 ``ΔE*ab`` — a perceptual distance, not a luminance ratio."""
    return math.dist(_lab(a), _lab(b))


# Role floors. Contrast resolves by role, not by one uniform value: a uniform
# 3:1 is arithmetically unsatisfiable by this mapping and is also the wrong
# rule, since WCAG 3:1 is a threshold for text and interactive components, not
# for a 1px data stroke.
FLOOR_BODY_TEXT: Final[float] = 4.5
FLOOR_HEADING_TEXT: Final[float] = 3.0
FLOOR_CONTROL: Final[float] = 3.0
FLOOR_TRACE: Final[float] = 2.0
FLOOR_SURFACE: Final[float] = 1.20
FLOOR_DELTA_E: Final[float] = 15.0

# "Never lower a floor" and "the palette test is green with zero skips" are only
# compatible through an explicit registry of accepted exceptions carrying each
# pair's *measured* value. A later change that degrades contrast still fails
# loudly, because the pinned measurement moves.
#
# Currently **empty**, and that is the intended end state. The one entry it held
# was the "Non-queued" plan panel: sky-200 is the nearest shade to the original
# #AED6F1 but measures 1.12 against the surface floor. Rather than carry a
# standing exception, the panel was lifted one step to sky-100 (1.29). An empty
# registry is a stronger gate than a populated one — every pair now meets its
# floor on its own merits, so any future entry is a deliberate, reviewable act
# rather than a value inherited from a prior compromise.
ACCEPTED_CONTRAST_EXCEPTIONS: Final[dict[tuple[str, str], float]] = {}

PANEL: Final[str] = "slate-300"

# --- published matrix, 2 dp -------------------------------------------------
# Every SERIES entry against the panel surface and against white.
TRACE_ROWS: Final[dict[str, tuple[float, float]]] = {
    "red-600": (3.25, 4.83),
    "blue-600": (3.48, 5.17),
    "green-600": (2.22, 3.30),
    "orange-600": (2.40, 3.56),
    "violet-600": (3.84, 5.70),
    "amber-800": (4.78, 7.09),
    "pink-500": (2.38, 3.53),
    "slate-500": (3.21, 4.76),
    "cyan-600": (2.48, 3.68),
    "fuchsia-600": (3.17, 4.71),
}

# Adjacent SERIES pairs plus the wrap-around.
DELTA_E_ROWS: Final[dict[tuple[str, str], float]] = {
    ("red-600", "blue-600"): 126.00,
    ("blue-600", "green-600"): 139.86,
    ("green-600", "orange-600"): 111.79,
    ("orange-600", "violet-600"): 144.18,
    ("violet-600", "amber-800"): 126.96,
    ("amber-800", "pink-500"): 66.36,
    ("pink-500", "slate-500"): 69.94,
    ("slate-500", "cyan-600"): 24.14,
    ("cyan-600", "fuchsia-600"): 101.61,
    ("fuchsia-600", "red-600"): 102.76,
}

HEADING_ROWS: Final[dict[tuple[str, str], float]] = {
    ("red-600", "slate-300"): 3.25,  # banner + section-header titles
    ("sky-700", "slate-300"): 4.00,  # data-browser header
}

BODY_TEXT_ROWS: Final[dict[tuple[str, str], float]] = {
    ("slate-500", "white"): 4.76,  # muted text on white
    ("slate-600", "slate-300"): 5.10,  # muted text on the panel
    ("slate-600", "white"): 7.58,  # /logs DEBUG rows (REFLEX_MUTED_TEXT)
    ("amber-700", "white"): 5.02,  # warning text
    ("amber-700", "slate-50"): 4.80,  # the cell that makes 2 dp matter
    ("slate-900", "white"): 17.85,  # body text
    ("slate-900", "amber-200"): 14.33,  # param-input text on its amber block
    ("slate-700", "white"): 10.35,  # chart text
    ("red-600", "white"): 4.83,  # modified-param text
    ("red-700", "white"): 6.47,  # data-browser failure text
    ("sky-700", "white"): 5.93,  # data-browser header on white
}

# The four semantic button surfaces (plus ESTOP) against their container.
BUTTON_SURFACE_ROWS: Final[dict[tuple[str, str], float]] = {
    ("sky-700", "slate-300"): 4.00,  # primary
    ("green-700", "slate-300"): 3.38,  # success
    ("amber-700", "slate-300"): 3.38,  # warning
    ("red-700", "slate-300"): 4.36,  # danger
    ("red-900", "slate-300"): 6.75,  # ESTOP
}

# White label text on each button surface, declared as a first-class row class:
# its omission is how an amber-600 label at 3.19 slipped past two reviews.
BUTTON_LABEL_ROWS: Final[dict[tuple[str, str], float]] = {
    ("white", "sky-700"): 5.93,
    ("white", "green-700"): 5.02,
    ("white", "amber-700"): 5.02,
    ("white", "red-700"): 6.47,
    ("white", "red-900"): 10.02,
}

SURFACE_ROWS: Final[dict[tuple[str, str], float]] = {
    # The page canvas against the panels sitting on it. This is the pair that
    # regressed: pointing both at slate-300 made every section panel vanish.
    ("slate-50", "slate-300"): 1.42,
    ("slate-300", "white"): 1.48,
    ("amber-200", "white"): 1.25,
    ("sky-100", "slate-300"): 1.29,  # was sky-200 at 1.12, below the floor
    # The section border, against everything it can sit between. Both sides of
    # the line are declared for each panel it outlines, because the border has
    # panel on one side and canvas on the other and has to be visible against
    # both -- one row would only prove half of it.
    ("slate-400", "slate-300"): 1.73,  # section border on the panel
    ("slate-400", "slate-50"): 2.45,  # ... and against the page behind it
    ("slate-400", "sky-100"): 2.23,  # ... on the non-queued plan panel
    # The aligners' two dark panels take their own darker border: slate-400 is
    # *lighter* than these, so on them it would read as a highlight.
    ("slate-800", "teal-600"): 3.91,
    ("slate-800", "yellow-700"): 2.97,
}

# --- Reflex functional-section colour --------------------------------------
# Text on each of the six Reflex route tints. Both columns are declared for
# every tint rather than only the worst one, because "muted text moved to
# slate-600" is a claim about all five surfaces and the margins are narrow
# enough that guessing which cells fail does not work: slate-500 fails on
# violet-50 (4.34) and sky-50 (4.46) but passes on slate-50 (4.55), amber-50
# (4.59) and emerald-50 (4.52) -- the last by 0.02. Only a complete row set
# separates those, and only slate-600 clears every one of them by a margin
# (6.91-7.31) rather than by a rounding error.
PAGE_TINT_TEXT_ROWS: Final[dict[tuple[str, str], float]] = {
    ("slate-900", "slate-50"): 17.06,  # index
    ("slate-600", "slate-50"): 7.24,
    ("slate-900", "sky-50"): 16.75,  # /live
    ("slate-600", "sky-50"): 7.11,
    ("slate-900", "violet-50"): 16.28,  # /action
    ("slate-600", "violet-50"): 6.91,
    ("slate-900", "amber-50"): 17.22,  # /operator
    ("slate-600", "amber-50"): 7.31,
    ("slate-900", "emerald-50"): 16.95,  # /browser
    ("slate-600", "emerald-50"): 7.19,
    ("slate-900", "rose-50"): 16.25,  # /control
    ("slate-600", "rose-50"): 6.90,
    ("slate-900", "lime-50"): 17.25,  # /composition
    ("slate-600", "lime-50"): 7.32,
    ("slate-900", "cyan-50"): 17.16,  # /uvvis
    ("slate-600", "cyan-50"): 7.28,
    ("slate-900", "teal-50"): 17.12,  # /xafs
    ("slate-600", "teal-50"): 7.27,
    ("slate-900", "yellow-50"): 17.26,  # /xrds
    ("slate-600", "yellow-50"): 7.33,
    ("slate-900", "orange-50"): 16.81,  # /retire
    ("slate-600", "orange-50"): 7.14,
    ("slate-900", "red-50"): 16.32,  # /quarantine
    ("slate-600", "red-50"): 6.93,
    ("slate-900", "indigo-50"): 15.97,  # /logs
    ("slate-600", "indigo-50"): 6.78,
    ("slate-900", "pink-50"): 16.35,  # /group
    ("slate-600", "pink-50"): 6.94,
    ("slate-900", "blue-50"): 16.40,  # /runners
    ("slate-600", "blue-50"): 6.96,
    ("slate-900", "purple-50"): 16.64,  # /versions
    ("slate-600", "purple-50"): 7.06,
}

# The shade slate-600 replaced, kept as a measurement rather than a comment.
# Three of these cells fail the body floor outright and a fourth clears it by 0.02,
# which together are what make the migration mandatory rather than cosmetic. If
# a later Tailwind revision moved slate-500 enough to change that, this says so.
SLATE_500_ON_TINT_ROWS: Final[dict[tuple[str, str], float]] = {
    ("slate-500", "rose-50"): 4.33,  # /control -- a third failing surface
    ("slate-500", "orange-50"): 4.48,  # /retire
    ("slate-500", "red-50"): 4.35,  # /quarantine
    ("slate-500", "indigo-50"): 4.26,  # /logs
    ("slate-500", "slate-50"): 4.55,
    ("slate-500", "sky-50"): 4.46,
    ("slate-500", "violet-50"): 4.34,
    ("slate-500", "amber-50"): 4.59,
    ("slate-500", "emerald-50"): 4.52,
    ("slate-500", "lime-50"): 4.60,
    ("slate-500", "cyan-50"): 4.57,
    ("slate-500", "teal-50"): 4.56,
    ("slate-500", "yellow-50"): 4.60,
    ("slate-500", "pink-50"): 4.36,  # /group
    ("slate-500", "blue-50"): 4.37,  # /runners
    ("slate-500", "purple-50"): 4.43,  # /versions
}

# Each table's header text on its own header background. Body-floor rows: a
# column header is body-sized text.
#
# ``blue-700`` appears here *and* as MARKER_SWATCH_2, deliberately, the same way
# both pinks exist for separate roles. Neither supersedes the other and neither
# may be deleted on the grounds that the other exists.
REFLEX_HEADER_ROWS: Final[dict[tuple[str, str], float]] = {
    ("violet-700", "violet-100"): 5.98,  # Sequences
    ("blue-700", "blue-100"): 5.49,  # Experiments
    ("cyan-700", "cyan-100"): 4.79,  # Actions
    ("slate-700", "slate-100"): 9.45,  # Servers
    ("emerald-700", "emerald-100"): 4.84,  # data browser
}

# Each table's 3px left border against its worst-case page tint. A border is a
# non-text graphical object, so the 3:1 control floor applies, not 4.5. Every
# one of the five is worst on indigo-50, the darkest tint (/logs; violet-50 was
# before it), so that is the background that needs declaring -- the brighter
# tints are strictly easier. cyan-600 is the tightest cell, 3.29.
REFLEX_BORDER_ROWS: Final[dict[tuple[str, str], float]] = {
    ("violet-600", "rose-50"): 5.19,
    ("blue-600", "rose-50"): 4.70,
    ("cyan-600", "rose-50"): 3.35,  # the tightest cell in the whole design
    ("slate-600", "rose-50"): 6.90,
    ("emerald-600", "rose-50"): 3.43,
    # indigo-50 (/logs) is darker than rose-50 for every hue, so it is the
    # worst tint now; the rose-50 rows above stay as the earlier measurement.
    ("violet-600", "indigo-50"): 5.10,
    ("blue-600", "indigo-50"): 4.62,
    ("cyan-600", "indigo-50"): 3.29,
    ("slate-600", "indigo-50"): 6.78,
    ("emerald-600", "indigo-50"): 3.37,
}


# --- xy chart surfaces ------------------------------------------------------
# Everything the plot interior paints, measured against `--chart-bg`, which is
# the one background all of it sits on. Keyed by CHART_CHROME *variable name*
# rather than by shade name, so a row tracks the role even if the shade behind
# it moves, and pinned with the floor that role answers to — the roles here span
# three different floors, which is why the floor is a column rather than one
# value for the whole table.
#
# Floors, and why each is the right one:
#
# * Gridlines are `FLOOR_SURFACE` (1.20), not a text or control floor. A
#   gridline's job is to be *findable* against the canvas while staying quieter
#   than every trace drawn over it; that is the same "two neighbouring surfaces
#   must not collapse into one" question `SURFACE_ROWS` asks, and `slate-300`
#   answers it at the same 1.48 it gives the Bokeh panel against white. Holding
#   a 1px reference line to the 4.5 body floor would force it up past the data.
# * Axis lines are `FLOOR_TRACE` (2.0). An axis is a stroke that carries meaning
#   — it is the frame the reader measures against, not backdrop — so it sits
#   with the traces rather than with the surfaces, one step darker at
#   `slate-400`.
# * Selection, zoom-band and focus borders are `FLOOR_CONTROL` (3.0): WCAG's
#   non-text floor for a graphical object that communicates interaction state.
# * `--chart-text` and `--chart-annotation-text` are tick labels and annotation
#   labels — body-sized text, so `FLOOR_BODY_TEXT` (4.5).
#
# `--chart-legend-bg` and `--chart-modebar-active` are deliberately absent; see
# the `CHART_CHROME` docstring. Both measure 1.10 against `--chart-bg` and both
# are faint chrome washes whose content carries the affordance, so neither is a
# surface-boundary row and neither takes an exception.
CHART_SURFACE_ROWS: Final[dict[tuple[str, str], tuple[float, float]]] = {
    ("--chart-grid", "--chart-bg"): (1.48, FLOOR_SURFACE),
    ("--chart-axis", "--chart-bg"): (2.56, FLOOR_TRACE),
    ("--chart-selection", "--chart-bg"): (4.10, FLOOR_CONTROL),
    ("--chart-zoom-selection", "--chart-bg"): (5.93, FLOOR_CONTROL),
    ("--chart-focus", "--chart-bg"): (4.10, FLOOR_CONTROL),
    ("--chart-modebar-focus", "--chart-bg"): (4.10, FLOOR_CONTROL),
    ("--chart-text", "--chart-bg"): (10.35, FLOOR_BODY_TEXT),
    ("--chart-annotation-text", "--chart-bg"): (10.35, FLOOR_BODY_TEXT),
}


def _shade(name: str) -> str:
    return WHITE if name == "white" else TW[name]


def _check(pair: tuple[str, str], published: float, floor: float) -> None:
    fg, bg = pair
    measured = contrast_ratio(_shade(fg), _shade(bg))
    assert measured == pytest.approx(
        published, abs=0.01
    ), f"{fg} on {bg}: published {published:.2f}, measured {measured:.2f}"
    if measured < floor:
        accepted = ACCEPTED_CONTRAST_EXCEPTIONS.get(pair)
        assert accepted is not None, (
            f"{fg} on {bg} is {measured:.2f}, below its {floor} floor, and is "
            f"not in ACCEPTED_CONTRAST_EXCEPTIONS"
        )
        assert accepted == pytest.approx(measured, abs=0.01), (
            f"{fg} on {bg} measures {measured:.2f} but the registry pins "
            f"{accepted:.2f} — contrast has changed since it was accepted"
        )


@pytest.mark.parametrize("shade", sorted(TRACE_ROWS))
def test_trace_contrast(shade: str) -> None:
    on_panel, on_white = TRACE_ROWS[shade]
    _check((shade, PANEL), on_panel, FLOOR_TRACE)
    _check((shade, "white"), on_white, FLOOR_TRACE)


def test_trace_rows_cover_every_series_slot() -> None:
    assert {TW[name] for name in TRACE_ROWS} == set(SERIES)


@pytest.mark.parametrize("pair", sorted(DELTA_E_ROWS))
def test_adjacent_series_are_perceptually_distinct(pair: tuple[str, str]) -> None:
    measured = delta_e_76(TW[pair[0]], TW[pair[1]])
    assert measured == pytest.approx(DELTA_E_ROWS[pair], abs=0.01)
    assert (
        measured >= FLOOR_DELTA_E
    ), f"{pair[0]} and {pair[1]} are ΔE76 {measured:.2f} apart, below {FLOOR_DELTA_E}"


def test_delta_e_rows_are_the_adjacent_pairs_plus_wrap_around() -> None:
    expected = {
        (
            _name_of(SERIES[i]),
            _name_of(SERIES[(i + 1) % len(SERIES)]),
        )
        for i in range(len(SERIES))
    }
    assert set(DELTA_E_ROWS) == expected


def _name_of(value: str) -> str:
    for key, shade in TW.items():
        if shade == value:
            return key
    raise AssertionError(f"{value} is not a TW shade")


@pytest.mark.parametrize("pair", sorted(HEADING_ROWS))
def test_heading_contrast(pair: tuple[str, str]) -> None:
    _check(pair, HEADING_ROWS[pair], FLOOR_HEADING_TEXT)


@pytest.mark.parametrize("pair", sorted(BODY_TEXT_ROWS))
def test_body_text_contrast(pair: tuple[str, str]) -> None:
    _check(pair, BODY_TEXT_ROWS[pair], FLOOR_BODY_TEXT)


@pytest.mark.parametrize("pair", sorted(BUTTON_SURFACE_ROWS))
def test_button_surface_contrast(pair: tuple[str, str]) -> None:
    _check(pair, BUTTON_SURFACE_ROWS[pair], FLOOR_CONTROL)


@pytest.mark.parametrize("pair", sorted(BUTTON_LABEL_ROWS))
def test_button_label_contrast(pair: tuple[str, str]) -> None:
    _check(pair, BUTTON_LABEL_ROWS[pair], FLOOR_BODY_TEXT)


def test_button_label_rows_cover_every_button_surface() -> None:
    surfaces = {surface for surface, _ in BUTTON_SURFACE_ROWS}
    labelled = {surface for _, surface in BUTTON_LABEL_ROWS}
    assert surfaces == labelled, "every button surface needs a declared label row"


@pytest.mark.parametrize("pair", sorted(SURFACE_ROWS))
def test_neighbouring_surface_contrast(pair: tuple[str, str]) -> None:
    _check(pair, SURFACE_ROWS[pair], FLOOR_SURFACE)


@pytest.mark.parametrize("pair", sorted(CHART_SURFACE_ROWS))
def test_chart_surface_contrast(pair: tuple[str, str]) -> None:
    """Every painted part of the plot interior, against the chart background.

    Resolved through ``CHART_CHROME`` rather than through :data:`TW`, so the row
    measures the value the browser will actually receive.
    """
    published, floor = CHART_SURFACE_ROWS[pair]
    fg, bg = (palette.CHART_CHROME[name] for name in pair)
    measured = contrast_ratio(fg, bg)
    assert measured == pytest.approx(published, abs=0.01), (
        f"{pair[0]} ({fg}) on {pair[1]} ({bg}): published {published:.2f}, "
        f"measured {measured:.2f}"
    )
    assert measured >= floor, (
        f"{pair[0]} on {pair[1]} is {measured:.2f}, below its {floor} floor "
        f"(see the floor rationale above CHART_SURFACE_ROWS)"
    )


def test_grid_and_axis_are_distinguishable_from_the_chart_background() -> None:
    """The two roles the Bokeh figures already theme and the Reflex charts did not.

    Named separately from the parametrized rows because "the gridlines are
    visible" is the claim, and it must not be satisfiable by the rows table
    simply losing an entry. The ordering assertion is part of it: the axis has to
    read as *stronger* than the gridlines, or the frame disappears into the mesh.
    """
    chrome = palette.CHART_CHROME
    bg = chrome["--chart-bg"]
    grid = contrast_ratio(chrome["--chart-grid"], bg)
    axis = contrast_ratio(chrome["--chart-axis"], bg)
    assert grid >= FLOOR_SURFACE, f"gridlines are {grid:.2f} on the canvas"
    assert axis >= FLOOR_TRACE, f"axis lines are {axis:.2f} on the canvas"
    assert axis > grid, "the axis must read stronger than the gridlines it frames"


def test_chart_rows_cover_every_interaction_affordance() -> None:
    """Selection, zoom band and both focus rings each carry a declared row.

    Omitting one is exactly how an under-contrast control slips through: the
    palette still looks complete and the missing pair is simply never measured.
    """
    measured = {fg for fg, _ in CHART_SURFACE_ROWS}
    assert {
        "--chart-selection",
        "--chart-zoom-selection",
        "--chart-focus",
        "--chart-modebar-focus",
    } <= measured


def test_no_swatch_rows_are_asserted() -> None:
    """The five marker chips carry no contrast floor and no label row.

    They are ``label=""`` 40x40 swatches whose only job is to match a plotted
    marker hue; a luminance floor against their container would break the very
    correspondence they encode, and there is no label text to carry legibility
    instead. Two earlier drafts got this wrong in opposite directions — the
    control floor (arithmetically false at 1.78/1.53/1.45) and a 4.5 label
    floor (slate-900 fails on two of the five). Neither is asserted.
    """
    declared = (
        set(TRACE_ROWS)
        | {fg for fg, _ in HEADING_ROWS}
        | {fg for fg, _ in BODY_TEXT_ROWS}
        | {fg for fg, _ in BUTTON_SURFACE_ROWS}
        | {bg for _, bg in BUTTON_LABEL_ROWS}
    )
    swatch_only = {"blue-700", "green-500", "amber-500", "pink-400"}
    assert (
        declared & swatch_only == set()
    ), f"swatch-only shades must carry no asserted row: {declared & swatch_only}"


def test_page_and_panel_are_distinct() -> None:
    """The page canvas must not be the same colour as the panels on it.

    A regression guard for a real defect: ``GLOBAL_CSS`` painted ``html``/``body``
    in ``PANEL_BG``, the same value the section panels use. Nothing failed — the
    sweep was clean, every contrast row passed, the pages rendered — but the
    panels were invisible on every visualizer, the operator, and the data
    browser, because a surface against an identical surface has no contrast at
    all. Only looking at a page caught it.

    The pre-palette stack had a recessed-panel hierarchy (white canvas,
    ``#D6DBDF`` panel, white plot area) and this keeps it.
    """
    assert palette.PAGE_BG != palette.PANEL_BG
    ratio = contrast_ratio(palette.PAGE_BG, palette.PANEL_BG)
    assert ratio >= FLOOR_SURFACE, (
        f"page {palette.PAGE_BG} vs panel {palette.PANEL_BG} is {ratio:.2f}:1, "
        f"under the {FLOOR_SURFACE} surface floor — panels will not read as "
        f"separate regions from the canvas behind them"
    )


@pytest.mark.parametrize("pair", sorted(PAGE_TINT_TEXT_ROWS))
def test_page_tint_text_contrast(pair: tuple[str, str]) -> None:
    _check(pair, PAGE_TINT_TEXT_ROWS[pair], FLOOR_BODY_TEXT)


def test_page_tint_rows_cover_every_route_twice() -> None:
    """Both text roles, declared for every route. No tint may go unmeasured."""
    tints = set(palette.REFLEX_PAGE_TINTS.values())
    assert {bg for _, bg in PAGE_TINT_TEXT_ROWS} == tints
    for tint in tints:
        assert ("slate-900", tint) in PAGE_TINT_TEXT_ROWS
        assert (palette.REFLEX_MUTED_TEXT, tint) in PAGE_TINT_TEXT_ROWS


@pytest.mark.parametrize("pair", sorted(SLATE_500_ON_TINT_ROWS))
def test_slate_500_is_measured_on_every_tint(pair: tuple[str, str]) -> None:
    """The shade the Reflex stack moved *away* from, pinned as a measurement.

    Nine of the sixteen tints put ``slate-500`` under the 4.5 body floor, which
    is why ``REFLEX_MUTED_TEXT`` is ``slate-600``.
    Asserting the numbers here means a future edit that reintroduces
    ``slate-500`` cannot claim it was fine, and a Tailwind revision that changed
    the shade enough to matter would surface as a published-value mismatch
    rather than as silently degraded text.
    """
    measured = contrast_ratio(_shade(pair[0]), _shade(pair[1]))
    assert measured == pytest.approx(SLATE_500_ON_TINT_ROWS[pair], abs=0.01)


def test_slate_500_fails_the_body_floor_on_nine_of_the_sixteen_tints() -> None:
    """Exactly nine, and named -- not "at least one".

    A count would pass if the failing set moved to four different tints, and
    the point of the row block above is that *which* surfaces fail is not
    guessable from the shade names. ``rose-50`` joined them when ``/control``
    was added, at 4.33: a sixth route was not going to make the case for
    ``slate-500`` any better, and it did not. ``lime-50`` arrived with
    ``/composition`` at 4.60 and did not join them, which is the other half of
    the same point -- the set is measured, not predicted. ``orange-50`` joined
    them with ``/retire``, at 4.48, ``red-50`` with ``/quarantine``, at 4.35, and
    ``indigo-50`` with ``/logs``, at 4.26. ``pink-50`` joined them with ``/group``, at 4.36, and ``blue-50`` with ``/runners``, at 4.37. ``purple-50`` joined with ``/versions``, at 4.43.
    """
    failing = {
        bg
        for (fg, bg) in SLATE_500_ON_TINT_ROWS
        if contrast_ratio(_shade(fg), _shade(bg)) < FLOOR_BODY_TEXT
    }
    assert failing == {
        "sky-50",
        "violet-50",
        "rose-50",
        "orange-50",
        "red-50",
        "indigo-50",
        "pink-50",
        "blue-50",
        "purple-50",
    }


def test_slate_600_clears_every_tint_by_a_real_margin() -> None:
    """The positive half of the claim: the replacement is not marginal either.

    ``emerald-50`` shows why this matters -- ``slate-500`` "passes" there at 4.52,
    two hundredths above the floor, which is not a margin anyone should ship
    muted text on. ``slate-600`` is at 7.19 on the same surface.
    """
    for tint in set(palette.REFLEX_PAGE_TINTS.values()):
        measured = contrast_ratio(TW[palette.REFLEX_MUTED_TEXT], TW[tint])
        assert measured >= 6.5, f"{palette.REFLEX_MUTED_TEXT} on {tint} is {measured}"


@pytest.mark.parametrize("pair", sorted(REFLEX_HEADER_ROWS))
def test_reflex_table_header_contrast(pair: tuple[str, str]) -> None:
    _check(pair, REFLEX_HEADER_ROWS[pair], FLOOR_BODY_TEXT)


def test_header_rows_cover_every_table_hue() -> None:
    declared = {(text, background) for background, text, _ in _table_hues()}
    assert declared == set(REFLEX_HEADER_ROWS)


@pytest.mark.parametrize("pair", sorted(REFLEX_BORDER_ROWS))
def test_reflex_table_border_contrast(pair: tuple[str, str]) -> None:
    _check(pair, REFLEX_BORDER_ROWS[pair], FLOOR_CONTROL)


def test_border_rows_cover_every_hue_at_its_worst_tint() -> None:
    """Each border is declared against the tint it is *weakest* on.

    Declaring the strongest pair would be the same shape of test and would prove
    nothing: a border only fails where the canvas is darkest.
    """
    tints = sorted(set(palette.REFLEX_PAGE_TINTS.values()))
    for _, _, border in _table_hues():
        worst = min(tints, key=lambda tint: contrast_ratio(TW[border], TW[tint]))
        assert (border, worst) in REFLEX_BORDER_ROWS, (
            f"{border} is weakest on {worst}, which is the pair that has to be "
            f"declared"
        )


def _table_hues() -> tuple[tuple[str, str, str], ...]:
    return tuple(palette.REFLEX_TABLE_HUES.values())


def test_reflex_page_tints_cover_the_shell_routes() -> None:
    """One tint per route, and every route distinct from its neighbours.

    A duplicated tint is the same defect ``test_page_and_panel_are_distinct``
    guards for the Bokeh canvas: nothing fails, every contrast row passes, and
    the signal the colour exists to carry is simply gone.
    """
    from helao.ui.reflex.app import SHELL_ROUTES

    assert set(palette.REFLEX_PAGE_TINTS) == set(SHELL_ROUTES)
    assert len(set(palette.REFLEX_PAGE_TINTS.values())) == len(SHELL_ROUTES)


def test_reflex_page_tint_shades_are_all_in_tw() -> None:
    missing = sorted(v for v in palette.REFLEX_PAGE_TINTS.values() if v not in TW)
    assert missing == [], f"tint names must be TW keys: {missing}"


def test_reflex_table_hue_shades_are_all_in_tw() -> None:
    names = [name for triple in _table_hues() for name in triple]
    assert sorted(n for n in names if n not in TW) == []


def test_reflex_table_hues_are_one_family_each() -> None:
    """A table's background, text and border come from one ramp.

    Mixing families would leave the header and its border reading as two
    unrelated signals rather than one object type.
    """
    for kind, (background, text, border) in palette.REFLEX_TABLE_HUES.items():
        families = {name.split("-")[0] for name in (background, text, border)}
        assert len(families) == 1, f"{kind} spans families {families}"


def test_reflex_table_hues_are_mutually_distinct() -> None:
    assert len({triple[0] for triple in _table_hues()}) == len(
        palette.REFLEX_TABLE_HUES
    )


def test_reflex_page_tint_is_not_the_bokeh_page_bg_constant() -> None:
    """The two canvases are separate constants even where they name a shade.

    ``PAGE_BG`` is the Bokeh page; ``REFLEX_PAGE_TINTS["/"]`` is the Reflex
    index. Both currently resolve to ``slate-50``, which is a coincidence of
    both wanting the faintest neutral -- moving one must not move the other, so
    neither is defined in terms of the other.
    """
    assert palette.PAGE_BG == TW["slate-50"]
    assert palette.REFLEX_PAGE_TINTS["/"] == "slate-50"
    assert isinstance(palette.REFLEX_PAGE_TINTS["/"], str)
    assert not palette.REFLEX_PAGE_TINTS["/"].startswith("#")


def test_reflex_class_helpers_emit_the_declared_utilities() -> None:
    assert (
        palette.reflex_page_class("/live") == "bg-sky-50 dark:bg-sky-950 min-h-screen"
    )
    assert (
        palette.reflex_page_class("/operator")
        == "bg-amber-50 dark:bg-amber-950 min-h-screen"
    )
    assert (
        palette.reflex_header_class("action")
        == "bg-cyan-100 text-cyan-700 dark:bg-cyan-900 dark:text-cyan-200 py-1! h-auto!"
    )
    assert (
        palette.reflex_table_class("action")
        == "border-l-[3px] border-cyan-600 dark:border-cyan-400"
    )
    assert palette.reflex_muted_text_class() == "text-slate-600 dark:text-slate-400"


def test_reflex_page_class_carries_min_h_screen_for_every_route() -> None:
    """Without it the tint stops at the content box and the page reads as two.

    Asserted per route rather than once, because the helper takes the route as
    an argument and a conditional could drop it for one of them.
    """
    for route in palette.REFLEX_PAGE_TINTS:
        assert palette.reflex_page_class(route).endswith(" min-h-screen")


def test_reflex_class_helpers_raise_on_an_unknown_key() -> None:
    """Loudly at build time, rather than an untinted page that looks unfinished."""
    with pytest.raises(KeyError):
        palette.reflex_page_class("/nope")
    with pytest.raises(KeyError):
        palette.reflex_header_class("nope")
    with pytest.raises(KeyError):
        palette.reflex_table_class("nope")


def test_gridjs_header_css_carries_the_browser_hue() -> None:
    """The one CSS rule the Reflex stack needs, pinned to the same two shades.

    It exists because ``rx.data_table`` drops ``class_name`` and gridjs's own
    ``th.gridjs-th`` is unlayered, so a Tailwind utility can reach neither the
    element nor a winning cascade position. Asserting the shades here keeps that
    rule from drifting away from ``REFLEX_TABLE_HUES["browser"]``, which is the
    only reason it is allowed to hold literals at all.
    """
    css = palette.reflex_gridjs_header_css()
    background, text, _ = palette.REFLEX_TABLE_HUES["browser"]
    assert f"background-color: {TW[background]}" in css
    assert f"color: {TW[text]}" in css
    assert TW[background] == "#d1fae5"
    assert TW[text] == "#047857"


def test_gridjs_header_css_outranks_gridjs_on_specificity() -> None:
    """Not on source order, which ``head_components`` does not control.

    gridjs declares ``th.gridjs-th`` (0,1,1) and ``th.gridjs-th-sort:hover``
    (0,2,1). Every selector here adds ``.gridjs-container``, so the resting rule
    is (0,2,1) and the hover rule (0,3,1) -- each strictly above the rule it has
    to beat, whichever stylesheet the browser happens to parse first.
    """
    css = palette.reflex_gridjs_header_css()
    selectors = [part.strip() for part in css.split("{")[0].split(",")]
    assert len(selectors) == 3
    assert all(part.startswith(".gridjs-container ") for part in selectors)
    assert any(":hover" in part for part in selectors)
    assert any(":focus" in part for part in selectors)


def test_gridjs_hover_does_not_reintroduce_a_grey_header() -> None:
    """One declaration block, so hover cannot fall back to gridjs's grey.

    The alternative -- ``emerald-200`` for hover -- measures 4.28 against
    ``emerald-700`` and would need a standing contrast exception, so the resting
    fill is repeated and the pointer cursor carries the affordance.
    """
    css = palette.reflex_gridjs_header_css()
    assert css.count("{") == 1, "hover must share the resting declaration block"
    assert contrast_ratio(TW["emerald-700"], "#a7f3d0") == pytest.approx(4.28, abs=0.01)
    assert contrast_ratio(TW["emerald-700"], "#a7f3d0") < FLOOR_BODY_TEXT


REFLEX_STACK_GLOBS: Final[tuple[str, ...]] = (
    "helao/ui/reflex/**/*.py",
    "helao/deploy/*/servers/reflex/**/*.py",
    "helao/deploy/*/servers/*/reflex/**/*.py",
)


def test_no_muted_slate_500_remains_in_the_reflex_stack() -> None:
    """``text-slate-500`` fails the body floor on two of the five route tints.

    A grep rather than a computed-style check because the failure mode is a
    *source* one: the utility renders perfectly, it is simply too light. Globbed
    so a panel added later cannot reintroduce it, and it names no deployment.
    """
    offenders: list[str] = []
    for pattern in REFLEX_STACK_GLOBS:
        for path in REPO_ROOT.glob(pattern):
            for lineno, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), 1
            ):
                if "text-slate-500" in line:
                    offenders.append(f"{_relative(path)}:{lineno}")
    assert offenders == [], (
        "muted text in the Reflex stack must be text-slate-600; slate-500 is "
        f"4.34 on violet-50, under the 4.5 body floor:\n  " + "\n  ".join(offenders)
    )


def test_the_reflex_stack_glob_actually_matches_files() -> None:
    """A guard on the guard: a typo'd glob makes the sweep above vacuous."""
    for pattern in REFLEX_STACK_GLOBS:
        assert list(REPO_ROOT.glob(pattern)), f"{pattern} matched nothing"


#: Reflex components on which Radix ``size`` is a *font* size. The distinction
#: matters: on ``rx.button``/``rx.select``/``rx.input`` the same keyword is a
#: component token driving padding and control height, so it is deliberately
#: not swept -- shrinking one would change control geometry, not type size.
REFLEX_TEXT_COMPONENTS: Final[frozenset[str]] = frozenset(
    {
        "rx.text",
        "rx.heading",
        "rx.table.cell",
        "rx.table.column_header_cell",
        "rx.code",
        "rx.badge",
    }
)

#: Radix's text scale is 12/14/16/18/20/24px for sizes 1-6, so ``"1"`` is
#: exactly the 12px floor and there is nothing legal below it.
REFLEX_MIN_TEXT_SIZE: Final[int] = 1


def _dotted_call_name(node: ast.expr) -> str | None:
    """Return ``rx.table.cell`` for the callee of such a call, else ``None``."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def test_no_reflex_text_size_is_below_the_12px_floor() -> None:
    """No text-bearing Reflex component may carry a ``size`` under ``"1"``.

    The floor is enforced rather than trusted, because the failure is invisible
    from the source: ``size="0"`` is not an error Reflex raises, it just renders
    below the 12px the type scale bottoms out at. AST-driven so each ``size`` is
    attributed to the component that owns it -- a grep cannot tell a multi-line
    ``rx.text(..., size="1")`` from an ``rx.button(..., size="1")`` and would
    police the buttons this deliberately leaves alone.
    """
    offenders: list[str] = []
    seen = 0
    for pattern in REFLEX_STACK_GLOBS:
        for path in sorted(REPO_ROOT.glob(pattern)):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name = _dotted_call_name(node.func)
                if name not in REFLEX_TEXT_COMPONENTS:
                    continue
                for kw in node.keywords:
                    if kw.arg != "size":
                        continue
                    if not isinstance(kw.value, ast.Constant) or not isinstance(
                        kw.value.value, str
                    ):
                        # A Var-driven size cannot be checked statically; the
                        # floor then has to be argued at the call site.
                        continue
                    seen += 1
                    where = f"{_relative(path)}:{kw.value.lineno}"
                    if not kw.value.value.isdigit():
                        offenders.append(f"{where} {name} size={kw.value.value!r}")
                    elif int(kw.value.value) < REFLEX_MIN_TEXT_SIZE:
                        offenders.append(f"{where} {name} size={kw.value.value!r}")
    assert offenders == [], (
        f'Radix size "{REFLEX_MIN_TEXT_SIZE}" is the 12px floor of the text '
        "scale; nothing may render smaller:\n  " + "\n  ".join(offenders)
    )
    assert seen, "swept no text-component size= at all, so this proves nothing"


def test_gridjs_header_css_trims_vertical_padding_only() -> None:
    """The header's height complaint is fixed here, and only vertically.

    gridjs's own ``th.gridjs-th`` sets ``14px``, measured as a 52.5px header row
    against 49px body rows. This rule is the only thing that can override it (a
    utility loses to unlayered CSS; see the function's docstring), so the padding
    has to ride along with the hue.

    The shorthand is asserted *absent*: ``padding: 4px`` would collapse gridjs's
    24px horizontal padding too, narrowing every column -- a change nobody asked
    for and one no colour test would have caught.
    """
    css = palette.reflex_gridjs_header_css()
    pad = palette.GRIDJS_HEADER_PAD_Y
    assert f"padding-top: {pad}" in css
    assert f"padding-bottom: {pad}" in css
    assert re.search(r"[;{]\s*padding:", css) is None, "must not use the shorthand"
    assert "padding-left" not in css and "padding-right" not in css


# --- typefaces -------------------------------------------------------------
#: The CSS generic font families. A stack ending in one of these is guaranteed
#: to resolve to *something* the browser has locally; a stack ending in a named
#: family is not. https://drafts.csswg.org/css-fonts-4/#generic-font-families
CSS_GENERIC_FAMILIES = frozenset(
    {
        "serif",
        "sans-serif",
        "monospace",
        "cursive",
        "fantasy",
        "system-ui",
        "ui-serif",
        "ui-sans-serif",
        "ui-monospace",
        "ui-rounded",
        "math",
        "emoji",
        "fangsong",
    }
)


def _stack_entries(stack: str) -> list[str]:
    """Split a ``font-family`` value into its families, unquoted."""
    return [entry.strip().strip("\"'") for entry in stack.split(",")]


@pytest.mark.parametrize(
    "name",
    ["UI_FONT_STACK", "INPUT_FONT_STACK", "UI_FONT_FALLBACK", "INPUT_FONT_FALLBACK"],
)
def test_font_stacks_end_in_a_generic_family(name: str) -> None:
    """**The offline guarantee, and the reason it is a construction not a check.**

    Stations frequently run with no route to the internet, so both ``@import``
    lines can simply fail — and a failed ``@import`` means only that the first
    family in a stack is unavailable, which is the case CSS fallback already
    exists for. That makes the *last* entry the promise: a generic family always
    resolves to something installed, a named one does not.

    Asserted rather than trusted because the failure mode is invisible from the
    source. An editor who appends a favourite face, or trims the tail as
    "redundant", leaves every offline station rendering in whatever the
    browser's last-resort font happens to be — on the machine where the edit was
    made, with the webfont cached, nothing looks wrong at all.
    """
    stack = getattr(palette, name)
    entries = _stack_entries(stack)
    assert len(entries) >= 2, f"{name} has no fallback at all: {stack!r}"
    assert entries[-1] in CSS_GENERIC_FAMILIES, (
        f"{name} ends in {entries[-1]!r}, which is a named family. The last "
        f"entry must be one of the CSS generics or an offline station has no "
        f"guaranteed font: {stack!r}"
    )


def test_the_two_font_roles_are_different_stacks() -> None:
    """A single stack for both roles would silently drop the input/UI split."""
    assert palette.UI_FONT_STACK != palette.INPUT_FONT_STACK
    assert _stack_entries(palette.UI_FONT_STACK)[-1] == "sans-serif"
    assert _stack_entries(palette.INPUT_FONT_STACK)[-1] == "monospace"


def test_each_stack_leads_with_the_family_its_import_provides() -> None:
    """The webfont's own family name, which is not always the obvious one.

    ``iosevka.css`` names its faces ``Iosevka Web``; a stack asking only for
    ``Iosevka`` ignores the webfont entirely and falls through to
    ``ui-monospace`` — except on a machine with Iosevka installed locally, where
    it looks right and the defect is invisible.
    """
    ui = _stack_entries(palette.UI_FONT_STACK)
    assert ui[0] == "IBM Plex Sans Condensed"
    assert "family=IBM+Plex+Sans+Condensed" in palette.UI_FONT_IMPORT

    inp = _stack_entries(palette.INPUT_FONT_STACK)
    assert inp[0] == "Iosevka Web", "the family iosevka.css actually defines"
    assert inp[1] == "Iosevka", "a locally installed copy, for offline stations"
    assert "iosevka" in palette.INPUT_FONT_IMPORT


def test_the_ui_import_asks_for_display_swap() -> None:
    """Without it a dead network holds the text invisible instead of falling back."""
    assert "display=swap" in palette.UI_FONT_IMPORT


def test_font_import_css_emits_imports_and_nothing_else() -> None:
    """``@import`` is only valid before every style rule in its stylesheet.

    A rule sneaking in ahead of one makes the browser drop it silently, leaving
    both families unavailable and both stacks quietly on their fallbacks.
    """
    css = palette.font_import_css()
    lines = [line.strip() for line in css.splitlines() if line.strip()]
    assert lines, "emitted nothing"
    assert all(line.startswith("@import") for line in lines), css
    assert "{" not in css


def test_reflex_font_css_puts_its_imports_before_any_rule() -> None:
    css = palette.reflex_font_css()
    assert css.index("@import") < css.index("{")
    first_rule = css.index("{")
    assert css.count("@import", 0, first_rule) == 2


def test_reflex_font_css_overrides_both_frameworks_font_tokens() -> None:
    """Radix and Tailwind each own a token that decides the resolved family.

    Radix declares ``--default-font-family`` on ``.radix-themes`` — unlayered,
    so a ``:root`` override loses to it on specificity and the page stays on
    ``-apple-system``. Tailwind declares ``--font-sans`` in ``@layer theme``.
    Missing either one leaves half the page on the old face.
    """
    css = palette.reflex_font_css()
    assert f"--font-sans: {palette.UI_FONT_STACK}" in css
    assert f"--font-mono: {palette.INPUT_FONT_STACK}" in css
    for token in (
        "--default-font-family",
        "--heading-font-family",
        "--strong-font-family",
        "--em-font-family",
        "--quote-font-family",
    ):
        assert f"{token}: {palette.UI_FONT_STACK}" in css, token
    assert f"--code-font-family: {palette.INPUT_FONT_STACK}" in css
    assert ".radix-themes" in css


def test_reflex_font_css_outranks_radix_on_specificity() -> None:
    """Every selector is class-qualified under ``html``, not bare.

    ``head_components`` does not control where this lands relative to the
    bundled Radix stylesheet, so the rules cannot rely on source order. A bare
    ``input`` is (0,0,1) and loses to Radix's own single-class rule on its
    field; ``html .rt-TextFieldInput`` is (0,1,1) and wins either way.
    """
    css = palette.reflex_font_css()
    body = css[css.index("{") :]
    selectors = [
        part.strip()
        for chunk in body.split("}")
        if "{" in chunk
        for part in chunk[: chunk.index("{")].split(",")
        if part.strip()
    ]
    assert selectors
    for selector in selectors:
        assert selector == "html" or selector.startswith("html "), selector


def test_reflex_font_css_gives_text_fields_the_input_font() -> None:
    css = palette.reflex_font_css()
    rule = css.rsplit("{", 1)
    assert palette.INPUT_FONT_STACK in rule[1]
    for target in ("input", "textarea", "select", ".rt-TextFieldInput"):
        assert target in rule[0].rsplit("}", 1)[-1], target


def test_reflex_header_class_carries_the_height_trim() -> None:
    """Both utilities, both important, for every hue.

    ``py-1`` alone cannot move the height: Radix sets
    ``height: var(--table-cell-min-height)`` (36px) on ``.rt-TableCell``, and
    ``height`` on a table cell is a minimum. Measured — trimming the padding
    from 8px to 4px on its own left the cell at exactly 36px. And without the
    trailing ``!`` neither utility applies at all, because Radix is unlayered
    while Tailwind utilities are in ``@layer utilities``.
    """
    assert palette.REFLEX_HEADER_TRIM == "py-1! h-auto!"
    for kind in palette.REFLEX_TABLE_HUES:
        emitted = palette.reflex_header_class(kind)
        assert emitted.endswith(palette.REFLEX_HEADER_TRIM), kind
        for utility in palette.REFLEX_HEADER_TRIM.split():
            assert utility.endswith("!"), utility


def test_gridjs_header_css_sets_the_header_font_size() -> None:
    """gridjs takes no Radix ``size`` prop, so this rule is the only route.

    Measured 16px against 12px page body text before; 14px is one step above
    the body, which is what a header wants.
    """
    css = palette.reflex_gridjs_header_css()
    assert f"font-size: {palette.GRIDJS_HEADER_FONT_SIZE}" in css
    size = palette.GRIDJS_HEADER_FONT_SIZE
    assert size.endswith("px")
    assert 12 <= int(size.removesuffix("px")) <= 16


def test_gridjs_header_padding_cannot_clip_its_content() -> None:
    """``4px`` is slack, not a squeeze, so the label and sort icon stay whole.

    The tallest thing a header can hold is the sort button, and gridjs gives it
    a flat ``height: 24px`` that no font size touches -- so 24px is the content
    box to clear, and the padding only ever adds to it. Pinned as a number
    because the safety of the value is the whole argument for it: 24 + 2*4 +
    0.5px border measured 32.5px in-browser, down from 52.5px, with the sort
    icon 4px clear of each edge.

    A header *without* a sort button is shorter still, and got shorter again
    when :data:`~helao.ui.shared.palette.GRIDJS_HEADER_FONT_SIZE` brought the
    label to 14px: its 21px line box measured 29.5px overall. The 24px figure
    below is deliberately the worst case rather than that one.
    """
    pad = palette.GRIDJS_HEADER_PAD_Y
    assert pad.endswith("px")
    pad_px = int(pad.removesuffix("px"))
    assert 0 <= pad_px < 14, "must trim gridjs's 14px without going negative"
    content_px = 24
    assert content_px + 2 * pad_px == 32


def test_exceptions_registry_is_empty() -> None:
    """Pinned so the registry cannot quietly grow to absorb regressions.

    Every declared pair meets its floor on its own merits, so nothing needs an
    exception. This started as a single entry (the "Non-queued" plan panel at
    1.12 against the 1.20 surface floor) and was closed by lifting that panel
    from ``sky-200`` to ``sky-100``. Adding an entry here is a deliberate act
    that has to be argued for at review — which is the point of asserting the
    empty case rather than deleting the mechanism.
    """
    assert ACCEPTED_CONTRAST_EXCEPTIONS == {}


def test_log_level_text_shades_have_body_rows_on_white() -> None:
    hex_to_name = {v: k for k, v in TW.items()}
    for colour in palette.LOG_LEVEL_TEXT.values():
        assert (hex_to_name[colour], "white") in BODY_TEXT_ROWS


def test_every_accepted_exception_is_a_declared_row() -> None:
    declared = (
        set(SURFACE_ROWS)
        | set(HEADING_ROWS)
        | set(BODY_TEXT_ROWS)
        | set(BUTTON_SURFACE_ROWS)
        | set(BUTTON_LABEL_ROWS)
        | set(PAGE_TINT_TEXT_ROWS)
        | set(REFLEX_HEADER_ROWS)
        | set(REFLEX_BORDER_ROWS)
    )
    assert set(ACCEPTED_CONTRAST_EXCEPTIONS) <= declared


# ===========================================================================
# 4. The six-rule AST sweeper
# ===========================================================================
# Rule 1's keyword allowlist. For each of these the *entire value subtree* is
# walked, not just the direct value node: styles={"color": "#566573"} is a Dict,
# line_color=(255, 0, 0) is a Tuple, and css=("..." "...") is an implicit
# concatenation.
COLOR_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        "line_color",
        "fill_color",
        "text_color",
        "background_fill_color",
        "color",
        "background",
        "styles",
        "css",
        "class_name",
        "color_scheme",
        "stylesheets",
        "code",
        "text",
    }
)

# Rule 2's literal shapes, matched anywhere. AST-based rather than a text
# regex because a regex false-positives on real sites in the swept set
# (mfc_vis.py's "blue rolling-mean line" docstring, colorama, .hexdigest(),
# --color=no, and "#" in URLs).
_HEX_RE: Final[re.Pattern[str]] = re.compile(r"#[0-9a-fA-F]{3,8}\b")
_RGB_RE: Final[re.Pattern[str]] = re.compile(r"\brgb\(")
_DECL_RE: Final[re.Pattern[str]] = re.compile(r"(?:background-)?color\s*:")

# CSS colour names are only looked for under an allowlisted keyword or a
# colour-named assignment, never file-wide. File-wide name matching is what
# would flag mfc_vis.py's "blue rolling-mean line" docstring.
# A bare CSS colour name, NOT a colour word embedded in a compound token.
#
# `\b` treats `-` as a word boundary, so a naive `\b(red|white|...)\b` matches
# "red" inside "text-red-600" and "white" inside "text-white" — i.e. it flags the
# exact Tailwind utility strings the spec *prescribes* for the red-text and
# E-STOP mappings, making AC2's whole-tree gate unsatisfiable by construction.
# The hyphen-flank guard below is why: a match may not be preceded or followed by
# a word character or a hyphen.
#
# This is a token-boundary fix rather than a `class_name`-specific exemption,
# because the same collision reaches any keyword that can carry a compound
# identifier — `class_name`, `css`, `code`, `text`, `stylesheets`. Note it only
# affects *name* matching: rule 2's hex regex still fires inside a class string,
# so a Tailwind arbitrary value like `text-[#ff0000]` is still correctly flagged.
#
# Kept matching: `"red"`, `["red", "blue"]`, `line_color="red"`, `color: red;`,
# `color:red`. Now excluded: `text-red-600`, `bg-red-900`, `text-white`,
# `hover:bg-red-950`.
_NAME_RE: Final[re.Pattern[str]] = re.compile(
    r"(?<![\w-])(black|white|red|blue|green|orange|purple|violet|cyan|magenta"
    r"|gray|grey|yellow|pink|brown|lime|navy|teal|olive|silver|maroon|gold)"
    r"(?![\w-])"
)

# Rule 3: an Assign at *any* scope, since the real lists are function-local
# rather than module-level. Full-match, not search: `color_callback_js = ...`
# holds no colour and must not be flagged.
_ASSIGN_TARGET_RE: Final[re.Pattern[str]] = re.compile(
    r"colou?rs?|palette|.*_style(?:sheet)?"
)

# Rule 6: the two source-of-truth modules are exempt by **exact path**, not
# basename, so a deployment file named palette.py does not inherit it. These
# are the modules that are supposed to hold literals: palette.py is nothing but
# hex values plus the shade table, and bokeh_theme.py's GLOBAL_CSS is
# hand-authored CSS whose declarations match rule 2. Without the exemption the
# whole-tree sweep could never reach zero — it would fail on its first run,
# against the file the palette phase just wrote.
SWEEP_EXEMPT_PATHS: Final[tuple[str, ...]] = (
    "helao/ui/shared/palette.py",
    "helao/ui/bokeh/theme.py",
)

# Rule 4: a named per-site allowlist for ColumnDataSource *column-name*
# references. These two are color="color" — a column name, not a colour.
SWEEP_EXEMPT_SITES: Final[frozenset[tuple[str, int]]] = frozenset(
    {
        ("helao/deploy/hte/servers/spec/bokeh/spec_vis.py", 311),
        ("helao/deploy/hte/servers/spec/bokeh/spec_vis.py", 319),
    }
)


def _relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _scan_line(text: str, match_names: bool) -> str | None:
    for pattern in (_HEX_RE, _RGB_RE, _DECL_RE):
        found = pattern.search(text)
        if found:
            return found.group(0)
    if match_names:
        found = _NAME_RE.search(text)
        if found:
            return found.group(0)
    return None


def _span_hits(
    node: ast.AST, lines: list[str], match_names: bool, into: dict[int, str]
) -> None:
    """Record every physical line in *node*'s span that carries a colour.

    Per-line rather than per-node because CPython folds implicitly concatenated
    strings into a single Constant: ``css=("...#7B0000..." "...#5A0000..."
    "...#5A0000...")`` is one node, but the three literals sit on three lines
    and each is a separate site to fix.
    """
    start = getattr(node, "lineno", None)
    if start is None:
        return
    end = getattr(node, "end_lineno", start) or start
    for lineno in range(start, min(end, len(lines)) + 1):
        hit = _scan_line(lines[lineno - 1], match_names)
        if hit is not None:
            into.setdefault(lineno, hit)


def _rgb_tuple_hits(node: ast.AST, into: dict[int, str]) -> None:
    """RGB tuples carry no colour-shaped *text*, so they are found structurally."""
    for sub in ast.walk(node):
        if isinstance(sub, (ast.Tuple, ast.List)):
            ints = [
                element.value
                for element in sub.elts
                if isinstance(element, ast.Constant) and isinstance(element.value, int)
            ]
            if len(ints) >= 3 and all(0 <= value <= 255 for value in ints[:4]):
                into.setdefault(sub.lineno, f"({', '.join(str(i) for i in ints)})")


def _assigned_name(target: ast.expr) -> str | None:
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Attribute):
        return target.attr
    return None


def sweep_color_literals(paths) -> list[tuple[Path, int, str]]:
    """Return every raw-colour site in *paths* as ``(path, line, literal)``.

    Exported as a path-list entry point so each sweep phase can run it over its
    own absolute paths; the glob-driven pytest test is a thin wrapper. Without
    this, per-phase acceptance checks would be unusable, because the whole-tree
    sweep stays red until the last phase lands.
    """
    findings: list[tuple[Path, int, str]] = []
    for raw in paths:
        path = Path(raw)
        relative = _relative(path)
        if relative in SWEEP_EXEMPT_PATHS:  # rule 6
            continue
        if not path.is_file():
            continue
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        tree = ast.parse(source, filename=str(path))
        hits: dict[int, str] = {}

        for node in ast.walk(tree):
            # rule 1 — allowlisted keyword, whole value subtree
            if isinstance(node, ast.keyword) and node.arg in COLOR_KEYWORDS:
                if isinstance(node.value, ast.Constant) and node.value.value is None:
                    # rule 4: the None exemption is keyword-scoped, not
                    # line-scoped. A line carrying both color=None and
                    # line_color="black" keeps the second as a finding.
                    continue
                _span_hits(node, lines, True, hits)
                _rgb_tuple_hits(node.value, hits)

            # rule 3 — colour-named assignment at any scope
            elif isinstance(node, ast.Assign):
                if any(
                    (name := _assigned_name(target)) is not None
                    and _ASSIGN_TARGET_RE.fullmatch(name)
                    for target in node.targets
                ):
                    _span_hits(node.value, lines, True, hits)
                    _rgb_tuple_hits(node.value, hits)
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                name = _assigned_name(node.target)
                if name is not None and _ASSIGN_TARGET_RE.fullmatch(name):
                    _span_hits(node.value, lines, True, hits)
                    _rgb_tuple_hits(node.value, hits)

            # rule 2 — literal shape anywhere, names excluded
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                _span_hits(node, lines, False, hits)
            elif isinstance(node, ast.JoinedStr):
                if any(
                    isinstance(part, ast.Constant) and isinstance(part.value, str)
                    for part in node.values
                ):
                    _span_hits(node, lines, False, hits)

        findings.extend(
            (path, lineno, hits[lineno])
            for lineno in sorted(hits)
            if (relative, lineno) not in SWEEP_EXEMPT_SITES
        )
    return findings


def test_exemption_list_holds_exactly_two_entries() -> None:
    """Pinned by exact path so the exemption cannot quietly grow."""
    assert SWEEP_EXEMPT_PATHS == (
        "helao/ui/shared/palette.py",
        "helao/ui/bokeh/theme.py",
    )
    assert len(SWEEP_EXEMPT_PATHS) == 2
    assert all(
        "/" in entry for entry in SWEEP_EXEMPT_PATHS
    ), "exemptions are by exact path, not basename"


def test_palette_module_is_exempt_from_its_own_sweep() -> None:
    assert sweep_color_literals([REPO_ROOT / "helao/ui/shared/palette.py"]) == []


def test_a_deployment_palette_py_does_not_inherit_the_exemption(tmp_path) -> None:
    decoy = tmp_path / "palette.py"
    decoy.write_text('x = Div(styles={"color": "#123456"})\n', encoding="utf-8")
    assert [line for _, line, _ in sweep_color_literals([decoy])] == [1]


def test_sweeper_skips_absent_paths() -> None:
    assert sweep_color_literals([REPO_ROOT / "helao/ui/shared/no_such_file.py"]) == []


# --- fixture calibration ---------------------------------------------------
# Verbatim snapshots of five files as they existed when the palette module was
# written, with complete expected-findings manifests. Two properties make this
# work where the obvious version does not: it runs against the **fixtures, not
# the live tree**, so it survives the later phases that edit those same five
# files; and each manifest is **complete, not illustrative**, because a
# nine-of-seventeen example list is satisfied by a sweeper that still misses
# the other eight.
FIXTURE_MANIFESTS: Final[dict[str, list[int]]] = {
    # color=None at :2415 is exempt but line_color="black" on the same line is
    # not, so :2415 appears; :2600 carries only color=None and does not.
    # :901 is background="#D6DBDF" — a live site the plan's manifest omitted.
    # :692 and :760 carry the same literal *commented out* and are correctly
    # absent, which a text regex could not manage.
    "bokeh_operator.py.txt": [
        177, 374, 386, 412, 413, 414, 545, 557, 565, 677, 689, 716, 730, 744,
        779, 823, 891, 901, 1156, 1212, 1218, 1301, 1316, 1353, 2131, 2146,
        2148, 2150, 2197, 2415, 2602,
    ],  # fmt: skip
    "data_browser_app.py.txt": [78, 277],
    # :235-236 is a docstring reading "blue rolling-mean line" and must not be
    # flagged; :245 is the function-local trace list, :266 the rolling mean.
    "mfc_vis.py.txt": [154, 245, 266],
    # The matplotlib colormap calls hold no literal; only the panel does. The
    # live file's :311/:319 color="color" column names are exempt by site and
    # would not match anyway.
    "spec_vis.py.txt": [160],
    # :93 is a trailing comment "# success: green, danger: red" — AST-invisible.
    "gpsim_live_vis.py.txt": [133, 213],
}


def test_fixture_snapshots_are_present() -> None:
    assert sorted(p.name for p in FIXTURE_DIR.glob("*.py.txt")) == sorted(
        FIXTURE_MANIFESTS
    )


@pytest.mark.parametrize("fixture", sorted(FIXTURE_MANIFESTS))
def test_sweeper_calibration(fixture: str) -> None:
    """A sweeper reporting green over an unedited operator module is broken."""
    path = FIXTURE_DIR / fixture
    found = sorted(line for _, line, _ in sweep_color_literals([path]))
    expected = sorted(FIXTURE_MANIFESTS[fixture])
    missing = sorted(set(expected) - set(found))
    extra = sorted(set(found) - set(expected))
    assert (
        found == expected
    ), f"{fixture}: sweeper missed {missing} and falsely flagged {extra}"


def test_calibration_covers_the_known_false_positives() -> None:
    """The two sites a text regex gets wrong stay clean."""
    mfc = sweep_color_literals([FIXTURE_DIR / "mfc_vis.py.txt"])
    assert {line for _, line, _ in mfc} & {235, 236} == set()
    operator = sweep_color_literals([FIXTURE_DIR / "bokeh_operator.py.txt"])
    lines = {line for _, line, _ in operator}
    assert 2600 not in lines, "color=None alone is exempt"
    assert 2415 in lines, "line_color='black' beside color=None is still a finding"
    assert {692, 760} & lines == set(), "commented-out literals are not findings"


def test_column_name_sites_are_not_flagged() -> None:
    """spec_vis.py's color="color" is a column name, not a colour."""
    findings = sweep_color_literals([FIXTURE_DIR / "spec_vis.py.txt"])
    assert {line for _, line, _ in findings} & {311, 319} == set()


# --- whole-tree wrapper ----------------------------------------------------
def test_no_raw_color_literals_anywhere() -> None:
    """EXPECTED TO FAIL until the final sweep phase lands.

    This is the AC2 gate. It is deliberately **not** marked ``xfail`` or
    ``skip``: a marker that has to be removed later is a stub that passes
    green, and the point of this test is to stay visibly red until every
    module actually resolves its colours through the palette. Its failure
    while the sweep phases are outstanding is the expected state, not a
    regression — read the listed sites as the remaining work.

    Globbed rather than a frozen file list so a newly added visualizer cannot
    slip past, and it names no deployment: this repo is a public remote.
    """
    targets = sorted(
        {
            *REPO_ROOT.glob("helao/deploy/*/servers/**/*.py"),
            *REPO_ROOT.glob("helao/ui/**/*.py"),
            *REPO_ROOT.glob("helao/hexagon/**/*.py"),
        }
    )
    findings = sweep_color_literals(targets)
    rendered = "\n".join(
        f"  {_relative(path)}:{line}  {literal}" for path, line, literal in findings
    )
    assert findings == [], (
        f"{len(findings)} raw colour literals remain across "
        f"{len({p for p, _, _ in findings})} modules. This test is EXPECTED TO "
        f"FAIL until the final sweep phase lands; every site below must resolve "
        f"through helao.ui.shared.palette:\n{rendered}"
    )


def test_sweep_reaches_hexagon_tree() -> None:
    """Amendment §7: the whole-tree sweep must cover ``helao/hexagon/``.

    Vacuity trap: an empty or mistyped glob passes ``test_no_raw_color_literals
    _anywhere``'s ``findings == []`` assertion just as well as a correctly
    covered tree does — a glob that silently stops matching is
    indistinguishable from a clean sweep. Pinning one file that is known to
    live under ``helao/hexagon/`` makes an inert glob fail loudly instead.
    """
    targets = {_relative(p) for p in REPO_ROOT.glob("helao/hexagon/**/*.py")}
    assert (
        "helao/hexagon/app/ui_host.py" in targets
    ), "helao/hexagon/**/*.py matched nothing under app/ — glob is inert"


def test_sweep_reaches_the_ui_tree() -> None:
    """B0: the whole-tree sweep must cover ``helao/ui/``.

    Same vacuity trap as the hexagon guard above, and the same remedy: pin a
    file known to live under the new root rather than asserting the glob is
    merely non-empty, so a glob that matches the package but stops descending
    into it still fails.
    """
    targets = {_relative(p) for p in REPO_ROOT.glob("helao/ui/**/*.py")}
    assert (
        "helao/ui/shared/palette.py" in targets
    ), "helao/ui/**/*.py matched nothing under shared/ — glob is inert"


# ---------------------------------------------------------------------------
# Section borders and the CSS-side font sizes
# ---------------------------------------------------------------------------
# The three checks below all guard failures that are invisible from the source
# and silent in the browser, which is the recurring shape of every defect this
# module has caught.


def _bokeh_layout_sources() -> list[Path]:
    """Return every non-test module that can build a Bokeh section layout.

    Deployment paths are globbed, never named: this file is tracked in a public
    repo and the deployments under ``helao/deploy`` other than ``hte`` and
    ``test`` are separate private repositories. An absent path simply yields
    nothing.
    """
    paths: set[Path] = set()
    for pattern in ("helao/**/servers/**/*.py", "helao/**/layouts/**/*.py"):
        for path in REPO_ROOT.glob(pattern):
            if "/tests/" in path.as_posix():
                continue
            paths.add(path)
    return sorted(paths)


def test_panel_styles_carries_the_background_as_well_as_the_border() -> None:
    """``panel_styles`` must emit ``background-color``, not only ``border``.

    The regression this pins is a *silent* one, and it nearly shipped. Bokeh 3's
    ``LayoutDOM.background`` is a write-only alias that assigns
    ``styles["background-color"]``, and a ``styles=`` kwarg **replaces** that
    dict rather than merging into it. So a section written as
    ``layout(..., background=PANEL_BG, styles=panel_styles())`` keeps only the
    border and loses its fill — measured on Bokeh 3.9.1 as
    ``{'border': '1px solid #94a3b8'}``, with nothing raised on either side and
    every section panel rendering unpainted.

    Carrying both declarations in one dict is what makes that unrepresentable,
    so the call sites pass no ``background=`` at all. See
    ``test_no_section_layout_still_uses_the_background_kwarg``.
    """
    styles = palette.panel_styles(palette.PANEL_BG)
    assert styles["background-color"] == palette.PANEL_BG
    assert (
        styles["border"] == f"{palette.PANEL_BORDER_WIDTH} solid {palette.PANEL_BORDER}"
    )
    custom = palette.panel_styles(palette.PANEL_BG, palette.TW["slate-800"])
    assert custom["background-color"] == palette.PANEL_BG, "background must survive"
    assert palette.TW["slate-800"] in custom["border"]


# Names a *section* background is referred to by at a Bokeh call site. The
# shared roles plus the per-layout aliases the two aligners declare for their own
# panels -- those are sections too, and each takes its own darker border.
#
# Deliberately does NOT include the operator's param-input blocks
# (`background=self.color_sq_param_inputs`): those are small tinted blocks
# *inside* the Params section, one per parameter, not sections themselves.
# Outlining every one of them would be noise, so they keep the plain kwarg.
SECTION_BACKGROUND_NAMES: Final[frozenset[str]] = frozenset(
    {
        "PANEL_BG",
        "PLAN_PANEL_NONQUEUED_BG",
        "_PANEL_BG",
        "_MOTOR_PANEL_BG",
        "_ARROW_PANEL_BG",
        "_JOG_PANEL_BG",
    }
)


def test_no_layout_passes_both_background_and_styles() -> None:
    """A Bokeh layout may never carry ``background=`` and ``styles=`` together.

    This is the silent clobber, stated as an invariant: the two kwargs write the
    same inline dict and the second wins outright, so whichever is listed first
    is discarded with nothing raised. See
    ``test_panel_styles_carries_the_background_as_well_as_the_border`` for the
    measurement.

    Scoped to ``layout``/``column``/``row`` so a ``background=`` on a ``Spacer``
    -- a divider bar, which takes no ``styles`` -- is left alone.
    """
    offenders: list[str] = []
    for path in _bokeh_layout_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if _dotted_call_name(node.func) not in ("layout", "column", "row"):
                continue
            kwargs = {kw.arg for kw in node.keywords}
            if {"background", "styles"} <= kwargs:
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno}")
    assert not offenders, (
        "background= and styles= overwrite each other, so one of the two is "
        "silently lost:\n  " + "\n  ".join(offenders)
    )


def test_every_section_background_is_routed_through_panel_styles() -> None:
    """A section's fill must reach Bokeh via ``panel_styles``, not ``background=``.

    Without this, a newly added visualizer panel renders unbordered and nothing
    says so -- the sweep that added the borders would simply have skipped it.
    Names rather than values because the call site refers to the role by name;
    see :data:`SECTION_BACKGROUND_NAMES` for what is deliberately excluded.
    """
    offenders: list[str] = []
    for path in _bokeh_layout_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if _dotted_call_name(node.func) not in ("layout", "column", "row"):
                continue
            for kw in node.keywords:
                if kw.arg != "background":
                    continue
                name = kw.value.id if isinstance(kw.value, ast.Name) else None
                if name in SECTION_BACKGROUND_NAMES:
                    offenders.append(
                        f"{path.relative_to(REPO_ROOT)}:{node.lineno} "
                        f"background={name}"
                    )
    assert not offenders, (
        "a section fill must be passed as styles=panel_styles(<bg>) so the "
        "section also gets its border:\n  " + "\n  ".join(offenders)
    )


def test_every_red_ramp_step_clears_the_trace_floor() -> None:
    """Every shade the spectra ramp can emit must be visible on the plot area.

    **The test that was missing when this shipped wrong.** ``test_red_ramp``
    checks the ramp's length, endpoints and monotonic darkening -- all of which a
    ramp starting at ``red-100`` satisfied while measuring 1.22:1 against the
    white plot area, i.e. invisible. Shape was verified and the only property
    that mattered was not.

    Measured against ``SURFACE_WHITE`` rather than ``PANEL_BG``, because a trace
    is drawn inside the figure's plot area, and that is white -- ``PANEL_BG`` is
    the figure's ``border_fill_color`` around it. Checking the wrong background
    is how a light trace passes: ``red-100`` on ``slate-300`` measures 1.72, still
    under the floor but nearly half again as much as the 1.22 that is actually on
    screen.

    Swept across ramp lengths because the interpolation puts the steps at
    different places for each: only ``n`` = the panel's ``max_spectra`` is used
    today, but the function takes any ``n``, and ``n == 1`` is its own branch
    returning the light end alone.
    """
    for n in (1, 2, 3, 5, 10, 12, 25):
        for index, shade in enumerate(palette.red_ramp(n)):
            measured = contrast_ratio(shade, palette.SURFACE_WHITE)
            assert measured >= FLOOR_TRACE, (
                f"red_ramp({n})[{index}] = {shade} measures {measured:.2f} on the "
                f"white plot area, below the {FLOOR_TRACE} trace floor"
            )


def test_the_ramps_light_end_is_the_newest_trace_and_is_visible() -> None:
    """The light end is the freshest spectrum, not faded history.

    Worth pinning because it is the opposite of what the naming suggests and it
    decides which end the floor matters most for: ``spec_vis`` draws an arriving
    spectrum with ``_ramp[0]`` and shifts the existing ones *darker*, so the
    lightest shade is the data the operator is actually watching. When this was
    ``red-100`` the newest trace was the least visible thing on the figure.
    """
    ramp = palette.red_ramp(10)
    assert ramp[0] == palette.RAMP_START
    assert ramp[-1] == palette.RAMP_END
    newest = contrast_ratio(ramp[0], palette.SURFACE_WHITE)
    assert newest >= FLOOR_TRACE, f"the newest trace measures only {newest:.2f}"
    # And the ramp must still span enough luminance to read as recency at all.
    spread = _luminance(palette.RAMP_START) / _luminance(palette.RAMP_END)
    assert spread > 4.0, f"ramp spread collapsed to {spread:.1f}x; recency unreadable"


# --- /group page ------------------------------------------------------------
GROUP_STATES = {
    "idle",
    "busy",
    "active",
    "done",
    "error",
    "estop",
    "unreachable",
    "queued",
}


def test_group_state_maps_cover_exactly_the_states() -> None:
    assert set(palette.GROUP_SHADES) == GROUP_STATES
    assert set(palette.GROUP_STATE_COLORS) == GROUP_STATES
    assert set(palette.GROUP_LABEL_COLORS) == GROUP_STATES
    assert set(palette.GROUP_BADGE_CLASSES) == GROUP_STATES


def test_group_state_colours_are_tw_shades() -> None:
    for state, name in palette.GROUP_SHADES.items():
        assert palette.GROUP_STATE_COLORS[state] == TW[name]


def test_group_labels_clear_the_body_floor_on_their_fills() -> None:
    for state, fill in palette.GROUP_STATE_COLORS.items():
        label = palette.GROUP_LABEL_COLORS[state]
        measured = contrast_ratio(label, fill)
        assert measured >= FLOOR_BODY_TEXT, f"{state}: {measured:.2f}"


def test_group_badges_use_their_state_shade() -> None:
    for state, classes in palette.GROUP_BADGE_CLASSES.items():
        parts = classes.split()
        bg = palette.GROUP_SHADES[state]
        assert f"bg-{bg}" in parts
        (text,) = [c[len("text-") :] for c in parts if c.startswith("text-")]
        fg = palette.WHITE if text == "white" else TW[text]
        assert fg == palette.GROUP_LABEL_COLORS[state]
        measured = contrast_ratio(fg, TW[bg])
        assert measured >= FLOOR_BODY_TEXT, f"{state}: {measured:.2f}"


#: The states a /group timeline segment can take (group.py; anything else
#: draws as queued), and the measured outline contrast on each fill.
TIMELINE_OUTLINE_ROWS: Final[dict[str, float]] = {
    "queued": 12.02,
    "active": 3.01,
    "done": 3.26,
    "error": 3.70,
}


@pytest.mark.parametrize("state", sorted(TIMELINE_OUTLINE_ROWS))
def test_selected_outline_clears_control_on_every_timeline_fill(state) -> None:
    """The outline vlines sit on segment fills, never on the chart background.

    The strip is filled edge to edge with bands, so the fill is the backdrop
    in both colour modes; measuring against the chart background picked
    slate-500, which measures 1.01 on an error segment.
    """
    fill = palette.GROUP_STATE_COLORS[state]
    measured = contrast_ratio(palette.GROUP_SELECTED_OUTLINE, fill)
    assert measured >= FLOOR_CONTROL, f"{state}: {measured:.2f}"
    assert measured == pytest.approx(TIMELINE_OUTLINE_ROWS[state], abs=0.01)


def test_group_standalone_roles_clear_their_floors() -> None:
    white = palette.SURFACE_WHITE
    assert contrast_ratio(palette.GROUP_SELECTED_OUTLINE, white) >= FLOOR_CONTROL
    assert contrast_ratio(palette.GROUP_PULSE_DISPATCH, white) >= FLOOR_CONTROL
    busy = palette.GROUP_STATE_COLORS["busy"]
    assert contrast_ratio(palette.GROUP_PROGRESS, busy) >= FLOOR_CONTROL
    shade, _ = _shades(palette.GROUP_ERROR_TEXT_CLASS, "text")
    assert contrast_ratio(TW[shade], white) >= FLOOR_BODY_TEXT
    warn, _ = _shades(palette.REFLEX_WARNING_TEXT_CLASS, "text")
    assert contrast_ratio(TW[warn], white) >= FLOOR_BODY_TEXT


def test_group_named_constants_follow_the_map() -> None:
    assert palette.GROUP_IDLE == palette.GROUP_STATE_COLORS["idle"]
    assert palette.GROUP_BUSY == palette.GROUP_STATE_COLORS["busy"]
    assert palette.GROUP_DONE == palette.GROUP_STATE_COLORS["done"]
    assert palette.GROUP_ERROR == palette.GROUP_STATE_COLORS["error"]
    assert palette.GROUP_ESTOP == palette.GROUP_STATE_COLORS["estop"]
    assert palette.GROUP_UNREACHABLE == palette.GROUP_STATE_COLORS["unreachable"]
    assert palette.GROUP_QUEUED == palette.GROUP_STATE_COLORS["queued"]
    assert palette.GROUP_PULSE_DISPATCH == TW["violet-600"]


# ===========================================================================
# Reflex dark mode (docs/superpowers/specs/2026-12-17-reflex-dark-mode-design.md)
# ===========================================================================
_SHADE_RE: Final[str] = r"(?P<shade>white|black|[a-z]+-(?:50|[1-9]00|950))(?![\w\-])"
_COLOUR_UTILITY: Final[re.Pattern[str]] = re.compile(
    r"(?<![\w:\-\[])(?P<variant>(?:hover:)?)(?P<kind>bg|text|border)-" + _SHADE_RE
)
_DARK_UTILITY: Final[re.Pattern[str]] = re.compile(
    r"(?<![\w\-\[])dark:(?P<variant>(?:hover:)?)(?P<kind>bg|text|border)-" + _SHADE_RE
)


def unpaired_utilities(classes: str) -> list[str]:
    """Colour utilities in *classes* with no ``dark:`` utility of the same kind."""
    dark = {(m["variant"], m["kind"]) for m in _DARK_UTILITY.finditer(classes)}
    return [
        m.group(0)
        for m in _COLOUR_UTILITY.finditer(classes)
        if (m["variant"], m["kind"]) not in dark
    ]


def _shades(classes: str, kind: str) -> tuple[str, str | None]:
    """``(light, dark)`` shade of the resting *kind* utility in *classes*."""
    light = next(
        m["shade"]
        for m in _COLOUR_UTILITY.finditer(classes)
        if m["kind"] == kind and not m["variant"]
    )
    dark = next(
        (
            m["shade"]
            for m in _DARK_UTILITY.finditer(classes)
            if m["kind"] == kind and not m["variant"]
        ),
        None,
    )
    return light, dark


def _dark_tints() -> list[str]:
    return sorted(set(palette.REFLEX_PAGE_TINTS_DARK.values()))


def _worst_dark_tint(shade: str, tints=None) -> str:
    return min(tints or _dark_tints(), key=lambda t: contrast_ratio(TW[shade], TW[t]))


# Radix's dark body text is its own gray-12, measured rgb(237, 238, 240) -- not a
# palette colour. slate-200 is darker than it, so a row that clears with the
# proxy clears with the real text.
DARK_BODY_PROXY: Final[str] = "slate-200"

DARK_PAGE_TINT_TEXT_ROWS: Final[dict[tuple[str, str], float]] = {
    ("slate-200", "slate-950"): 16.36,  # /
    ("slate-400", "slate-950"): 7.87,
    ("slate-200", "sky-950"): 11.26,  # /live
    ("slate-400", "sky-950"): 5.41,
    ("slate-200", "violet-950"): 12.36,  # /action
    ("slate-400", "violet-950"): 5.94,
    ("slate-200", "amber-950"): 12.15,  # /operator
    ("slate-400", "amber-950"): 5.84,
    ("slate-200", "emerald-950"): 12.29,  # /browser
    ("slate-400", "emerald-950"): 5.91,
    ("slate-200", "rose-950"): 12.68,  # /control
    ("slate-400", "rose-950"): 6.10,
    ("slate-200", "lime-950"): 11.86,  # /composition
    ("slate-400", "lime-950"): 5.70,
    ("slate-200", "cyan-950"): 10.87,  # /uvvis
    ("slate-400", "cyan-950"): 5.23,
    ("slate-200", "teal-950"): 11.74,  # /xafs
    ("slate-400", "teal-950"): 5.64,
    ("slate-200", "yellow-950"): 11.82,  # /xrds
    ("slate-400", "yellow-950"): 5.68,
    ("slate-200", "orange-950"): 12.70,  # /retire
    ("slate-400", "orange-950"): 6.10,
    ("slate-200", "red-950"): 13.10,  # /quarantine
    ("slate-400", "red-950"): 6.30,
    ("slate-200", "indigo-950"): 12.97,  # /logs
    ("slate-400", "indigo-950"): 6.24,
    ("slate-200", "pink-950"): 12.19,  # /group
    ("slate-400", "pink-950"): 5.86,
    ("slate-200", "blue-950"): 11.92,  # /runners
    ("slate-400", "blue-950"): 5.73,
    ("slate-200", "purple-950"): 12.16,  # /versions
    ("slate-400", "purple-950"): 5.85,
}

# Error and warning text, each at the dark tint it is weakest on.
DARK_TEXT_WORST_ROWS: Final[dict[tuple[str, str], float]] = {
    ("red-400", "cyan-950"): 4.84,
    ("amber-400", "cyan-950"): 8.03,
}

DARK_REFLEX_HEADER_ROWS: Final[dict[tuple[str, str], float]] = {
    ("violet-200", "violet-900"): 7.89,
    ("blue-200", "blue-900"): 7.29,
    ("cyan-200", "cyan-900"): 7.30,
    ("slate-200", "slate-900"): 14.48,
    ("emerald-200", "emerald-900"): 7.58,
}

# 3px table borders at their worst dark tint. X-800 would sit under 3.0 here.
DARK_REFLEX_BORDER_ROWS: Final[dict[tuple[str, str], float]] = {
    ("violet-400", "cyan-950"): 4.92,
    ("blue-400", "cyan-950"): 5.27,
    ("cyan-400", "cyan-950"): 7.41,
    ("slate-400", "cyan-950"): 5.23,
    ("emerald-400", "cyan-950"): 6.97,
}

# Dark button labels on their fills (body floor), and the off control's text on
# its slate-950 fill and the readout on /control's canvas.
DARK_CONTROL_LABEL_ROWS: Final[dict[tuple[str, str], float]] = {
    ("slate-950", "emerald-400"): 10.49,
    ("slate-950", "amber-400"): 12.08,
    ("slate-950", "sky-400"): 9.42,
    ("slate-950", "red-400"): 7.29,
    ("slate-100", "slate-950"): 18.41,
    ("slate-100", "rose-950"): 14.27,
}

# Dark button fills at their worst dark tint (control floor), and the off
# control's / move input's slate-400 edge on its own slate-950 fill.
DARK_CONTROL_SURFACE_ROWS: Final[dict[tuple[str, str], float]] = {
    ("emerald-400", "cyan-950"): 6.97,
    ("amber-400", "cyan-950"): 8.03,
    ("sky-400", "cyan-950"): 6.25,
    ("red-400", "cyan-950"): 4.84,
    ("slate-400", "slate-950"): 7.87,
}


@pytest.mark.parametrize("pair", sorted(DARK_PAGE_TINT_TEXT_ROWS))
def test_dark_page_tint_text_contrast(pair: tuple[str, str]) -> None:
    _check(pair, DARK_PAGE_TINT_TEXT_ROWS[pair], FLOOR_BODY_TEXT)


def test_dark_page_tint_rows_cover_every_route_twice() -> None:
    tints = set(palette.REFLEX_PAGE_TINTS_DARK.values())
    assert {bg for _, bg in DARK_PAGE_TINT_TEXT_ROWS} == tints
    for tint in tints:
        assert (DARK_BODY_PROXY, tint) in DARK_PAGE_TINT_TEXT_ROWS
        assert (palette.REFLEX_MUTED_TEXT_DARK, tint) in DARK_PAGE_TINT_TEXT_ROWS


def test_dark_body_proxy_is_darker_than_radix_dark_text() -> None:
    assert _luminance(TW[DARK_BODY_PROXY]) < _luminance("#edeef0")


@pytest.mark.parametrize("pair", sorted(DARK_TEXT_WORST_ROWS))
def test_dark_status_text_contrast(pair: tuple[str, str]) -> None:
    _check(pair, DARK_TEXT_WORST_ROWS[pair], FLOOR_BODY_TEXT)


def _dark_status_text_classes() -> list[str]:
    return [
        palette.GROUP_ERROR_TEXT_CLASS,
        palette.REFLEX_WARNING_TEXT_CLASS,
        palette.REFLEX_ERROR_TEXT_CLASS,
    ]


def test_dark_status_text_is_declared_at_its_worst_tint() -> None:
    for classes in _dark_status_text_classes():
        _, dark = _shades(classes, "text")
        assert (dark, _worst_dark_tint(dark)) in DARK_TEXT_WORST_ROWS, classes


@pytest.mark.parametrize("pair", sorted(DARK_REFLEX_HEADER_ROWS))
def test_dark_reflex_table_header_contrast(pair: tuple[str, str]) -> None:
    _check(pair, DARK_REFLEX_HEADER_ROWS[pair], FLOOR_BODY_TEXT)


def test_dark_header_rows_cover_every_table_hue() -> None:
    declared = {(t, b) for b, t, _ in palette.REFLEX_TABLE_HUES_DARK.values()}
    assert declared == set(DARK_REFLEX_HEADER_ROWS)


@pytest.mark.parametrize("pair", sorted(DARK_REFLEX_BORDER_ROWS))
def test_dark_reflex_table_border_contrast(pair: tuple[str, str]) -> None:
    _check(pair, DARK_REFLEX_BORDER_ROWS[pair], FLOOR_CONTROL)


def test_dark_border_rows_sit_at_each_border_s_worst_tint() -> None:
    for _, _, border in palette.REFLEX_TABLE_HUES_DARK.values():
        assert (border, _worst_dark_tint(border)) in DARK_REFLEX_BORDER_ROWS


@pytest.mark.parametrize("pair", sorted(DARK_CONTROL_LABEL_ROWS))
def test_dark_control_label_contrast(pair: tuple[str, str]) -> None:
    _check(pair, DARK_CONTROL_LABEL_ROWS[pair], FLOOR_BODY_TEXT)


@pytest.mark.parametrize("pair", sorted(DARK_CONTROL_SURFACE_ROWS))
def test_dark_control_surface_contrast(pair: tuple[str, str]) -> None:
    _check(pair, DARK_CONTROL_SURFACE_ROWS[pair], FLOOR_CONTROL)


def _dark_button_classes() -> list[str]:
    return [
        *palette.REFLEX_CONTROL_STATE_CLASSES.values(),
        palette.REFLEX_CONTROL_READ_CLASS,
        *palette.REFLEX_MOTION_MOVE_CLASSES.values(),
        palette.REFLEX_MOTION_STOP_CLASS,
        palette.REFLEX_PSTAT_STOP_CLASS,
    ]


def test_every_dark_button_is_measured() -> None:
    """Label on fill, and fill (or, for the off control, its edge) on canvas."""
    for classes in _dark_button_classes():
        _, fill = _shades(classes, "bg")
        _, label = _shades(classes, "text")
        assert (label, fill) in DARK_CONTROL_LABEL_ROWS, classes
        if fill == "slate-950":
            _, edge = _shades(classes, "border")
            assert (edge, fill) in DARK_CONTROL_SURFACE_ROWS, classes
        else:
            assert (fill, _worst_dark_tint(fill)) in DARK_CONTROL_SURFACE_ROWS, classes


def test_every_light_reflex_role_has_a_dark_counterpart() -> None:
    assert set(palette.REFLEX_PAGE_TINTS_DARK) == set(palette.REFLEX_PAGE_TINTS)
    assert set(palette.REFLEX_TABLE_HUES_DARK) == set(palette.REFLEX_TABLE_HUES)
    assert palette.REFLEX_MUTED_TEXT_DARK in TW
    for route, light in palette.REFLEX_PAGE_TINTS.items():
        assert palette.REFLEX_PAGE_TINTS_DARK[route] == (
            light.removesuffix("-50") + "-950"
        ), route
    for kind, light in palette.REFLEX_TABLE_HUES.items():
        dark = palette.REFLEX_TABLE_HUES_DARK[kind]
        assert {n.split("-")[0] for n in (*light, *dark)} == {
            light[0].split("-")[0]
        }, kind
        assert all(n in TW for n in dark), kind


def _reflex_class_strings() -> dict[str, str]:
    """Every Reflex class constant (found by name) and every helper's output."""
    out: dict[str, str] = {}
    for name, value in vars(palette).items():
        if not re.fullmatch(r"(REFLEX|GROUP)_\w+_CLASS(ES)?", name):
            continue
        if isinstance(value, str):
            out[name] = value
        elif isinstance(value, dict):
            out.update({f"{name}[{k}]": v for k, v in value.items()})
    for route in palette.REFLEX_PAGE_TINTS:
        out[f"reflex_page_class({route})"] = palette.reflex_page_class(route)
    for kind in palette.REFLEX_TABLE_HUES:
        out[f"reflex_header_class({kind})"] = palette.reflex_header_class(kind)
        out[f"reflex_table_class({kind})"] = palette.reflex_table_class(kind)
    out["reflex_muted_text_class()"] = palette.reflex_muted_text_class()
    return out


def test_every_reflex_class_string_pairs_each_colour_utility() -> None:
    unpaired = {
        name: unpaired_utilities(classes)
        for name, classes in _reflex_class_strings().items()
        if classes not in palette.REFLEX_MODE_INVARIANT_CLASSES
        and unpaired_utilities(classes)
    }
    assert unpaired == {}, f"colour utilities without a dark: partner: {unpaired}"


def test_the_class_string_enumeration_reaches_every_role() -> None:
    names = _reflex_class_strings()
    assert len(names) >= 47, sorted(names)
    for expected in (
        "REFLEX_CONTROL_STATE_CLASSES[off]",
        "GROUP_BADGE_CLASSES[estop]",
        "GROUP_ERROR_TEXT_CLASS",
        "reflex_page_class(/logs)",
    ):
        assert expected in names


def test_mode_invariant_classes_read_on_their_own_fill() -> None:
    """Only the /group badges: a status chip carries its label on its own fill."""
    assert palette.REFLEX_MODE_INVARIANT_CLASSES == frozenset(
        palette.GROUP_BADGE_CLASSES.values()
    )
    for classes in palette.REFLEX_MODE_INVARIANT_CLASSES:
        fill, _ = _shades(classes, "bg")
        label, _ = _shades(classes, "text")
        assert contrast_ratio(_shade(label), _shade(fill)) >= FLOOR_BODY_TEXT, classes


# Painted surfaces: the two table bodies (/logs, /runners) at their weakest
# table-hosting tint (every route but "/"), and the operator's doc box on
# /operator, its only route.
DARK_SURFACE_ROWS: Final[dict[tuple[str, str], float]] = {
    ("slate-950", "red-950"): 1.25,
    ("slate-950", "amber-950"): 1.35,
}

# The operator's E-STOP keeps white-on-red in dark mode; red-600 is the one red
# that carries a white label (4.83) and stands off /operator's canvas (3.10).
DARK_ESTOP_ROWS: Final[dict[tuple[str, str], tuple[float, float]]] = {
    ("white", "red-600"): (4.83, FLOOR_BODY_TEXT),
    ("white", "red-700"): (6.47, FLOOR_BODY_TEXT),  # hover
    ("red-600", "amber-950"): (3.10, FLOOR_CONTROL),
}


@pytest.mark.parametrize("pair", sorted(DARK_SURFACE_ROWS))
def test_dark_surface_contrast(pair: tuple[str, str]) -> None:
    _check(pair, DARK_SURFACE_ROWS[pair], FLOOR_SURFACE)


def test_dark_painted_surfaces_are_declared_where_they_are_weakest() -> None:
    tables = [t for r, t in palette.REFLEX_PAGE_TINTS_DARK.items() if r != "/"]
    _, body = _shades(palette.REFLEX_TABLE_BODY_CLASS, "bg")
    assert (body, _worst_dark_tint(body, tables)) in DARK_SURFACE_ROWS
    _, doc = _shades(palette.REFLEX_DOC_SURFACE_CLASS, "bg")
    assert (doc, palette.REFLEX_PAGE_TINTS_DARK["/operator"]) in DARK_SURFACE_ROWS


@pytest.mark.parametrize("pair", sorted(DARK_ESTOP_ROWS))
def test_dark_estop_contrast(pair: tuple[str, str]) -> None:
    published, floor = DARK_ESTOP_ROWS[pair]
    _check(pair, published, floor)


def test_estop_classes_are_the_measured_ones() -> None:
    classes = palette.REFLEX_ESTOP_CLASS
    assert _shades(classes, "bg") == ("red-900", "red-600")
    assert "hover:bg-red-950" in classes and "dark:hover:bg-red-700" in classes
    assert _shades(classes, "text") == ("white", "white")


def test_reflex_error_text_dark_half_is_measured() -> None:
    _, dark = _shades(palette.REFLEX_ERROR_TEXT_CLASS, "text")
    assert (dark, _worst_dark_tint(dark)) in DARK_TEXT_WORST_ROWS


#: Owner ruling 2026-12-17: the light halves were under 4.5 on /logs (red-600
#: 4.32, amber-700 4.49 on indigo-50). Worst light tint per status text shade.
LIGHT_STATUS_TEXT_WORST_ROWS: Final[dict[tuple[str, str], float]] = {
    ("red-700", "indigo-50"): 5.79,
    ("amber-800", "indigo-50"): 6.34,
}


def test_reflex_status_text_light_halves_clear_every_light_tint() -> None:
    for classes in (palette.REFLEX_ERROR_TEXT_CLASS, palette.REFLEX_WARNING_TEXT_CLASS):
        light, _ = _shades(classes, "text")
        tints = set(palette.REFLEX_PAGE_TINTS.values())
        worst = min(tints, key=lambda t: contrast_ratio(TW[light], TW[t]))
        _check(
            (light, worst),
            LIGHT_STATUS_TEXT_WORST_ROWS[(light, worst)],
            FLOOR_BODY_TEXT,
        )


#: The Reflex stack tracked in this repo. The hte and private deployments fix
#: their own panels in their own repositories.
DARK_GUARD_GLOBS: Final[tuple[str, ...]] = (
    "helao/ui/reflex/**/*.py",
    "helao/deploy/base/servers/**/reflex/**/*.py",
    "helao/deploy/test/servers/**/reflex/**/*.py",
)


def _unpaired_sites(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    return [
        f"{_relative(path)}:{node.lineno}: {unpaired_utilities(node.value)}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
        and node.value not in palette.REFLEX_MODE_INVARIANT_CLASSES
        and unpaired_utilities(node.value)
    ]


def test_reflex_stack_has_no_unpaired_colour_utility() -> None:
    """Spec §3: a colour utility without a dark: partner renders light-only."""
    sites = [
        site
        for pattern in DARK_GUARD_GLOBS
        for path in sorted(REPO_ROOT.glob(pattern))
        for site in _unpaired_sites(path)
    ]
    assert sites == [], (
        f"{len(sites)} unpaired colour utilities; move each into a palette "
        "constant that carries both modes:\n  " + "\n  ".join(sites)
    )


def test_the_dark_guard_globs_match_files() -> None:
    for pattern in DARK_GUARD_GLOBS:
        assert list(REPO_ROOT.glob(pattern)), f"{pattern} matched nothing"


# /logs row colours on the dark table body (REFLEX_TABLE_BODY_CLASS).
DARK_LOG_ROWS: Final[dict[tuple[str, str], float]] = {
    ("slate-400", "slate-950"): 7.87,  # DEBUG
    ("slate-200", "slate-950"): 16.36,  # INFO
    ("amber-400", "slate-950"): 12.08,  # WARNING
    ("red-400", "slate-950"): 7.29,  # ERROR / CRITICAL / ALERT
}


@pytest.mark.parametrize("pair", sorted(DARK_LOG_ROWS))
def test_dark_log_level_contrast(pair: tuple[str, str]) -> None:
    _check(pair, DARK_LOG_ROWS[pair], FLOOR_BODY_TEXT)


def _var_name(css: str) -> str:
    return css.removeprefix("var(").removesuffix(")")


def test_log_level_css_resolves_to_log_level_text_in_light_mode() -> None:
    assert set(palette.LOG_LEVEL_CSS) == set(palette.LOG_LEVEL_TEXT)
    for level, css in palette.LOG_LEVEL_CSS.items():
        light, dark = palette.REFLEX_CSS_VARS[_var_name(css)]
        assert light == palette.LOG_LEVEL_TEXT[level], level
        assert (_name_of(dark), "slate-950") in DARK_LOG_ROWS, level


def test_log_level_text_stays_hex_for_the_cli() -> None:
    """`helao logs` turns these into ANSI colours; a var() would print nothing."""
    assert all(
        re.fullmatch(r"#[0-9a-f]{6}", c) for c in palette.LOG_LEVEL_TEXT.values()
    )


def test_reflex_theme_css_declares_every_var_in_both_blocks() -> None:
    css = palette.reflex_theme_css()
    root, dark = css.split(".dark {")
    assert root.startswith(":root {")
    for name, (light, dark_value) in palette.REFLEX_CSS_VARS.items():
        assert f"{name}: {light}" in root
        assert f"{name}: {dark_value}" in dark
    for name, value in palette.CHART_CHROME.items():
        assert f"{name}: {value}" in root


DARK_CHART_BG: Final[str] = "slate-900"

CHART_DARK_SURFACE_ROWS: Final[dict[tuple[str, str], tuple[float, float]]] = {
    ("--chart-grid", "--chart-bg"): (1.72, FLOOR_SURFACE),
    ("--chart-axis", "--chart-bg"): (6.96, FLOOR_TRACE),
    ("--chart-selection", "--chart-bg"): (8.33, FLOOR_CONTROL),
    ("--chart-zoom-selection", "--chart-bg"): (10.71, FLOOR_CONTROL),
    ("--chart-focus", "--chart-bg"): (8.33, FLOOR_CONTROL),
    ("--chart-modebar-focus", "--chart-bg"): (8.33, FLOOR_CONTROL),
    ("--chart-text", "--chart-bg"): (12.02, FLOOR_BODY_TEXT),
    ("--chart-annotation-text", "--chart-bg"): (12.02, FLOOR_BODY_TEXT),
}


def _dark_chrome(name: str) -> str:
    return {**palette.CHART_CHROME, **palette.CHART_CHROME_DARK}[name]


def test_chart_chrome_dark_values() -> None:
    assert set(palette.CHART_CHROME_DARK) <= set(palette.CHART_CHROME)
    assert palette.CHART_CHROME_DARK == {
        "--chart-bg": TW["slate-900"],
        "--chart-grid": TW["slate-700"],
        "--chart-text": TW["slate-300"],
        "--chart-annotation-text": TW["slate-300"],
        "--chart-crosshair": "rgba(241, 245, 249, 0.42)",
        "--chart-legend-bg": TW["slate-800"],
        "--chart-modebar-bg": TW["slate-900"],
        "--chart-modebar-active": TW["slate-800"],
        "--chart-focus": TW["sky-400"],
        "--chart-modebar-focus": TW["sky-400"],
        "--chart-selection": TW["sky-400"],
        "--chart-selection-fill": "rgba(56, 189, 248, 0.12)",
        "--chart-zoom-selection": TW["sky-300"],
        "--chart-zoom-selection-fill": "rgba(125, 211, 252, 0.12)",
    }


@pytest.mark.parametrize("pair", sorted(CHART_DARK_SURFACE_ROWS))
def test_dark_chart_surface_contrast(pair: tuple[str, str]) -> None:
    published, floor = CHART_DARK_SURFACE_ROWS[pair]
    measured = contrast_ratio(_dark_chrome(pair[0]), _dark_chrome(pair[1]))
    assert measured == pytest.approx(published, abs=0.01), f"{pair}: {measured:.2f}"
    assert measured >= floor


def test_dark_axis_reads_stronger_than_dark_grid() -> None:
    bg = _dark_chrome("--chart-bg")
    assert contrast_ratio(_dark_chrome("--chart-axis"), bg) > contrast_ratio(
        _dark_chrome("--chart-grid"), bg
    )


def test_reflex_theme_css_carries_the_dark_chart_block() -> None:
    _, dark = palette.reflex_theme_css().split(".dark {")
    for name, value in palette.CHART_CHROME_DARK.items():
        assert f"{name}: {value}" in dark


# Colours the server bakes into xy specs cannot follow the mode, so each must
# clear its floor on BOTH chart backgrounds (spec §4). role -> (shade, floor,
# on white, on slate-900). Node and segment fills are absent on purpose: they
# carry their own label (GROUP_LABEL_COLORS, measured on the fill), so their
# contrast does not depend on the mode.
SPEC_BAKED_ROWS: Final[dict[str, tuple[str, float, float, float]]] = {
    "SERIES[0]": ("red-600", FLOOR_TRACE, 4.83, 3.70),
    "SERIES[1]": ("blue-600", FLOOR_TRACE, 5.17, 3.45),
    "SERIES[2]": ("green-600", FLOOR_TRACE, 3.30, 5.42),
    "SERIES[3]": ("orange-600", FLOOR_TRACE, 3.56, 5.02),
    "SERIES[4]": ("violet-600", FLOOR_TRACE, 5.70, 3.13),
    "SERIES[5]": ("amber-800", FLOOR_TRACE, 7.09, 2.52),
    "SERIES[6]": ("pink-500", FLOOR_TRACE, 3.53, 5.06),
    "SERIES[7]": ("slate-500", FLOOR_TRACE, 4.76, 3.75),
    "SERIES[8]": ("cyan-600", FLOOR_TRACE, 3.68, 4.85),
    "SERIES[9]": ("fuchsia-600", FLOOR_TRACE, 4.71, 3.79),
    "AVERAGE_SPECTRUM": ("slate-300", FLOOR_SURFACE, 1.48, 12.02),
    "WINDOW_BAND": ("sky-600", FLOOR_CONTROL, 4.10, 4.36),
    "GROUP_PULSE_DISPATCH": ("violet-600", FLOOR_CONTROL, 5.70, 3.13),
    # ternary edges bake CHART_CHROME["--chart-axis"] (timeline partitions do
    # too, but they divide two segment fills rather than sit on the background)
    "--chart-axis": ("slate-400", FLOOR_TRACE, 2.56, 6.96),
    # graph edges are stroked in the server state's colour
    "GROUP_STATE_COLORS[idle]": ("slate-600", FLOOR_TRACE, 7.58, 2.36),
    "GROUP_STATE_COLORS[busy]": ("sky-700", FLOOR_TRACE, 5.93, 3.01),
    "GROUP_STATE_COLORS[error]": ("red-600", FLOOR_TRACE, 4.83, 3.70),
    "GROUP_STATE_COLORS[estop]": ("rose-800", FLOOR_TRACE, 8.02, 2.23),
    "GROUP_STATE_COLORS[unreachable]": ("amber-700", FLOOR_TRACE, 5.02, 3.56),
}


def _baked(role: str) -> str:
    if role.startswith("SERIES["):
        return palette.SERIES[int(role[len("SERIES[") : -1])]
    if role.startswith("GROUP_STATE_COLORS["):
        return palette.GROUP_STATE_COLORS[role[len("GROUP_STATE_COLORS[") : -1]]
    if role.startswith("--"):
        return palette.CHART_CHROME[role]
    return getattr(palette, role)


@pytest.mark.parametrize("role", sorted(SPEC_BAKED_ROWS))
def test_spec_baked_colour_clears_its_floor_on_both_chart_backgrounds(role) -> None:
    shade, floor, on_light, on_dark = SPEC_BAKED_ROWS[role]
    assert _baked(role) == TW[shade], f"{role} is not {shade}"
    _check((shade, "white"), on_light, floor)
    _check((shade, DARK_CHART_BG), on_dark, floor)


def test_spec_baked_rows_use_both_chart_backgrounds() -> None:
    assert palette.CHART_CHROME["--chart-bg"] == WHITE
    assert palette.CHART_CHROME_DARK["--chart-bg"] == TW[DARK_CHART_BG]


def test_no_single_shade_carries_body_text_on_both_chart_backgrounds() -> None:
    """Why GROUP_EDGE_TEXT is a CSS var, not one shade (spec §4 fallback)."""
    darkest_ok_on_white = 1.05 / FLOOR_BODY_TEXT - 0.05
    lightest_ok_on_dark = (
        FLOOR_BODY_TEXT * (_luminance(TW[DARK_CHART_BG]) + 0.05) - 0.05
    )
    assert lightest_ok_on_dark > darkest_ok_on_white


def test_group_edge_text_is_a_mode_switched_var() -> None:
    assert palette.GROUP_EDGE_TEXT == "var(--helao-group-edge-text)"
    light, dark = palette.REFLEX_CSS_VARS["--helao-group-edge-text"]
    assert contrast_ratio(light, WHITE) == pytest.approx(10.35, abs=0.01)
    assert contrast_ratio(dark, TW[DARK_CHART_BG]) == pytest.approx(12.02, abs=0.01)
