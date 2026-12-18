"""The single source of every colour used by the HELAO UIs.

Both UI stacks resolve their colours here: the Bokeh documents (visualizers, the
operator, the data browser, the aligners) and the Reflex pages. This module is
deliberately **dependency-free** — no bokeh, no reflex, no matplotlib, stdlib
only — so either stack and the tests can import it freely.

Two rules govern edits:

1. **Nothing outside this module may hold a raw colour literal.** That is
   enforced by the AST sweeper in ``helao/core/tests/test_palette.py``, which
   exempts this file (and ``bokeh_theme.py``) by exact path, because these two
   are the modules that are *supposed* to hold literals.
2. **Consumers resolve their constants at module scope.** A mistyped ``TW`` key
   is a ``KeyError``; raised at import it is a loud crash, but raised inside a
   Bokeh document factory it is a blank page with nothing in the log. So write
   ``_ARM_TRACE = TW["cyan-600"]`` at module level, not ``TW["cyan-600"]``
   inline at the call site.

The shades are Tailwind's default palette. ``TW`` is the generic accessor;
role-named constants below give the shades their meaning. Deployment-specific
role names deliberately do **not** live here (this repo is a public remote) —
a deployment defines its own role-named constants over ``TW`` in its own files.
"""

from typing import Final, Mapping

# ---------------------------------------------------------------------------
# Generic shade table
# ---------------------------------------------------------------------------
# Every shade that any role below, or any deployment mapping, needs. Keys are
# ``<family>-<step>``; a key that does not match ``^[a-z]+-(50|[1-9]00|950)$``
# is rejected by the tests, so plain names such as "white" are role constants
# rather than TW entries.
TW: Final[Mapping[str, str]] = {
    # neutral ramp — slate throughout; the palette uses no other grey family
    "slate-50": "#f8fafc",
    "slate-100": "#f1f5f9",
    "slate-300": "#cbd5e1",
    "slate-400": "#94a3b8",
    "slate-500": "#64748b",
    "slate-600": "#475569",
    "slate-700": "#334155",
    "slate-800": "#1e293b",
    "slate-900": "#0f172a",
    "slate-950": "#020617",
    "red-50": "#fef2f2",
    "red-400": "#f87171",
    "red-500": "#ef4444",
    "red-600": "#dc2626",
    "red-700": "#b91c1c",
    "red-900": "#7f1d1d",
    "red-950": "#450a0a",
    "orange-600": "#ea580c",
    "amber-50": "#fffbeb",
    "amber-200": "#fde68a",
    "amber-500": "#f59e0b",
    "amber-700": "#b45309",
    "amber-800": "#92400e",
    "yellow-400": "#facc15",
    "yellow-700": "#a16207",
    "green-500": "#22c55e",
    "green-600": "#16a34a",
    "green-700": "#15803d",
    "lime-50": "#f7fee7",
    "emerald-50": "#ecfdf5",
    "teal-50": "#f0fdfa",
    "emerald-100": "#d1fae5",
    "emerald-600": "#059669",
    "emerald-700": "#047857",
    "teal-600": "#0d9488",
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
    "sky-600": "#0284c7",
    "sky-700": "#0369a1",
    "blue-100": "#dbeafe",
    "blue-600": "#2563eb",
    "blue-700": "#1d4ed8",
    "indigo-50": "#eef2ff",
    "violet-50": "#f5f3ff",
    "purple-50": "#faf5ff",
    "violet-100": "#ede9fe",
    "violet-600": "#7c3aed",
    "violet-700": "#6d28d9",
    "purple-800": "#6b21a8",
    "fuchsia-600": "#c026d3",
    "pink-50": "#fdf2f8",
    "blue-50": "#eff6ff",
    "pink-400": "#f472b6",
    "pink-500": "#ec4899",
    # The /control page canvas. A rose rather than a sixth cool tint because it
    # is the only 50-level shade well separated from the other five, and a
    # faintly cautionary canvas suits the one page whose buttons energise
    # hardware. It is *not* in the red/ESTOP family: red-700 upward is what
    # carries danger here, and rose-50 at 16.25 against slate-900 is a page
    # background, not a warning.
    "rose-50": "#fff1f2",
    # The /retire canvas: warm and cautionary, for the page that deletes
    # metadata rows. Deliberately not in the red/ESTOP family, for the same
    # reason as rose-50 above: red-700 upward carries danger, this is a
    # page background.
    "orange-50": "#fff7ed",
    # Reflex dark mode (spec 2026-12-17). The -950s are the dark page canvases,
    # one per light -50 tint; 900/200/400 are the dark table header, header
    # text and border; the 400s are also the dark-mode button fills.
    "amber-400": "#fbbf24",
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
    "slate-200": "#e2e8f0",
    "teal-950": "#042f2e",
    "violet-200": "#ddd6fe",
    "violet-400": "#a78bfa",
    "violet-900": "#4c1d95",
    "violet-950": "#2e1065",
    "yellow-950": "#422006",
}

WHITE: Final[str] = "#ffffff"

# ---------------------------------------------------------------------------
# Surfaces
# ---------------------------------------------------------------------------
PAGE_BG: Final[str] = TW["slate-50"]
"""The page canvas — ``html``/``body``, behind every panel.

**Distinct from :data:`PANEL_BG` on purpose, and it must stay that way.** Before
this palette existed the page was Bokeh's default white and panels were
``#D6DBDF``, giving a recessed-panel look: light canvas, mid-tone panel, light
plot area. An earlier draft pointed both the canvas and the panels at
``PANEL_BG``, which collapsed that hierarchy — the section panels became
invisible against the page on every visualizer, the operator, and the data
browser, because a 1.0:1 "contrast" is no contrast.

``slate-50`` restores the separation at 1.42:1, within a hair of the original
white's 1.48:1, while keeping the canvas in the slate family so it does not read
as stark white against slate panels. ``test_page_and_panel_are_distinct``
guards the collapse.
"""

PANEL_BG: Final[str] = TW["slate-300"]
"""Panel / layout background. Replaces ``#D6DBDF`` across both stacks.

Sits *between* :data:`PAGE_BG` behind it and :data:`SURFACE_WHITE` plot areas
inside it. Also the figure ``border_fill_color``, so a figure reads as flush
within its panel rather than as a card floating on one.
"""

PANEL_BORDER: Final[str] = TW["slate-400"]
"""Hairline around a :data:`PANEL_BG` section in the Bokeh stack.

One step darker than the panel it outlines, which is what the border is for:
:data:`PAGE_BG` separates panels from the canvas at 1.42:1, but two panels
stacked in the same column meet at an edge with *no* luminance step at all, so a
tall page reads as one undivided slab. The border draws that missing edge.

1.73:1 against :data:`PANEL_BG` and 2.45:1 against :data:`PAGE_BG` — clears the
1.20 neighbouring-surface floor from both sides, which it has to, since the line
has panel on one side and canvas on the other. ``slate-500`` also clears (3.21
and 4.55) but at 1px reads as a drawn rule dividing two regions rather than as
the edge of one; the ask was a thin border, so the lighter of the two shades
that clear is the right one.
"""

PANEL_BORDER_WIDTH: Final[str] = "1px"
"""Width of the :data:`PANEL_BORDER` hairline.

A length rather than a hue, kept beside the colour because
:func:`panel_styles` is the only consumer of either and a test can read a
constant. 1px because the border marks an edge; anything heavier competes with
the figure frames inside the panel.
"""

SURFACE_WHITE: Final[str] = WHITE
"""Tree overflow panels, input fields, and figure plot areas."""

SURFACE_ALT: Final[str] = TW["slate-50"]
"""The faint off-white surface; replaces Radix ``var(--gray-2)``."""

PLAN_PANEL_NONQUEUED_BG: Final[str] = TW["sky-100"]
""""Non-queued" plan panel. Replaces ``#AED6F1``.

1.29:1 against :data:`PANEL_BG`, clearing the 1.20 neighbouring-surface floor.

``sky-200`` is the *nearest* shade to the original ``#AED6F1`` but sits at
1.12:1, so it was lifted one step along the same ramp. Going the other way does
not work: ``sky-300`` measures the same 1.12:1, because it sits symmetrically on
the far side of ``PANEL_BG``'s luminance, and ``sky-400`` clears the surface
floor only by dropping muted text on this panel to 3.54:1. Staying in the sky
ramp matters because the tint is categorical — it marks a plan item as *not
queued* — so a neutral like ``slate-100`` would clear the floor while discarding
the signal.
"""

PARAM_INPUT_BG: Final[str] = TW["amber-200"]
"""Operator param-input blocks and plate-map fill/border. Replaces ``#F9E79F``."""

# ---------------------------------------------------------------------------
# Reflex functional-section colour
# ---------------------------------------------------------------------------
REFLEX_PAGE_TINTS: Final[Mapping[str, str]] = {
    "/": "slate-50",
    "/live": "sky-50",
    "/action": "violet-50",
    "/operator": "amber-50",
    "/browser": "emerald-50",
    "/control": "rose-50",
    "/composition": "lime-50",
    "/uvvis": "cyan-50",
    "/xafs": "teal-50",
    "/xrds": "yellow-50",
    "/retire": "orange-50",
    "/quarantine": "red-50",
    "/logs": "indigo-50",
    "/group": "pink-50",
    "/runners": "blue-50",
    "/versions": "purple-50",
}
"""One page canvas per Reflex route — the functional-section signal.

Values are TW shade **names**, not hex, and that is the load-bearing choice.
Each name has to yield two things that must never drift apart: ``TW[name]`` for
the contrast matrix in ``test_palette.py``, and ``f"bg-{name}"`` for the
Tailwind utility the component actually carries. The Reflex stack reaches its
colours through utility classes rather than inline hex, so a hex constant here
would be unusable at the call site, while a hand-written class string at the
call site would be unmeasurable here.

Distinct from :data:`PAGE_BG`, which is the **Bokeh** canvas. The ``"/"`` entry
happens to name the same shade; that is a coincidence of both wanting the
faintest neutral, not a shared constant. Changing one must not move the other.

Every tint clears the 4.5 body floor against :data:`BODY_TEXT` (16.25–17.25)
and against :data:`REFLEX_MUTED_TEXT` (6.90–7.32). ``slate-500`` does not: it
measures 4.34 on ``violet-50`` and 4.46 on ``sky-50``, and clears the floor on
``emerald-50`` by 0.02 — which is why muted text in the Reflex stack is a step
darker than the ``slate-500`` that serves the same role on white.

``lime-50`` was chosen by measurement, not by taste. Of the four unused
50-level candidates it is the only one both further from its nearest existing
tint (ΔE 5.30 to ``amber-50``) than the existing tints are from each other
(their minimum pairwise ΔE is 3.21), and leaving every table border's weakest
surface unchanged. ``indigo-50`` fails both: ΔE 2.25 to ``violet-50``, and it
becomes the worst surface for all five borders.
"""

REFLEX_PAGE_TINTS_DARK: Final[Mapping[str, str]] = {
    route: shade.removesuffix("-50") + "-950"
    for route, shade in REFLEX_PAGE_TINTS.items()
}
"""Dark-mode canvas per route: the ``-950`` of each light ``-50`` tint.

The route keeps its hue as a dark canvas, so "which page am I on" survives the
switch (spec 2026-12-17, owner decision 1). Measured in ``test_palette.py``.
"""

REFLEX_TABLE_HUES: Final[Mapping[str, tuple[str, str, str]]] = {
    "sequence": ("violet-100", "violet-700", "violet-600"),
    "experiment": ("blue-100", "blue-700", "blue-600"),
    "action": ("cyan-100", "cyan-700", "cyan-600"),
    "server": ("slate-100", "slate-700", "slate-600"),
    "browser": ("emerald-100", "emerald-700", "emerald-600"),
}
"""Per-table hue by table *kind*: ``(header background, header text, border)``.

Keyed by kind rather than by tab, so the Queues and History views of the same
object type read as the same thing — which is the whole point of colouring by
function. Shade names, for the same reason as :data:`REFLEX_PAGE_TINTS`.

**Table bodies stay white.** Only the header row carries saturation; a tinted
body makes the data harder to read and would need every cell's text re-measured
against it. Zebra striping, if any is ever added, stays ``slate-50``.

Each header text clears the 4.5 body floor on its own header background
(4.79–9.45). Each 600-level border clears the 3.0 non-text floor against every
entry in :data:`REFLEX_PAGE_TINTS`, worst case ``cyan-600`` at 3.29 on
``indigo-50``.
"""

REFLEX_TABLE_HUES_DARK: Final[Mapping[str, tuple[str, str, str]]] = {
    "sequence": ("violet-900", "violet-200", "violet-400"),
    "experiment": ("blue-900", "blue-200", "blue-400"),
    "action": ("cyan-900", "cyan-200", "cyan-400"),
    "server": ("slate-900", "slate-200", "slate-400"),
    "browser": ("emerald-900", "emerald-200", "emerald-400"),
}
"""Dark-mode ``(header background, header text, border)`` per table kind.

Same family as the light triple. Header text measures 7.29-14.48 on its 900.
The border is the 400 rather than an 800, because the border has to stand off
a *dark* canvas: worst case ``violet-400`` at 4.92 on ``cyan-950``. Table bodies
stay transparent; the two that paint a body use ``REFLEX_TABLE_BODY_CLASS``.
"""

REFLEX_MUTED_TEXT: Final[str] = "slate-600"
"""Muted text throughout the Reflex stack, as a TW shade name.

One value rather than the Bokeh stack's two surface-keyed roles
(:data:`MUTED_TEXT_ON_WHITE` / :data:`MUTED_TEXT_ON_PANEL`), because every
Reflex page now sits on a tint and two of the five cannot carry ``slate-500``
at all. A per-route muted role would be the *consistent* generalisation of the
Bokeh split, and it is deliberately not what this is: it would mean a caption
changing shade as you navigate, to buy back a step of lightness on three
surfaces. One shade that clears the floor on all five is the better trade.
"""

REFLEX_MUTED_TEXT_DARK: Final[str] = "slate-400"
"""Muted text on every dark tint: 5.23 (``cyan-950``) to 7.87 (``slate-950``)."""

# ---------------------------------------------------------------------------
# Typefaces
# ---------------------------------------------------------------------------
# Not colours, but the same argument puts them here: one source, two stacks.
# Both stacks reach the families through the constants below, and both deliver
# the two ``@import`` lines through their own document-CSS seam
# (``reflex/app.py``'s ``head_components`` and ``bokeh_theme.GLOBAL_CSS``).
UI_FONT_FALLBACK: Final[str] = (
    "ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "
    '"Segoe UI", Roboto, "Helvetica Neue", Helvetica, Arial, sans-serif'
)
"""What the UI font falls back to, ending in the ``sans-serif`` generic."""

INPUT_FONT_FALLBACK: Final[str] = (
    "ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "
    '"Liberation Mono", "Courier New", monospace'
)
"""What the input font falls back to, ending in the ``monospace`` generic."""

UI_FONT_STACK: Final[str] = f'"IBM Plex Sans Condensed", {UI_FONT_FALLBACK}'
"""Every glyph that is not inside a text field.

**The fallback tail is the entire offline story, and it is a construction
rather than a check.** Stations routinely run with no route to the internet, so
:data:`UI_FONT_IMPORT` will simply fail to fetch — and a failed ``@import``
means nothing more than that the *first* family in a stack is unavailable,
which is the case CSS font fallback already exists to handle. No JS font
detection is involved anywhere, and none should be added: a detector can only
observe the same absence the cascade already handles, and it can do it wrongly.

``test_font_stacks_end_in_a_generic_family`` is the guard. Editing either stack
to end in a named family would leave an offline station rendering in whatever
the browser's last-resort font happens to be.
"""

INPUT_FONT_STACK: Final[str] = f'"Iosevka Web", "Iosevka", {INPUT_FONT_FALLBACK}'
"""Text fields, and monospaced runs (``pre``/``code``) in either stack.

Iosevka is a fixed-pitch face, which is why it also takes the ``mono`` role
rather than only the input role: a station operator reads sample IDs, plate
coordinates and JSON out of these fields, and column alignment is the point.
Same fallback rule as :data:`UI_FONT_STACK`.

**Two Iosevka entries, and both are load-bearing.** The stylesheet at
:data:`INPUT_FONT_IMPORT` names its faces ``Iosevka Web`` (and ``Iosevka Web
Oblique`` for italics) — *not* ``Iosevka``. A stack asking only for ``Iosevka``
therefore ignores the webfont entirely and silently falls through to
``ui-monospace``… except on a developer machine that happens to have Iosevka
installed, where it renders correctly and the bug is invisible. ``Iosevka``
stays as the second entry because it is the name a locally installed copy
answers to, which is the only way an offline station can have Iosevka at all.
"""

UI_FONT_IMPORT: Final[str] = (
    "@import url('https://fonts.googleapis.com/css2"
    "?family=IBM+Plex+Sans+Condensed:wght@400;500;600;700&display=swap');"
)
"""Google Fonts request for the UI family. ``display=swap`` is not optional.

Without it the browser holds text invisible for its font-block period while the
request is outstanding, so a station on a slow or half-dead network renders a
blank page rather than a fallback one.
"""

INPUT_FONT_IMPORT: Final[str] = (
    "@import url('https://iosevka-webfonts.github.io/iosevka/iosevka.css');"
)
"""The Iosevka webfont stylesheet, as the project specified it."""


def font_import_css() -> str:
    """Return the two ``@import`` lines, and nothing else.

    **Must be emitted first in whichever stylesheet carries it.** ``@import`` is
    only valid ahead of every style rule in a stylesheet; a browser drops one
    that appears after a rule, silently, leaving both families unavailable and
    both stacks quietly on their fallbacks. Both callers concatenate this at the
    very top of their document CSS for that reason.
    """
    return f"{UI_FONT_IMPORT}\n{INPUT_FONT_IMPORT}\n"


REFLEX_HEADER_TRIM: Final[str] = "py-1! h-auto!"
"""Height trim for a Radix table header cell: 36px measured, 28px after.

**Padding alone cannot move this number, and that is the whole subtlety.**
Radix's ``.rt-TableCell`` sets ``height: var(--table-cell-min-height)``, which
is ``calc(36px * var(--scaling))`` at sizes 1 and 2 — and ``height`` on a table
cell acts as a *minimum*. Measured: dropping the padding from 8px to 4px on its
own left the cell at exactly 36px, with the extra 8px reappearing as content
box. ``h-auto`` releases the floor; then 4px + a 20px line box gives 28px.

Both utilities carry Tailwind's trailing ``!``, and both need it: Radix Themes
is **unlayered** CSS while Tailwind v4 emits utilities into ``@layer
utilities``, and an unlayered rule outranks every layered one regardless of
specificity. Without the ``!`` the classes reach the element and nothing moves.

Only the *header* is trimmed. ``--table-cell-min-height`` would have been the
smaller change but it is declared per table size and would take the body rows
with it; the complaint was about the header.
"""

GRIDJS_HEADER_FONT_SIZE: Final[str] = "14px"
"""Font size for a gridjs header cell.

gridjs's header inherits nothing useful — it measured 16px while the body text
around it had come down to 12px, so the table read as though its header
belonged to a different page. 14px is one step above the body, which is what a
header wants, and is set in the same rule as the header's hue and padding
because only that rule can reach a ``th.gridjs-th`` at all.
"""

GRIDJS_HEADER_PAD_Y: Final[str] = "4px"
"""Vertical padding for a gridjs header cell, replacing gridjs's own ``14px``.

A length rather than a colour, and so the one non-hue value in this module. It
lives here because it can only be applied from
:func:`reflex_gridjs_header_css` — see that function for why a Tailwind utility
cannot reach a ``th.gridjs-th`` at all — and a constant a test can read beats a
number buried in an f-string.

Measured, not guessed: gridjs's ``14px`` gave a 52.5px header against 49px body
rows. ``4px`` gives 32.5px, a 38% trim. It cannot clip, because the content it
pads is 24px tall either way — the label's ``line-height`` and the sort button
are both 24px — so this value is entirely slack above and below the glyphs.
Horizontal padding is deliberately left at gridjs's ``24px``: the complaint was
header *height*, and narrowing the columns was no part of it.
"""


def reflex_page_class(route: str) -> str:
    """Return the Tailwind utilities painting *route*'s page canvas.

    ``min-h-screen`` is part of the answer, not decoration: without it the tint
    stops at the bottom of the content box and the viewport below it stays the
    browser default, so a short page reads as two colours.

    Args:
        route: A key of :data:`REFLEX_PAGE_TINTS`.

    Raises:
        KeyError: For an unknown route — loudly, at build time, rather than
            rendering an untinted page that looks merely unfinished.
    """
    return (
        f"bg-{REFLEX_PAGE_TINTS[route]} dark:bg-{REFLEX_PAGE_TINTS_DARK[route]}"
        " min-h-screen"
    )


#: Tailwind utilities for a digital-output control, by the state it reports.
#:
#: Three entries because a digital output has three states, and the third is
#: not a shade of the second: a line nobody has read is *unknown*, and on the
#: NI server — which cannot read its outputs back at all — it may well be
#: energised. Painting unknown like off would make the panel lie by omission,
#: so it takes the amber that reads as "attention", distinct from both.
#:
#: ``emerald-700`` and ``amber-700``, not the 600s: white on ``emerald-600`` is
#: 3.77, under the 4.5 body floor, and the label is body text on a control.
#: Measured 5.48 and 5.02 at the 700s. Off is white with a ``slate-400`` edge —
#: the same hairline every section carries, so an off control reads as an empty
#: box rather than as a fourth colour.
REFLEX_CONTROL_STATE_CLASSES: Final[Mapping[str, str]] = {
    "on": "bg-emerald-700 text-white dark:bg-emerald-400 dark:text-slate-950",
    "off": (
        "bg-white text-slate-900 border border-slate-400"
        " dark:bg-slate-950 dark:text-slate-100 dark:border-slate-400"
    ),
    "unknown": "bg-amber-700 text-white dark:bg-amber-400 dark:text-slate-950",
}
"""Per-state control-button utilities; see the comment above.

Dark mode: an ``X-400`` fill with a ``slate-950`` label, because the 700s
fall under the 3.0 control floor on the dark canvases (2.42-3.11 on
``rose-950``).
"""

REFLEX_CONTROL_READ_CLASS: Final[str] = (
    "bg-sky-700 text-white dark:bg-sky-400 dark:text-slate-950"
)
"""Utilities for the control panel's "read state" button.

Deliberately *not* an entry in :data:`REFLEX_CONTROL_STATE_CLASSES`: that map is
keyed by the state of a line, and this button has no line and no state — it is
an action. Sharing the map would invite a fourth "state" that no digital output
can ever be in.

``sky-700`` is :data:`BUTTON_PRIMARY_BG` exactly, so the button reads the same
in both UI stacks — the Bokeh half gets it from ``button_type="primary"``.
White on it is 5.93, and it is 5.40 against the ``/control`` canvas, so it is
legible as a control and distinct from all three state colours.

Dark mode: an ``X-400`` fill with a ``slate-950`` label, because the 700s
fall under the 3.0 control floor on the dark canvases (2.42-3.11 on
``rose-950``).
"""


def reflex_control_button_class(state: str) -> str:
    """Return the Tailwind utilities for a control reporting *state*.

    Args:
        state: ``"on"``, ``"off"`` or ``"unknown"``.

    Raises:
        KeyError: For anything else — loudly, rather than rendering a control
            whose colour says nothing about the line it drives.
    """
    return REFLEX_CONTROL_STATE_CLASSES[state]


#: Tailwind utilities for a motion axis's move button, by whether the move has
#: been confirmed.
#:
#: Two entries, because a move button has exactly two states a *colour* has to
#: carry: it is about to ask, or it is about to go. They take the same two hues
#: the Bokeh half reaches through ``button_type`` — ``sky-700`` is
#: :data:`BUTTON_PRIMARY_BG` and ``amber-700`` is :data:`BUTTON_WARNING_BG` —
#: so a move button reads the same in both stacks rather than merely being
#: styled in both.
#:
#: Armed shares ``amber-700`` with the digital outputs' *unknown*
#: (:data:`REFLEX_CONTROL_STATE_CLASSES`), and that is the intended reading:
#: amber is this page's "attention" on both halves, and the two are never the
#: same widget — a digital control carries its line's name and state, an armed
#: move carries the word "Confirm". Giving armed its own hue would have to
#: come out of the rose family the ``/control`` canvas already uses, putting it
#: next to the stop button, which is the one confusion worth spending a colour
#: to avoid.
#:
#: Measured white-on-surface (4.5 body floor) and surface-on-``rose-50`` (3.0
#: control floor): ``sky-700`` 5.93 / 5.40, ``amber-700`` 5.02 / 4.57.
#:
#: An axis with no configured scale gets no third entry — its move control is
#: *disabled* rather than recoloured, so Radix's own disabled treatment carries
#: it and no colour has to mean "you cannot press this".
REFLEX_MOTION_MOVE_CLASSES: Final[Mapping[str, str]] = {
    "ready": "bg-sky-700 text-white dark:bg-sky-400 dark:text-slate-950",
    "armed": "bg-amber-700 text-white dark:bg-amber-400 dark:text-slate-950",
}
"""Per-arm-state move-button utilities; see the comment above.

Dark mode: an ``X-400`` fill with a ``slate-950`` label, because the 700s
fall under the 3.0 control floor on the dark canvases (2.42-3.11 on
``rose-950``).
"""

REFLEX_MOTION_STOP_CLASS: Final[str] = (
    "bg-red-700 text-white dark:bg-red-400 dark:text-slate-950"
)
"""Utilities for a motion server's stop button.

``red-700`` is :data:`BUTTON_DANGER_BG` exactly, which is what the Bokeh half
gets from ``button_type="danger"``. Deliberately **not** the ESTOP red
(:data:`ESTOP_BG`, ``red-900``): this button halts one server's axes with the
motors still energised, and painting it as the estop would claim an authority
it does not have.

White on it is 6.47, and it is 5.89 against the ``/control`` canvas — the
strongest of the three buttons on the page against both, which is the right
place for the emphasis to land.

Dark mode: an ``X-400`` fill with a ``slate-950`` label, because the 700s
fall under the 3.0 control floor on the dark canvases (2.42-3.11 on
``rose-950``).
"""

REFLEX_MOTION_INPUT_CLASS: Final[str] = (
    "bg-white text-slate-900 border border-slate-500"
    " dark:bg-slate-950 dark:text-slate-100 dark:border-slate-400"
)
"""Utilities for a motion axis's move-value field.

A white field on the ``rose-50`` canvas, so the one editable thing in a row of
readouts is visibly editable. The hairline is a step darker than the
``slate-400`` the *off* control carries: that border separates a white fill
from a white-ish card, while this one has to hold the 3.0 control floor against
both the field (``slate-500`` on white, 4.76) and the canvas around it
(4.33). ``border-slate-500`` is not ``text-slate-500`` — the shade is too light
for body text on these tints and only ever appears here as an edge.
"""

REFLEX_MOTION_READOUT_CLASS: Final[str] = "font-mono text-slate-900 dark:text-slate-100"
"""Utilities for the dual-unit coordinate readout.

Monospaced because the readout is two numbers that change together and a
proportional face makes the digits jump sideways as they do — the same reason
:data:`INPUT_FONT_STACK` exists for the Bokeh input fields. ``slate-900`` is
body text, 16.25 on the ``/control`` canvas and 17.85 on a white card, so the
``"?"`` an unread axis renders is as legible as a coordinate.
"""


def reflex_motion_move_class(state: str) -> str:
    """Return the Tailwind utilities for a move button in *state*.

    Args:
        state: ``"ready"`` or ``"armed"``.

    Raises:
        KeyError: For anything else — loudly at build time, rather than a move
            button whose colour does not say whether the next click moves a
            stage.
    """
    return REFLEX_MOTION_MOVE_CLASSES[state]


REFLEX_PSTAT_STOP_CLASS: Final[str] = (
    "bg-red-700 text-white dark:bg-red-400 dark:text-slate-950"
)
"""Utilities for a potentiostat panel's stop-measurement button.

``red-700`` is :data:`BUTTON_DANGER_BG`, which is exactly what the Bokeh
potentiostat panels reach through ``button_type="danger"`` — so the two stacks'
stop buttons are the same colour by construction rather than by coincidence.

The same utilities as :data:`REFLEX_MOTION_STOP_CLASS`, and a separate constant
on purpose: these are two different halts on two different pages (one aborts a
measurement on ``/action``, the other stops a stage on ``/control``), and a
shared constant would mean re-tinting one silently re-tints the other. Neither
is the ESTOP red (:data:`ESTOP_BG`, ``red-900``): aborting one server's
measurement is not the station-wide cascade, and painting it as one would claim
an authority it does not have.

White on it is 6.47, and it is 5.90 against the ``/action`` canvas
(``violet-50``) and 6.07 against ``/live``'s ``sky-50`` — clear of the 3.0
control floor on either page a potentiostat panel can be mounted on.

Dark mode: an ``X-400`` fill with a ``slate-950`` label, because the 700s
fall under the 3.0 control floor on the dark canvases (2.42-3.11 on
``rose-950``).
"""


def reflex_header_class(kind: str) -> str:
    """Return the Tailwind utilities for *kind*'s table header cells.

    Carries :data:`REFLEX_HEADER_TRIM` as well as the hue, so the operator's
    queue and history tables and the data browser's table trim together —
    every Radix header cell in the Reflex stack takes its class from here.
    Radix components *do* forward ``class_name``, so unlike ``rx.data_table``
    the utility route works here; see the constant for the two cascade facts
    that make it work.

    Args:
        kind: A key of :data:`REFLEX_TABLE_HUES`.
    """
    background, text, _ = REFLEX_TABLE_HUES[kind]
    dark_background, dark_text, _ = REFLEX_TABLE_HUES_DARK[kind]
    return (
        f"bg-{background} text-{text} dark:bg-{dark_background}"
        f" dark:text-{dark_text} {REFLEX_HEADER_TRIM}"
    )


def reflex_table_class(kind: str) -> str:
    """Return the Tailwind utilities for *kind*'s 3px left border.

    Carried by the table's container rather than the header row, so the marker
    runs the full height of the table and stays visible while the body scrolls.

    Args:
        kind: A key of :data:`REFLEX_TABLE_HUES`.
    """
    return (
        f"border-l-[3px] border-{REFLEX_TABLE_HUES[kind][2]}"
        f" dark:border-{REFLEX_TABLE_HUES_DARK[kind][2]}"
    )


def reflex_muted_text_class() -> str:
    """Return the Tailwind utility for muted text on any Reflex page tint."""
    return f"text-{REFLEX_MUTED_TEXT} dark:text-{REFLEX_MUTED_TEXT_DARK}"


def reflex_gridjs_header_css() -> str:
    """Return the CSS giving the data browser's gridjs header its table hue.

    **The one place in the Reflex stack that needs CSS rather than a utility
    class, for two independent reasons.** ``rx.data_table`` does not forward
    ``class_name`` to the grid it renders, so the utility never reaches the DOM
    at all — and even when it does, gridjs ships ``th.gridjs-th`` as *unlayered*
    CSS while Tailwind v4 emits utilities into ``@layer utilities``, which every
    unlayered rule outranks regardless of specificity. Verified both ways with
    ``getComputedStyle``: the class was absent from the element and no matching
    rule existed in any stylesheet.

    Authored here rather than at the call site because a CSS ``color:``
    declaration is exactly what the sweeper in ``test_palette.py`` flags, and
    this module is one of the two it exempts. ``bokeh_theme.py``'s ``GLOBAL_CSS``
    is the same arrangement for the other stack.

    Selectors are prefixed with ``.gridjs-container`` to outrank gridjs's own
    ``th.gridjs-th`` (0,1,1) and ``th.gridjs-th-sort:hover`` (0,2,1) on
    specificity rather than on source order, which ``head_components`` does not
    control. Hover and focus repeat the resting background on purpose: the only
    in-family step up is ``emerald-200``, which drops the header text to 4.28 and
    would need a standing contrast exception to ship. The ``cursor: pointer``
    gridjs already sets on a sortable header carries the affordance instead.

    The rule also trims the header's **vertical** padding, and has to: gridjs's
    own ``th.gridjs-th`` sets ``14px``, which measured a 52.5px header row —
    *taller* than the 49px body rows below it despite holding one line of text.
    Only ``padding-top``/``padding-bottom`` are set, never the ``padding``
    shorthand, so the 24px horizontal padding keeps the columns' breathing room.
    ``GRIDJS_HEADER_PAD_Y`` is safe against clipping because the header's content
    box is 24px whether it holds the label (``line-height: 24px``) or the sort
    button (24px tall), so the padding is pure slack on both; measured 32.5px
    after, with the sort icon 4px clear of each edge.

    It belongs in this same rule rather than a utility class for the reason
    above — a ``th.gridjs-th`` padding declared in ``@layer utilities`` loses to
    gridjs's unlayered one no matter how specific it is.

    :data:`GRIDJS_HEADER_FONT_SIZE` rides along for a third instance of the same
    reason. gridjs takes no Radix ``size`` prop, so its header cannot be brought
    down by the means every other label on the page uses, and it measured 16px
    against 12px body text.
    """
    background, text, _ = REFLEX_TABLE_HUES["browser"]
    fill, ink = TW[background], TW[text]
    return (
        f".gridjs-container th.gridjs-th,"
        f".gridjs-container th.gridjs-th.gridjs-th-sort:hover,"
        f".gridjs-container th.gridjs-th.gridjs-th-sort:focus"
        f" {{ background-color: {fill}; color: {ink};"
        f" font-size: {GRIDJS_HEADER_FONT_SIZE};"
        f" padding-top: {GRIDJS_HEADER_PAD_Y}; padding-bottom:"
        f" {GRIDJS_HEADER_PAD_Y}; }}"
    )


def panel_styles(background: str, border: str = PANEL_BORDER) -> dict[str, str]:
    """Return the inline styles painting and outlining one Bokeh section panel.

    Used as ``styles=panel_styles(PANEL_BG)``, **replacing** the ``background=``
    kwarg a section layout used to carry rather than joining it. A dict rather
    than a stylesheet because ``LayoutDOM.styles`` is the only seam that reaches
    a layout container: the container renders into its own shadow root, so no
    ``<head>`` rule can select it, and a ``Theme`` entry for ``Column`` cannot
    tell a section apart from the nested rows and columns inside it — it would
    outline every one of them.

    **Both declarations have to come from the same dict, and this is the whole
    reason the function takes the background at all.** Bokeh 3's
    ``LayoutDOM.background`` is a write-only alias that assigns
    ``styles["background-color"]``, and a ``styles=`` kwarg *replaces* the dict
    rather than merging into it. Passing both therefore silently loses whichever
    came first: measured on Bokeh 3.9.1, ``background=..., styles=...`` yields
    ``{'border': ...}`` with no background at all — every section panel would
    have rendered unpainted, with nothing raised on either side. Passing one dict
    also drops a deprecated property, which is why the call sites no longer use
    ``background=``.

    Args:
        background: Panel fill, e.g. :data:`PANEL_BG`.
        border: Border colour. Defaults to :data:`PANEL_BORDER`, which is the
            right answer for every :data:`PANEL_BG` section and for the
            :data:`PLAN_PANEL_NONQUEUED_BG` one (2.23:1, and darker). A section
            painted a *dark* hue must pass its own: the border has to be darker
            than the panel it outlines, and ``slate-400`` on a ``teal-600`` panel
            would be a lighter line, reading as a highlight rather than an edge.
            The aligner is the only layout with such panels and names its own
            border role beside its own panel roles.

    Returns:
        dict[str, str]: A ``styles`` value for a Bokeh layout container.
    """
    return {
        "background-color": background,
        "border": f"{PANEL_BORDER_WIDTH} solid {border}",
    }


def reflex_font_css() -> str:
    """Return the Reflex stack's font CSS, ``@import`` lines first.

    Three groups of declarations, each answering a different owner of the
    resolved family:

    * ``--font-sans`` / ``--font-mono`` are **Tailwind v4**'s theme variables,
      declared in ``@layer theme`` on ``:root, :host``. Setting them unlayered
      wins, and it is what makes the ``font-sans``/``font-mono`` utilities and
      Tailwind's preflight agree with the rest of the page.
    * ``--default-font-family`` and its five siblings are **Radix Themes**'
      tokens, declared on ``.radix-themes``. Radix is unlayered, so a ``:root``
      override loses to it on specificity; ``html .radix-themes`` (0,1,1) wins
      whatever the source order, which ``head_components`` does not control.
    * the ``input``/``textarea``/``select`` group is the input font, class
      qualified for the same reason: bare ``html input`` is (0,0,2) and would
      lose to Radix's own single-class rule on its field.

    ``rx.el.style`` is the only delivery seam — ``rx.App(style={...})`` cannot
    reach ``html`` at all. See ``reflex/app.py``.
    """
    return (
        font_import_css() + f"html {{ --font-sans: {UI_FONT_STACK};"
        f" --font-mono: {INPUT_FONT_STACK}; }}\n"
        f"html .radix-themes, html body {{"
        f" --default-font-family: {UI_FONT_STACK};"
        f" --heading-font-family: {UI_FONT_STACK};"
        f" --strong-font-family: {UI_FONT_STACK};"
        f" --em-font-family: {UI_FONT_STACK};"
        f" --quote-font-family: {UI_FONT_STACK};"
        f" --code-font-family: {INPUT_FONT_STACK};"
        f" --default-mono-font-family: {INPUT_FONT_STACK};"
        f" font-family: {UI_FONT_STACK}; }}\n"
        f"html input, html textarea, html select,"
        f" html .rt-TextFieldInput, html .rt-TextAreaInput,"
        f" html .rt-SelectTrigger, html .gridjs-input"
        f" {{ font-family: {INPUT_FONT_STACK}; }}\n"
    )


# ---------------------------------------------------------------------------
# Text
# ---------------------------------------------------------------------------
HEADING_TEXT: Final[str] = TW["red-600"]
"""Banner and section-header titles. Replaces ``#CB4335``.

Heading-sized, so it is held to the 3:1 large-text floor (3.25:1 on the panel),
not the 4.5:1 body floor. The claim is explicit rather than a lowered floor.
"""

BODY_TEXT: Final[str] = TW["slate-900"]
"""Default body text, error labels, param inputs, marker outlines. Was ``"black"``."""

MUTED_TEXT_ON_WHITE: Final[str] = TW["slate-500"]
MUTED_TEXT_ON_PANEL: Final[str] = TW["slate-600"]
"""Muted text is **two** roles keyed by surface, not one value.

``slate-500`` clears AA on white (4.76:1) but reaches only 3.21:1 on
:data:`PANEL_BG`; ``slate-600`` on the panel is 5.10:1. Picking one value for
both surfaces fails AA on whichever surface it was not chosen for.
``#566573`` (version + arg-description text, which sits on the panel) maps to
:data:`MUTED_TEXT_ON_PANEL`.
"""

WARNING_TEXT: Final[str] = TW["amber-700"]
"""Warning text — ``amber-700``, not ``amber-600``.

``amber-600`` is 3.19:1 on white and fails the body floor. ``amber-700`` serves
both this role and :data:`BUTTON_WARNING_BG`.
"""

MODIFIED_PARAM_TEXT: Final[str] = TW["red-600"]
"""Param-input text when the value differs from the default. Was ``"red"``."""

BROWSER_HEADER_TEXT: Final[str] = TW["sky-700"]
"""Data-browser header. Replaces ``#2471A3``."""

BROWSER_FAILURE_TEXT: Final[str] = TW["red-700"]
"""Data-browser scan-failure span. Replaces ``#c0392b``."""

#: Row text colour per log level on the Reflex /logs page.
LOG_LEVEL_TEXT: Final[dict[str, str]] = {
    "DEBUG": TW[REFLEX_MUTED_TEXT],
    "INFO": TW["slate-900"],
    "WARNING": TW["amber-700"],
    "ERROR": TW["red-700"],
    "CRITICAL": TW["red-700"],
    "ALERT": TW["red-700"],
}

# ---------------------------------------------------------------------------
# Controls
# ---------------------------------------------------------------------------
ESTOP_BG: Final[str] = TW["red-900"]
"""ESTOP button background. Replaces ``#7B0000``."""

ESTOP_HOVER_BG: Final[str] = TW["red-950"]
"""ESTOP hover / border. Replaces ``#5A0000``."""

# Bokeh supplies its own semantic-button colours from inside each widget's
# shadow root, where a document-level stylesheet cannot reach. These four feed
# the per-widget ``InlineStyleSheet`` override of ``.bk-btn-primary`` and
# friends. Each clears both the 3:1 control floor against PANEL_BG and the
# 4.5:1 body floor for its white label — the second is why ``green-600``
# (2.22 vs panel) and ``amber-600`` (3.19 white label) were both rejected.
BUTTON_PRIMARY_BG: Final[str] = TW["sky-700"]
BUTTON_SUCCESS_BG: Final[str] = TW["green-700"]
BUTTON_WARNING_BG: Final[str] = TW["amber-700"]
BUTTON_DANGER_BG: Final[str] = TW["red-700"]
BUTTON_LABEL: Final[str] = WHITE
"""White label text on all four semantic button surfaces, and on ESTOP."""

SELECTED_MARKER_OUTLINE: Final[str] = TW["red-600"]
"""Selected-sample marker outline. Replaces the ``(255, 0, 0)`` tuple."""

# ---------------------------------------------------------------------------
# Identity marker swatches
# ---------------------------------------------------------------------------
# The five aligner marker buttons are ``label=""`` 40x40 chips whose only job
# is to match a plotted marker hue. No contrast floor applies to them and no
# label row is generated: forcing a luminance ratio against their container
# would break the very correspondence they encode, and there is no label text
# to carry legibility instead.
#
# MARKER_SWATCH_5 is ``pink-400``, and SERIES[6] is ``pink-500``. **Both pinks
# exist, for different roles, and neither supersedes the other.** ``pink-400``
# is the ``#FF69B4`` swatch target; ``pink-500`` is the series slot, nudged one
# step from ``pink-400`` so the trace floor passes. Deleting either breaks a
# live mapping.
MARKER_SWATCH_1: Final[str] = TW["red-600"]  # was #ff0000
MARKER_SWATCH_2: Final[str] = TW["blue-700"]  # was #0000ff
MARKER_SWATCH_3: Final[str] = TW["green-500"]  # was #00ff00
MARKER_SWATCH_4: Final[str] = TW["amber-500"]  # was #FFA500
MARKER_SWATCH_5: Final[str] = TW["pink-400"]  # was #FF69B4

MARKER_SWATCHES: Final[tuple[str, ...]] = (
    MARKER_SWATCH_1,
    MARKER_SWATCH_2,
    MARKER_SWATCH_3,
    MARKER_SWATCH_4,
    MARKER_SWATCH_5,
)

# ---------------------------------------------------------------------------
# Instrument-condition markers
# ---------------------------------------------------------------------------
# Points drawn over a live potentiostat trace where the instrument flagged a
# condition (Gamry overload categories, most severe first). None is a SERIES
# hue the potentiostat panels draw lines in (slots 0-3), so a marker never
# reads as part of a line.
CONDITION_MARKERS: Final[tuple[str, ...]] = (
    TW["fuchsia-600"],
    TW["teal-600"],
    TW["amber-500"],
    TW["slate-500"],
)

# ---------------------------------------------------------------------------
# Qualitative series palette
# ---------------------------------------------------------------------------
# One 10-entry tuple replaces plots.py's 8-entry PALETTE, both Category10[10]
# uses, and all eight ad-hoc per-file trace lists. Slot order preserves today's
# role assignment (red first), so existing charts keep the colour *slot* each
# trace already has — the hues themselves change, which is the point.
#
# Two slots were nudged one step so every trace clears the 2.0:1 floor against
# PANEL_BG with no standing exception: slot 3 orange-500 -> orange-600
# (1.89 -> 2.40) and slot 6 pink-400 -> pink-500 (1.78 -> 2.38). The other
# eight stand as first derived.
SERIES: Final[tuple[str, ...]] = (
    TW["red-600"],  # 0  was "red" / #d62728
    TW["blue-600"],  # 1  was "blue" / #1f77b4
    TW["green-600"],  # 2  was "green" / #2ca02c
    TW["orange-600"],  # 3  was "orange" / #ff7f0e   (nudged from orange-500)
    TW["violet-600"],  # 4  was "purple" / #9467bd
    TW["amber-800"],  # 5  was #8c564b (tab10 brown)
    TW["pink-500"],  # 6  was "magenta" / #e377c2    (nudged from pink-400)
    TW["slate-500"],  # 7  was #7f7f7f (tab10 grey)
    TW["cyan-600"],  # 8  was "cyan"
    TW["fuchsia-600"],  # 9  extends to 10 for Category10 parity
)

# ---------------------------------------------------------------------------
# Continuous ramp
# ---------------------------------------------------------------------------
RAMP_START: Final[str] = TW["red-400"]
"""Lightest end of the spectra recency ramp — the *newest* trace.

**Was ``red-100``, which measured 1.22:1 against the white plot area and was
effectively invisible.** The trace floor is 2.0:1 and this is a trace, but no
test measured the ramp: ``test_red_ramp`` checked its length, endpoints and
monotonicity only, so a shade three steps too light passed every gate. That is
now covered by ``test_every_red_ramp_step_clears_the_trace_floor``.

The lightest end is the one that matters here, and that is not obvious: in
``spec_vis`` a newly-arrived spectrum is drawn ``_ramp[0]`` and older ones shift
*darker*, so the light end is the freshest data rather than the faded history.

``red-400`` is the lightest red that clears the floor: ``red-200`` measures 1.45
and ``red-300`` 1.90, both still under it. Every step of a 10-entry ramp then
lands between 2.77 and 10.02 (against ``red-100``'s 1.22-10.02, whose first three
steps were all below the floor). ``red-500`` would clear it too but compresses
the ramp's luminance spread from 6.0x to 4.2x, and the spread is what encodes
recency at all.
"""

RAMP_END: Final[str] = TW["red-900"]
"""Darkest end of the spectra ramp — the oldest retained trace, 10.02:1."""


def _to_rgb(hex_color: str) -> tuple[int, int, int]:
    raw = hex_color.lstrip("#")
    return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))


def _to_hex(channels: tuple[int, int, int]) -> str:
    return "#%02x%02x%02x" % channels


def red_ramp(n: int) -> tuple[str, ...]:
    """Return *n* hex strings interpolating :data:`RAMP_START` to :data:`RAMP_END`.

    The recency shading for the spectra visualizer, which is why that module
    needs no matplotlib. Interpolation is linear in sRGB and inclusive of both
    endpoints; ``n == 1`` yields the start colour alone.
    """
    if n < 1:
        raise ValueError(f"red_ramp needs at least one step, got {n}")
    start, end = _to_rgb(RAMP_START), _to_rgb(RAMP_END)
    if n == 1:
        return (RAMP_START,)
    out = []
    for i in range(n):
        t = i / (n - 1)
        out.append(
            _to_hex(tuple(round(s + (e - s) * t) for s, e in zip(start, end)))  # type: ignore[arg-type]
        )
    return tuple(out)


# ---------------------------------------------------------------------------
# xy chart chrome
# ---------------------------------------------------------------------------
#: Continuous colour scales for the composition page, by xy colormap name.
#: Two different scales on purpose: the plate map shows one transition's value
#: and the ternary a total over all of them, and side by side the same ramp
#: would read as the same quantity.
PLATEMAP_COLORMAP: Final[str] = "plasma"
TOTALS_COLORMAP: Final[str] = "viridis"

#: A fill that paints nothing. xy has no open marker symbol, so the rings
#: around selected samples are circles with this fill and a coloured stroke.
TRANSPARENT: Final[str] = "rgba(0, 0, 0, 0)"

#: The UV-Vis page: colour scale of the window-average plate map, the run's
#: average spectrum drawn behind the selected ones, and the wavelength-window
#: band over it.
WINDOW_COLORMAP: Final[str] = "magma"
AVERAGE_SPECTRUM: Final[str] = TW["slate-300"]
WINDOW_BAND: Final[str] = TW["sky-600"]

# --- /group page: server-group graph and timelines ----------------------------
GROUP_SHADES: Final[Mapping[str, str]] = {
    "idle": "slate-600",
    "busy": "sky-700",
    "active": "sky-700",
    "done": "emerald-700",
    "error": "red-600",
    "estop": "rose-800",
    "unreachable": "amber-700",
    "queued": "slate-300",
}
"""State -> TW shade name for the /group graph, strips and badges.

Server states (idle/busy/error/estop/unreachable) colour nodes and edges; item
states (queued/active/done/error) colour timeline segments. ``active`` is the
same shade as ``busy`` on purpose: the running action and the busy server are
one fact. Weights are 600/700 so the white label drawn on a node or segment
clears the 4.5 body floor; ``queued`` is the one light fill and takes dark text.

``estop`` is ``rose-800``, not ``red-900``: as an edge stroke ``red-900`` measures
1.78 on the dark chart, under the 2.0 trace floor. ``rose-800`` is 8.02 / 2.23
and stays ΔE 35 from ``error``.
"""

GROUP_STATE_COLORS: Final[Mapping[str, str]] = {
    state: TW[name] for state, name in GROUP_SHADES.items()
}
GROUP_IDLE: Final[str] = GROUP_STATE_COLORS["idle"]
GROUP_BUSY: Final[str] = GROUP_STATE_COLORS["busy"]
GROUP_DONE: Final[str] = GROUP_STATE_COLORS["done"]
GROUP_ERROR: Final[str] = GROUP_STATE_COLORS["error"]
GROUP_ESTOP: Final[str] = GROUP_STATE_COLORS["estop"]
GROUP_UNREACHABLE: Final[str] = GROUP_STATE_COLORS["unreachable"]
GROUP_QUEUED: Final[str] = GROUP_STATE_COLORS["queued"]
#: Forward (dispatch) pulse along an edge.
GROUP_PULSE_DISPATCH: Final[str] = TW["violet-600"]
GROUP_LABEL_COLORS: Final[Mapping[str, str]] = {
    state: (TW["slate-900"] if state == "queued" else WHITE) for state in GROUP_SHADES
}
GROUP_SELECTED_OUTLINE: Final[str] = TW["slate-900"]
#: The outline's two vlines sit on timeline segment fills, never on the chart
#: background (the strip is filled edge to edge), so one shade serves both
#: modes: it clears 3.0 on every segment fill (3.01 on active, the lowest).
#: Drawn as a bar under the segment label, never behind label text.
GROUP_PROGRESS: Final[str] = TW["sky-200"]
#: Edge and subtext labels on the /group graph. A CSS var: no shade clears 4.5
#: on both white and slate-900 (see test_no_single_shade_carries_body_text...),
#: and xy resolves var() colours in the DOM.
GROUP_EDGE_TEXT: Final[str] = "var(--helao-group-edge-text)"
#: Literal class strings, not built at runtime: Tailwind only emits utilities it
#: can see, and a class assembled from a state var would render unstyled.
GROUP_BADGE_CLASSES: Final[Mapping[str, str]] = {
    "idle": "bg-slate-600 text-white",
    "busy": "bg-sky-700 text-white",
    "active": "bg-sky-700 text-white",
    "done": "bg-emerald-700 text-white",
    "error": "bg-red-600 text-white",
    "estop": "bg-rose-800 text-white",
    "unreachable": "bg-amber-700 text-white",
    "queued": "bg-slate-300 text-slate-900",
}
#: Text on the page/card white (SURFACE_WHITE).
GROUP_ERROR_TEXT_CLASS: Final[str] = "text-red-700 dark:text-red-400"
#: Warning text on white; the class form of :data:`WARNING_TEXT`.
#: Light amber-800, not the Bokeh WARNING_TEXT amber-700: that measured 4.49 on
#: indigo-50 (/logs), under the 4.5 body floor; amber-800 is 6.34 there.
REFLEX_WARNING_TEXT_CLASS: Final[str] = "text-amber-800 dark:text-amber-400"
#: Error text on any Reflex page tint or card. Light red-700 (5.79 on its
#: weakest tint, indigo-50; the hand-written red-600 was 4.32 there); dark
#: red-400 is 4.84 on its weakest tint (cyan-950).
REFLEX_ERROR_TEXT_CLASS: Final[str] = "text-red-700 dark:text-red-400"
#: A painted table body (/logs, /runners): white in light mode, so the page tint
#: does not show through Radix's transparent rows; a recessed slate-950 in dark
#: mode. No slate lighter than the dark canvases clears 1.20 against all of them.
REFLEX_TABLE_BODY_CLASS: Final[str] = "bg-white dark:bg-slate-950"
#: The operator's library docstring box (/operator only).
REFLEX_DOC_SURFACE_CLASS: Final[str] = "bg-slate-50 dark:bg-slate-950"
#: The operator's E-STOP. Dark keeps white-on-red: red-900 sinks to 1.49 on
#: amber-950, while red-600 carries the white label (4.83) and stands off the
#: canvas (3.10). ``dark:text-white`` restates the label so the pairing guard
#: has nothing to infer.
REFLEX_ESTOP_CLASS: Final[str] = (
    "bg-red-900 hover:bg-red-950 text-white"
    " dark:bg-red-600 dark:hover:bg-red-700 dark:text-white"
)
#: Class strings that read the same in both modes and so carry no ``dark:``
#: utilities: the /group badges, whose label sits on its own saturated fill.
REFLEX_MODE_INVARIANT_CLASSES: Final[frozenset[str]] = frozenset(
    GROUP_BADGE_CLASSES.values()
)


def _rgba(hex_color: str, alpha: float) -> str:
    r, g, b = _to_rgb(hex_color)
    return f"rgba({r}, {g}, {b}, {alpha})"


CHART_CHROME: Final[Mapping[str, str]] = {
    # --- plot interior: the surfaces the Bokeh figures already theme ---------
    "--chart-bg": SURFACE_WHITE,
    "--chart-grid": TW["slate-300"],
    "--chart-axis": TW["slate-400"],
    # --- text ---------------------------------------------------------------
    "--chart-text": TW["slate-700"],
    "--chart-annotation-text": TW["slate-700"],
    # --- overlays -----------------------------------------------------------
    "--chart-tooltip-bg": _rgba(TW["slate-800"], 0.95),
    "--chart-tooltip-text": WHITE,
    "--chart-badge-bg": _rgba(TW["slate-800"], 0.95),
    "--chart-badge-text": WHITE,
    "--chart-crosshair": _rgba(TW["slate-900"], 0.42),
    # --- chrome fills -------------------------------------------------------
    "--chart-legend-bg": TW["slate-100"],
    "--chart-modebar-bg": WHITE,
    "--chart-modebar-active": TW["slate-100"],
    # --- interaction affordances -------------------------------------------
    "--chart-focus": TW["sky-600"],
    "--chart-modebar-focus": TW["sky-600"],
    "--chart-selection": TW["sky-600"],
    "--chart-selection-fill": _rgba(TW["sky-600"], 0.12),
    "--chart-zoom-selection": TW["sky-700"],
    "--chart-zoom-selection-fill": _rgba(TW["sky-700"], 0.12),
}
"""Nineteen of the 22 CSS custom properties ``xy-client.js`` reads.

Delivered as one ``:root`` block through ``head_components`` in
``helao/ui/reflex/app.py`` — **not** ``rx.App(style=...)``, which
serializes a string key into a descendant selector that can never match
``<html>`` and so fails silently.

The point of covering ``--chart-bg``, ``--chart-grid`` and ``--chart-axis`` is
parity, not decoration: the Bokeh figures take those same three roles from
``HELAO_THEME`` (``Plot.background_fill_color``, ``Grid.grid_line_color``, the
axis line colour). While the Reflex charts sat at xy's own JS fallbacks the two
stacks disagreed about the plot interior, which is exactly what a shared palette
is supposed to make impossible.

**The remaining three are deliberately unset because they are not colours.**
``--chart-cursor`` and ``--chart-cursor-pan`` resolve into ``cursor:`` and hold
CSS cursor *keywords* (``crosshair`` and ``grab``); ``--chart-tick-label-max-width``
resolves inside ``maxWidth: min(...)`` and holds a *length*. Assigning any of
them a colour does not merely fail to theme anything — it breaks the feature,
silently: the pan tool loses its grab cursor and tick labels lose their clamp.
``test_chart_chrome_omits_the_three_non_colour_vars`` exists so that nobody
"completes the set" later. That test, plus the subset check against the 22 names
xy actually reads, is why a typo'd variable name cannot ship as a no-op either.

Two values are pinned to xy's own defaults rather than changed: ``--chart-crosshair``
is ``rgba(15, 23, 42, .42)`` in the JS, which *is* ``slate-900`` at 0.42, so
routing it through :data:`TW` makes it palette-sourced without moving a pixel.

``--chart-legend-bg`` and ``--chart-modebar-active`` are both ``slate-100`` on a
white chart background — 1.10:1, below the 1.20 neighbouring-surface floor, and
they carry **no** surface row on purpose. That floor governs a panel boundary
that has to be *seen*; these two are faint chrome washes behind their own
content, and the affordance is carried by the legend swatches and modebar icons
sitting on them, not by the step in the background. Lifting them to
``slate-200`` (1.23:1) would clear the floor at the cost of making resting
chrome compete with the data it sits over.
"""


CHART_CHROME_DARK: Final[Mapping[str, str]] = {
    "--chart-bg": TW["slate-900"],
    "--chart-grid": TW["slate-700"],
    "--chart-text": TW["slate-300"],
    "--chart-annotation-text": TW["slate-300"],
    "--chart-crosshair": _rgba(TW["slate-100"], 0.42),
    "--chart-legend-bg": TW["slate-800"],
    "--chart-modebar-bg": TW["slate-900"],
    "--chart-modebar-active": TW["slate-800"],
    "--chart-focus": TW["sky-400"],
    "--chart-modebar-focus": TW["sky-400"],
    "--chart-selection": TW["sky-400"],
    "--chart-selection-fill": _rgba(TW["sky-400"], 0.12),
    "--chart-zoom-selection": TW["sky-300"],
    "--chart-zoom-selection-fill": _rgba(TW["sky-300"], 0.12),
}
"""The ``.dark`` overrides of :data:`CHART_CHROME`; unlisted names keep their value.

``--chart-axis`` stays ``slate-400``. Its baked copies (ternary edges, timeline
partitions) clear the trace floor on both backgrounds (2.56 / 6.96), so one value
serves both modes. Tooltip and badge stay ``slate-800`` with white text.
"""


REFLEX_CSS_VARS: Final[Mapping[str, tuple[str, str]]] = {
    "--helao-log-debug": (TW[REFLEX_MUTED_TEXT], TW[REFLEX_MUTED_TEXT_DARK]),
    "--helao-log-info": (TW["slate-900"], TW["slate-200"]),
    "--helao-log-warning": (TW["amber-700"], TW["amber-400"]),
    "--helao-log-error": (TW["red-700"], TW["red-400"]),
    "--helao-group-edge-text": (TW["slate-700"], TW["slate-300"]),
}
"""``(light, dark)`` per CSS custom property for colours set inline on the DOM.

A ``style={"color": ...}`` cannot take a Tailwind ``dark:`` variant, so those
sites write ``var(--helao-…)``, and :func:`reflex_theme_css` declares each name in
``:root`` and again in ``.dark``. Authored here so the sweep stays unaffected.
"""

#: /logs row colour per level, as a CSS value. The light halves equal
#: :data:`LOG_LEVEL_TEXT`, which stays hex for the CLI's ANSI colours.
LOG_LEVEL_CSS: Final[Mapping[str, str]] = {
    "DEBUG": "var(--helao-log-debug)",
    "INFO": "var(--helao-log-info)",
    "WARNING": "var(--helao-log-warning)",
    "ERROR": "var(--helao-log-error)",
    "CRITICAL": "var(--helao-log-error)",
    "ALERT": "var(--helao-log-error)",
}


def _declarations(values: Mapping[str, str]) -> str:
    return "; ".join(f"{name}: {value}" for name, value in values.items())


def reflex_theme_css() -> str:
    """The Reflex stack's custom properties: one ``:root`` and one ``.dark`` block.

    Reflex puts ``dark`` on ``<html>``, which ``:root`` also matches. The two
    selectors are equally specific, so the later ``.dark`` block wins. Delivered
    through ``head_components`` for the reason given on :data:`CHART_CHROME`.
    """
    light = {**CHART_CHROME, **{k: pair[0] for k, pair in REFLEX_CSS_VARS.items()}}
    dark = {**CHART_CHROME_DARK, **{k: pair[1] for k, pair in REFLEX_CSS_VARS.items()}}
    return f":root {{ {_declarations(light)}; }}\n.dark {{ {_declarations(dark)}; }}\n"
