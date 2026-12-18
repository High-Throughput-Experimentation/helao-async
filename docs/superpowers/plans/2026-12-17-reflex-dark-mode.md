# Reflex UI Dark Mode Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Reflex UI follows a light / dark / system choice (default `system`) with every helao colour re-measured for the dark surfaces, while the Bokeh stack stays light.

**Architecture:** One switch, the `light`/`dark` class Reflex puts on `<html>`. Tailwind's `dark:` variant is bound to it, Radix already follows it, and helao's CSS custom properties (`--chart-*`, new `--helao-*`) get a `.dark {}` block beside `:root {}`. `palette.py` stays the only colour source: every Reflex role becomes a light/dark pair, class helpers emit both, and `test_palette.py` pins dark contrast tables with the light floors.

**Tech Stack:** Reflex 0.11.0 as installed in `.helao-env` (`reflex_base/plugins/tailwind_v4.py`, tailwindcss 4.3.0 compiled through `@config "../tailwind.config.js"`), Radix Themes, xy 0.0.8, pytest, Playwright 1.62.0 + Pillow in a scratch venv.

**Spec:** `docs/superpowers/specs/2026-12-17-reflex-dark-mode-design.md`

## Global Constraints

- Reflex only. "The Bokeh stack stays light." No change to `helao/ui/bokeh/`, `bokeh_theme`/`theme.py`, `PAGE_BG`, `PANEL_BG`, or any Bokeh-only constant.
- "`palette.py` stays the single source of every colour; nothing outside it gains a colour literal, and the AST sweep stays as it is." The exemption list stays at exactly two paths. Never `black` or edit `helao/core/tests/fixtures/sweeper_calibration/`.
- Floors: "body text 4.5, headings 3.0, controls 3.0, traces 2.0 with CIE76 ΔE ≥ 15 between adjacent `SERIES`, surfaces 1.20." Each measured ratio is pinned to 2 dp through `_check`. "`ACCEPTED_CONTRAST_EXCEPTIONS` stays empty. The existing light tables are not changed." Owner exception (2026-12-17): the Reflex error and warning text light halves move to red-700 / amber-800 in Task 3, because red-600 / amber-700 measured under 4.5 on `/logs`.
- Owner rulings (2026-12-17): the gridjs table stays light in dark mode; the /group graph estop colour moves to rose-800; `AVERAGE_SPECTRUM` stays slate-300; execution is native (superpowers:executing-plans).
- Page tints: "light `X-50` pairs with dark `X-950`."
- `rxconfig.py` sets `default_color_mode="system"` explicitly. Toggle: `system` / `light` / `dark`, Lucide `monitor` / `sun` / `moon`, size `"1"`, "at the right end of the nav bar, after Admin". The bar height does not change.
- Colormaps (`PLATEMAP_COLORMAP`, `TOTALS_COLORMAP`, `WINDOW_COLORMAP`, spectra ramp) and the plate-photo underlay are not changed. No server-side preference.
- Do not edit anything under `helao/deploy/*` except the tracked `base` and `test` deployments. Plan text and tracked files name no deployment other than `base`, `test`, `hte`; others are "private deployments".
- **The bundle must be rebuilt after any `class_name=` change.** The compiled CSS holds only the utilities present at build time, and a stale bundle renders new `dark:` utilities unstyled, with no error. The launch stamp rebuilds automatically; the static harness below must be rebuilt by hand.
- **Browser assertions measure rendered contrast, never hex equality.** Tailwind v4 renders OKLCH, so `bg-red-900` paints `rgb(130,24,26)` against the palette's `#7f1d1d`.
- **Two Reflex versions.** This dev env has Reflex 0.11.0 installed; the repo pins (and stations after `helao env update`) are 0.12.1. The Tailwind binding, `default_color_mode` and the toggle must work on both: run Task 2's browser proof on 0.11.0 here, and the final Task 7 check again after the env is updated to the pins.
- Tests run as `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest <files> -q -p no:cacheprovider` from `/mnt/STORAGE/repos/helao/helao-async`.
- Every git call is `git -C /mnt/STORAGE/repos/helao/helao-async ...`. Commit steps run on the main thread only, after the user approves; subagents never `git add`/`commit`/`push`/`stash`. `black` the changed files right before each commit.

## Review Focus

1. A choice made against the OS survives a reload: pick dark on a light desktop, reload, and the page is still dark. Pinned by the reload step of `check_route` in Task 7.
2. Routes the browser check never opens (`/control`, `/composition`, `/quarantine`, and the rest) still clear every floor in dark mode. Pinned by `test_dark_page_tint_rows_cover_every_route_twice` and the worst-tint coverage tests in Task 1.
3. A Reflex class constant added later without a `dark:` partner fails a test even if nobody lists it. Pinned by the name-discovering `test_every_reflex_class_string_pairs_each_colour_utility` in Task 1.
4. A `var(--helao-…)` colour passed into an xy chart spec is accepted by xy's validator and resolves in the browser. Pinned by `test_a_var_text_colour_survives_marks_chart` in Task 5 and the `XY-COLOR` warning check in Task 7.
5. `helao logs` in a terminal keeps its ANSI level colours after `/logs` moves to CSS variables, because the CLI still needs hex. Pinned by `test_log_level_text_stays_hex_for_the_cli` in Task 4.

## Task order and rulings

The palette pairs come first, before the Tailwind binding. The binding proof needs a `dark:` utility in a built bundle, and Task 1 is what puts one there. Task 7 merges the spec's xy-repaint step into the browser check. xy already re-reads its theme on a `class` change of any ancestor of the chart root: `index.js` has `_themeMutationObserver` with `attributeFilter: ["class"]`, plus a `prefers-color-scheme` listener. So the shim observer is a fallback step, not a task.

Shade rulings, all computed with `test_palette.contrast_ratio` against Tailwind's sRGB hex:
- **Table body (dark): `slate-950`**, a recessed surface. No slate shade lighter than the canvases clears 1.20 against all sixteen `X-950` tints: `slate-900` measures 1.11 on `red-950` and `slate-800` 1.00 on `blue-950`. `slate-700` clears at 1.29, but muted `slate-400` on it is 4.04. `slate-950` is measured against the 15 routes that host tables. `/` is `slate-950` itself and has no table.
- **Header border (dark): `X-400`, not `X-800`.** `X-800` is darker than the needed 3.0 against the dark tints. The `X-400` borders measure 4.92–7.41 at their worst tint, `cyan-950`.
- **Buttons are not mode-invariant.** The light suite already holds motion buttons to 3.0 against their canvas (`test_reflex_motion_control.py`). On `rose-950` the 700-level fills fall to 2.42–3.11. In dark mode controls take `X-400` fills with `slate-950` labels (7.29–12.08 label, ≥ 4.84 on every dark tint). The E-STOP keeps white-on-red as `red-600` (label 4.83, 3.10 on `/operator`'s `amber-950`). Only the `/group` badges (`GROUP_BADGE_CLASSES`) are mode-invariant.
- **Body text proxy:** dark-mode body text is Radix's own gray-12 (`rgb(237,238,240)`, measured), not a palette colour. The rows use `slate-200`, which is darker and so conservative.
- **Chart background (dark): `slate-900`.** All ten `SERIES` clear 2.0 on it unchanged (2.52–5.42), so no series swap is needed.
- **Swaps for spec-baked colours that fail on dark:** `GROUP_SELECTED_OUTLINE` `slate-900` → `slate-500` (4.76 / 3.75). `GROUP_SHADES["estop"]` `red-900` → `rose-800`: as an edge stroke `red-900` is 1.78 on `slate-900`. `rose-800` measures 8.02 on white, 2.23 on dark, and is ΔE 35.13 from `error` `red-600`. `red-700` would pass, but it is only ΔE 12.03 from `error`.
- **`GROUP_EDGE_TEXT` takes the per-mode fallback.** No colour can clear 4.5 on both white and `slate-900`. On white the text needs luminance ≤ 0.183; on `slate-900` it needs ≥ 0.214. The constant becomes `var(--helao-group-edge-text)`. That is legal in xy (`css_color` passes `var()` through, and the client resolves it on a DOM span), so it is a CSS variable, not a per-mode spec.
- **Chart axis keeps `slate-400` in dark mode.** Its baked copies (ternary edges, timeline partitions) clear the 2.0 trace floor on both backgrounds (2.56 / 6.96).
- **`AVERAGE_SPECTRUM`** is held to the surface floor on both backgrounds (1.48 / 12.02). It has no floor in light mode.
- **gridjs (the data browser's Table tab) stays light in dark mode**, as a white island with gridjs's own black text. `reflex_gridjs_header_css()` is unchanged.

## File map

| File | Change |
|---|---|
| `helao/ui/shared/palette.py` | dark shades in `TW`; `_DARK` roles; paired class constants; `REFLEX_CSS_VARS`, `LOG_LEVEL_CSS`, `CHART_CHROME_DARK`, `reflex_theme_css()` |
| `helao/core/tests/test_palette.py` | canonical shades; dark tables; pairing, guard and dual-floor tests |
| `helao/ui/reflex/_app/rxconfig.py` | `default_color_mode`, Tailwind `darkMode` |
| `helao/ui/reflex/app.py` | theme CSS head component; toggle in `_nav` |
| `helao/ui/shared/log_tail.py` | row colour is a CSS var |
| 13 Reflex modules (Task 3 table) | literals → palette constants |
| `helao/core/tests/browser_check_dark_mode.py` | new headless check |
| tests: `test_reflex_launcher.py`, `test_reflex_config.py`, `test_log_tail.py`, `test_reflex_plots.py`, `test_reflex_favicon.py`, `test_reflex_motion_control.py` | as each task says |
| `helao/ui/shared/CLAUDE.md`, `helao/ui/reflex/CLAUDE.md` | dark-mode notes |

---

### Task 1: Palette dark pairs for the Reflex roles

**Files:**
- Modify: `helao/ui/shared/palette.py` (`TW` at :35; Reflex roles :195–:264; helpers :406–:608; control constants :436–:555; `GROUP_ERROR_TEXT_CLASS`/`REFLEX_WARNING_TEXT_CLASS` :1023–:1025)
- Modify: `helao/core/tests/test_palette.py` (`CANONICAL_TAILWIND` :45; `test_reflex_class_helpers_emit_the_declared_utilities` :1061; `test_group_standalone_roles_clear_their_floors` :2108; new section at end)
- Modify: `helao/core/tests/test_reflex_motion_control.py:1413`

**Interfaces:**
- Produces: `palette.REFLEX_PAGE_TINTS_DARK: Mapping[str, str]`, `palette.REFLEX_TABLE_HUES_DARK: Mapping[str, tuple[str, str, str]]`, `palette.REFLEX_MUTED_TEXT_DARK: str`, and `palette.REFLEX_MODE_INVARIANT_CLASSES: frozenset[str]`. The helpers keep their signatures and now return paired strings. Test-side: `unpaired_utilities(classes: str) -> list[str]`, `_shades(classes: str, kind: str) -> tuple[str, str | None]`, `_dark_tints() -> list[str]`, `_worst_dark_tint(shade, tints=None) -> str`, plus the `DARK_*_ROWS` dicts. Tasks 3–5 extend all of these.

- [ ] **Step 1: Add the canonical shades the tests check `TW` against.** Append to `CANONICAL_TAILWIND` in `test_palette.py`. These are Tailwind's sRGB hex values. All 87 existing entries were cross-checked against this same table, and every one matched:

```python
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
```

- [ ] **Step 2: Write the failing tests.** Append to `test_palette.py`:

```python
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
    return [palette.GROUP_ERROR_TEXT_CLASS, palette.REFLEX_WARNING_TEXT_CLASS]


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
```

Replace the body of `test_reflex_class_helpers_emit_the_declared_utilities` with:

```python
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
```

In `test_group_standalone_roles_clear_their_floors`, replace the four lines from `shade = palette.GROUP_ERROR_TEXT_CLASS...` to the last assert with:

```python
    shade, _ = _shades(palette.GROUP_ERROR_TEXT_CLASS, "text")
    assert contrast_ratio(TW[shade], white) >= FLOOR_BODY_TEXT
    warn, _ = _shades(palette.REFLEX_WARNING_TEXT_CLASS, "text")
    assert TW[warn] == palette.WARNING_TEXT
    assert contrast_ratio(TW[warn], white) >= FLOOR_BODY_TEXT
```

`_shades` is defined lower in the file than this test. That is fine, because names are resolved at call time.

In `test_reflex_motion_control.py:1413` change the expected string to `"bg-amber-700 text-white dark:bg-amber-400 dark:text-slate-950"`.

- [ ] **Step 3: Run the tests and confirm they fail**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_palette.py -q -p no:cacheprovider`
Expected: FAIL. `test_every_tw_shade_is_genuine` still passes, because `TW` has gained nothing yet. The new tests fail with `AttributeError: module 'helao.ui.shared.palette' has no attribute 'REFLEX_PAGE_TINTS_DARK'`, and `test_reflex_class_helpers_emit_the_declared_utilities` fails on the old string.

- [ ] **Step 4: Implement in `palette.py`**

1. Append to `TW`, before its closing brace, the 30 shades below. They are all the Step 1 entries plus `amber-400` (`#fbbf24`) and `slate-200` (`#e2e8f0`), which are already canonical. Keep `rose-800` and `sky-300` here even though Task 5 is their first consumer:

```python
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
```

2. After `REFLEX_TABLE_HUES` and its docstring, add:

```python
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
```

After `REFLEX_PAGE_TINTS` and its docstring, add:

```python
REFLEX_PAGE_TINTS_DARK: Final[Mapping[str, str]] = {
    route: shade.removesuffix("-50") + "-950"
    for route, shade in REFLEX_PAGE_TINTS.items()
}
"""Dark-mode canvas per route: the ``-950`` of each light ``-50`` tint.

The route keeps its hue as a dark canvas, so "which page am I on" survives the
switch (spec 2026-12-17, owner decision 1). Measured in ``test_palette.py``.
"""
```

After `REFLEX_MUTED_TEXT`, add:

```python
REFLEX_MUTED_TEXT_DARK: Final[str] = "slate-400"
"""Muted text on every dark tint: 5.23 (``cyan-950``) to 7.87 (``slate-950``)."""
```

3. Replace the four helper bodies:

```python
    return (
        f"bg-{REFLEX_PAGE_TINTS[route]} dark:bg-{REFLEX_PAGE_TINTS_DARK[route]}"
        " min-h-screen"
    )
```

```python
    background, text, _ = REFLEX_TABLE_HUES[kind]
    dark_background, dark_text, _ = REFLEX_TABLE_HUES_DARK[kind]
    return (
        f"bg-{background} text-{text} dark:bg-{dark_background}"
        f" dark:text-{dark_text} {REFLEX_HEADER_TRIM}"
    )
```

```python
    return (
        f"border-l-[3px] border-{REFLEX_TABLE_HUES[kind][2]}"
        f" dark:border-{REFLEX_TABLE_HUES_DARK[kind][2]}"
    )
```

```python
    return f"text-{REFLEX_MUTED_TEXT} dark:text-{REFLEX_MUTED_TEXT_DARK}"
```

4. Replace the control and status class values. Keep every docstring, and add one sentence to each: "Dark mode: an `X-400` fill with a `slate-950` label, because the 700s fall under the 3.0 control floor on the dark canvases (2.42-3.11 on `rose-950`)."

```python
REFLEX_CONTROL_STATE_CLASSES: Final[Mapping[str, str]] = {
    "on": "bg-emerald-700 text-white dark:bg-emerald-400 dark:text-slate-950",
    "off": (
        "bg-white text-slate-900 border border-slate-400"
        " dark:bg-slate-950 dark:text-slate-100 dark:border-slate-400"
    ),
    "unknown": "bg-amber-700 text-white dark:bg-amber-400 dark:text-slate-950",
}
REFLEX_CONTROL_READ_CLASS: Final[str] = (
    "bg-sky-700 text-white dark:bg-sky-400 dark:text-slate-950"
)
REFLEX_MOTION_MOVE_CLASSES: Final[Mapping[str, str]] = {
    "ready": "bg-sky-700 text-white dark:bg-sky-400 dark:text-slate-950",
    "armed": "bg-amber-700 text-white dark:bg-amber-400 dark:text-slate-950",
}
REFLEX_MOTION_STOP_CLASS: Final[str] = (
    "bg-red-700 text-white dark:bg-red-400 dark:text-slate-950"
)
REFLEX_MOTION_INPUT_CLASS: Final[str] = (
    "bg-white text-slate-900 border border-slate-500"
    " dark:bg-slate-950 dark:text-slate-100 dark:border-slate-400"
)
REFLEX_MOTION_READOUT_CLASS: Final[str] = (
    "font-mono text-slate-900 dark:text-slate-100"
)
REFLEX_PSTAT_STOP_CLASS: Final[str] = (
    "bg-red-700 text-white dark:bg-red-400 dark:text-slate-950"
)
```

```python
GROUP_ERROR_TEXT_CLASS: Final[str] = "text-red-700 dark:text-red-400"
REFLEX_WARNING_TEXT_CLASS: Final[str] = "text-amber-700 dark:text-amber-400"
#: Class strings that read the same in both modes and so carry no ``dark:``
#: utilities: the /group badges, whose label sits on its own saturated fill.
REFLEX_MODE_INVARIANT_CLASSES: Final[frozenset[str]] = frozenset(
    GROUP_BADGE_CLASSES.values()
)
```

- [ ] **Step 5: Run the tests and confirm they pass**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_palette.py helao/core/tests/test_reflex_motion_control.py helao/core/tests/test_reflex_control.py helao/core/tests/test_reflex_operator.py helao/core/tests/test_reflex_group.py -q -p no:cacheprovider`
Expected: all pass. A pinned value that is off by more than 0.01 means a `TW` hex was mistyped. Compare it against Step 1.

- [ ] **Step 6: Commit**

```bash
cd /mnt/STORAGE/repos/helao/helao-async
.helao-env/.pixi/envs/default/bin/python -m black helao/ui/shared/palette.py helao/core/tests/test_palette.py helao/core/tests/test_reflex_motion_control.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/ui/shared/palette.py helao/core/tests/test_palette.py helao/core/tests/test_reflex_motion_control.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "$(cat <<'EOF'
feat(palette): dark-mode pairs for every Reflex colour role

Page tints pair X-50 with X-950, table hues X-900/X-200/X-400, muted text
slate-400; controls take X-400 fills with slate-950 labels in dark mode.
Dark contrast tables pin each ratio at the light floors.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh
EOF
)"
```

---

### Task 2: Bind `dark:` to the `<html>` class, pin `system`, prove it in a browser

**Files:**
- Modify: `helao/ui/reflex/_app/rxconfig.py`
- Test: `helao/core/tests/test_reflex_launcher.py` (beside `test_rxconfig_does_not_set_frontend_port`, :327)
- Create: `helao/core/tests/browser_check_dark_mode.py`

**Interfaces:**
- Consumes: the `dark:bg-*-950` utilities emitted by `reflex_page_class` (Task 1).
- Produces: from `browser_check_dark_mode`, `open_page(browser, base, route, os_scheme, stored=None) -> (page, errors)`, `html_mode(page) -> str`, `modal_rgb(locator) -> tuple`, `is_dark(rgb) -> bool`, `nav_height(page) -> float`, `check_binding(browser, base, problems) -> None`, `main() -> int`. Task 7 extends it.

- [ ] **Step 1: Write the failing test.** Add to `test_reflex_launcher.py`:

```python
def test_rxconfig_binds_dark_to_the_html_class_and_defaults_to_system():
    """`dark:` must follow Reflex's <html> class, not prefers-color-scheme.

    Tailwind v4's default dark variant is the media query, which ignores the
    nav toggle. `config=` replaces TailwindPlugin's default dict, so the
    typography plugin it carried is restated.
    """
    import importlib.util
    import pathlib as _p

    spec = importlib.util.spec_from_file_location(
        "_rxconfig_probe", _p.Path(rl.APP_DIR, "rxconfig.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.config.default_color_mode == "system"
    (tailwind,) = module.config.plugins
    assert tailwind.config == {
        "darkMode": "selector",
        "plugins": ["@tailwindcss/typography@0.5.20"],
    }
```

- [ ] **Step 2: Run it and confirm it fails**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_reflex_launcher.py -k binds_dark -q -p no:cacheprovider`
Expected: FAIL on `tailwind.config`. The default is `{'plugins': ['@tailwindcss/typography@0.5.20']}`. `default_color_mode` is already `"system"` by Reflex's own default, which is why the spec wants it pinned.

- [ ] **Step 3: Implement option A.** In `rxconfig.py`, replace the `plugins=` line with:

```python
    # "system" is Reflex's default too; set so a Reflex default change cannot
    # silently move it (spec 2026-12-17 §1).
    default_color_mode="system",
    # `dark:` follows the `light`/`dark` class Reflex puts on <html>, so the
    # nav toggle overrides the desktop. Tailwind v4's own default is the
    # prefers-color-scheme media query, which ignores the toggle. `config=`
    # replaces TailwindPlugin's default dict, hence the restated typography
    # plugin.
    plugins=[
        rx.plugins.TailwindV4Plugin(
            config={
                "darkMode": "selector",
                "plugins": ["@tailwindcss/typography@0.5.20"],
            }
        )
    ],
```

Run the Step 2 command again. Expected: PASS.

- [ ] **Step 4: Create the browser check** `helao/core/tests/browser_check_dark_mode.py`:

```python
"""Headless check of the Reflex UI dark mode (spec 2026-12-17, section 5).

Run from a scratch venv (playwright==1.62.0 and pillow), never the helao env:

    PYTHONPATH=<repo> <venv>/bin/python helao/core/tests/browser_check_dark_mode.py <base url> [--charts]

``<base url>`` is either a static bundle served by ``python -m http.server`` (no
backend) or a launched group's Reflex frontend. ``--charts`` adds the chart
checks, which need a launched group, because a static bundle draws no chart.

Every colour assertion is made on rendered pixels or computed styles, never by
comparing hex. Tailwind v4 renders OKLCH, so its pixels do not equal palette.py's
hex values.
"""

import io
import sys

from helao.core.tests.browser_parity.probe import contrast, new_page, to_srgb

OS_SCHEMES = ("light", "dark")
SETTLE_MS = 1500
WHITE_RGB = (255, 255, 255)
BLACK_RGB = (0, 0, 0)
SHELL = 'div[class*="min-h-screen"]'


def is_dark(rgb: tuple) -> bool:
    """True when *rgb* contrasts more with white than with black."""
    return contrast(rgb, WHITE_RGB) > contrast(rgb, BLACK_RGB)


def modal_rgb(locator) -> tuple:
    """Most common pixel of an element's screenshot: its painted background."""
    from PIL import Image

    image = Image.open(io.BytesIO(locator.screenshot())).convert("RGB")
    return max(image.getcolors(maxcolors=1 << 24))[1]


def open_page(browser, base: str, route: str, os_scheme: str, stored=None):
    """Open *route* with the OS in *os_scheme*; *stored* presets Reflex's choice."""
    page, errors = new_page(browser)
    page.on(
        "console",
        lambda m: (
            errors.append(f"XY-COLOR: {m.text[:200]}")
            if "unresolvable color" in m.text
            else None
        ),
    )
    page.emulate_media(color_scheme=os_scheme)
    if stored is not None:
        page.add_init_script(f"localStorage.setItem('theme', '{stored}')")
    page.goto(f"{base}{route}", wait_until="load", timeout=60000)
    page.wait_for_timeout(SETTLE_MS)
    return page, errors


def html_mode(page) -> str:
    return page.evaluate(
        "() => document.documentElement.classList.contains('dark') ? 'dark' : 'light'"
    )


def nav_height(page) -> float:
    """The nav bar is the first child of the page shell (``app._page``)."""
    return page.locator(f"{SHELL} > *").first.bounding_box()["height"]


def check_binding(browser, base: str, problems: list) -> None:
    """`dark:` utilities follow the <html> class, which follows the choice over the OS."""
    for os_scheme in OS_SCHEMES:
        for stored in (None, "light", "dark"):
            expect = stored or os_scheme
            tag = f"/live os={os_scheme} stored={stored}"
            page, _ = open_page(browser, base, "/live", os_scheme, stored)
            got = html_mode(page)
            shell = modal_rgb(page.locator(SHELL).first)
            print(f"{tag}: html={got} shell={shell} nav={nav_height(page):.1f}px")
            if got != expect:
                problems.append(f"{tag}: html is {got}, expected {expect}")
            if is_dark(shell) != (expect == "dark"):
                problems.append(f"{tag}: shell paints {shell}, not {expect}")
            page.close()


def main() -> int:
    from playwright.sync_api import sync_playwright

    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    base = args[0].rstrip("/")
    problems: list = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        check_binding(browser, base, problems)
        browser.close()
    for problem in problems:
        print("FAIL", problem)
    print("PASS" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 5: Build the static harness and a scratch venv** (run in the background and wait on the marker; the first build is cold):

```bash
cd /mnt/STORAGE/repos/helao/helao-async
D=/tmp/claude-1000/darkmode; mkdir -p "$D"
sed 's#^root: .*#root: /tmp/claude-1000/darkmode/root#' helao/deploy/test/configs/goldenreflex.yml > "$D/goldendark.yml"
( PATH="$PWD/.helao-env/.pixi/envs/default/bin:$PATH" PYTHONPATH="$PWD" python build_reflex_bundle.py "$D/goldendark.yml" --server UI > "$D/build.log" 2>&1; echo $? > "$D/build.done" )
python3 -m venv "$D/venv" && "$D/venv/bin/pip" install playwright==1.62.0 pillow && "$D/venv/bin/python" -m playwright install chromium
```

Expected: `build.done` holds `0`, and `$D/root/STATES/reflex-bundles/goldendark_UI/helao_ui/index.html` exists. If npm reports `404` for a freshly published package, that is a transient registry miss. Rerun the build.

- [ ] **Step 6: Check the compiled CSS, then serve and run the binding check**

```bash
grep -ho '[^}]*dark\\:bg-sky-950[^{]*' $D/root/STATES/reflex-bundles/goldendark_UI/helao_ui/assets/*.css | head -3
python3 -m http.server 5099 --bind 127.0.0.1 --directory $D/root/STATES/reflex-bundles/goldendark_UI/helao_ui   # background
PYTHONPATH=$PWD "$D/venv/bin/python" helao/core/tests/browser_check_dark_mode.py http://127.0.0.1:5099
```

Expected: the grep shows a selector containing `:where(.dark` that is not inside `@media (prefers-color-scheme`. The check prints six lines, then `PASS`. **Write down the `nav=` value.** It is the bar height before the toggle exists; Task 7 pins it (the spec says 36px).

- [ ] **Step 7: Decision. Run this only if Step 6 fails** (the grep shows a media-query rule, or any `os=… stored=…` line fails). Switch to option B. In `rxconfig.py`, replace the `plugins=[...]` entry with `plugins=[DarkClassTailwind()]`, and add above `config`:

```python
from pathlib import Path

#: Tailwind v4's own syntax for a class-bound dark variant.
DARK_VARIANT = "@custom-variant dark (&:where(.dark, .dark *));"


class DarkClassTailwind(rx.plugins.TailwindV4Plugin):
    """TailwindV4Plugin whose `dark:` variant follows the `.dark` class."""

    def pre_compile(self, **context):
        super().pre_compile(**context)
        context["add_modify_task"](
            str(Path("styles") / "tailwind.css"),
            lambda css: css if DARK_VARIANT in css else f"{css}{DARK_VARIANT}\n",
        )
```

Replace the test's last assertion block with:

```python
    (tailwind,) = module.config.plugins
    assert isinstance(tailwind, module.DarkClassTailwind)
    assert module.DARK_VARIANT == "@custom-variant dark (&:where(.dark, .dark *));"
```

Rebuild (Step 5 build line), confirm the line is present in `$XDG_CACHE_HOME/helao/reflex-build/*/_app/.web/styles/tailwind.css`, and rerun Step 6. Expected: `PASS`. If B also fails, stop and report both outputs. Do not pick a third mechanism.

- [ ] **Step 8: Commit** (put the chosen option in the message body):

```bash
.helao-env/.pixi/envs/default/bin/python -m black helao/ui/reflex/_app/rxconfig.py helao/core/tests/test_reflex_launcher.py helao/core/tests/browser_check_dark_mode.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/ui/reflex/_app/rxconfig.py helao/core/tests/test_reflex_launcher.py helao/core/tests/browser_check_dark_mode.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "$(cat <<'EOF'
feat(reflex): dark: follows the <html> class; colour mode pinned to system

Tailwind darkMode "selector" (browser-proved at both OS schemes with the
stored choice set against the OS). Adds browser_check_dark_mode.py.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh
EOF
)"
```

---

### Task 3: Hand-written literals become palette constants, plus a guard against unpaired utilities

**Files:**
- Modify: `helao/ui/shared/palette.py` (beside `GROUP_ERROR_TEXT_CLASS`)
- Modify: the 20 sites in the table below
- Test: `helao/core/tests/test_palette.py`

**Interfaces:**
- Consumes: `unpaired_utilities`, `_shades`, `_worst_dark_tint`, `_dark_status_text_classes`, `DARK_TEXT_WORST_ROWS` (Task 1).
- Produces: `palette.REFLEX_ERROR_TEXT_CLASS`, `REFLEX_TABLE_BODY_CLASS`, `REFLEX_DOC_SURFACE_CLASS`, `REFLEX_ESTOP_CLASS` (all `str`).

- [ ] **Step 1: Write the failing tests.** Append to `test_palette.py`:

```python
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
        _check((light, worst), LIGHT_STATUS_TEXT_WORST_ROWS[(light, worst)], FLOOR_BODY_TEXT)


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
```

Append `palette.REFLEX_ERROR_TEXT_CLASS` to the list `_dark_status_text_classes()` returns.

In `test_group_standalone_roles_clear_their_floors`, delete the line `assert TW[warn] == palette.WARNING_TEXT`: the Reflex warning text now diverges from the Bokeh `WARNING_TEXT` (amber-700), which stays as it is.

In the same Step 3 below, also change the light half of `REFLEX_WARNING_TEXT_CLASS` (set in Task 1) from `text-amber-700` to `text-amber-800`, so it reads `"text-amber-800 dark:text-amber-400"`, and update any test that pins the old string (`grep -rn "text-amber-700 dark:text-amber-400" helao/core/tests`). Before running Step 2, `grep -rn "text-red-600\|text-amber-700" helao/core/tests/*.py` and update expectations that pin the Reflex error/warning class strings.

- [ ] **Step 2: Run them and confirm they fail**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_palette.py -q -p no:cacheprovider -k "dark or estop or unpaired or guard"`
Expected: FAIL. `AttributeError: ... no attribute 'REFLEX_TABLE_BODY_CLASS'` (and the other three), and `test_reflex_stack_has_no_unpaired_colour_utility` reports `20 unpaired colour utilities`.

- [ ] **Step 3: Add the constants to `palette.py`** after `REFLEX_WARNING_TEXT_CLASS`:

```python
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
```

- [ ] **Step 4: Replace the 20 literals.** At each site, replace the quoted literal with the constant. Then add the constant to that file's existing `from helao.ui.shared.palette import ...`. `logs.py` and `cpsim/reflex/oersim_panel.py` have no such import, so add one.

| Site | Literal | Constant |
|---|---|---|
| `helao/ui/reflex/app.py:423` | `"text-red-600"` | `REFLEX_ERROR_TEXT_CLASS` |
| `helao/ui/reflex/composition.py:1189` | `"text-red-600"` | `REFLEX_ERROR_TEXT_CLASS` |
| `helao/ui/reflex/data_browser.py:559` | `"text-amber-700"` | `REFLEX_WARNING_TEXT_CLASS` |
| `helao/ui/reflex/data_browser.py:654` | `"text-red-600"` | `REFLEX_ERROR_TEXT_CLASS` |
| `helao/ui/reflex/logs.py:258` | `"bg-white"` | `REFLEX_TABLE_BODY_CLASS` |
| `helao/ui/reflex/operator.py:2633, 2806, 3063, 3090` | `"text-red-600"` | `REFLEX_ERROR_TEXT_CLASS` |
| `helao/ui/reflex/operator.py:2949` | `"bg-slate-50"` | `REFLEX_DOC_SURFACE_CLASS` |
| `helao/ui/reflex/operator.py:3412` | `"bg-red-900 hover:bg-red-950 text-white"` | `REFLEX_ESTOP_CLASS` |
| `helao/ui/reflex/retire.py:339` | `"text-red-600"` | `REFLEX_ERROR_TEXT_CLASS` |
| `helao/ui/reflex/retire.py:390` | `"text-amber-700"` | `REFLEX_WARNING_TEXT_CLASS` |
| `helao/ui/reflex/runners.py:485` | `"bg-white"` | `REFLEX_TABLE_BODY_CLASS` |
| `helao/ui/reflex/spectra_page.py:574` | `"text-red-600"` | `REFLEX_ERROR_TEXT_CLASS` |
| `helao/deploy/base/servers/reflex/_live.py:241` | `"text-red-600"` | `REFLEX_ERROR_TEXT_CLASS` |
| `helao/deploy/base/servers/reflex/_pstat_panel.py:401` | `"text-red-600"` | `REFLEX_ERROR_TEXT_CLASS` |
| `helao/deploy/test/servers/cpsim/reflex/oersim_panel.py:116` | `"text-red-600"` | `REFLEX_ERROR_TEXT_CLASS` |
| `helao/deploy/test/servers/gpsim/reflex/gpsim_panel.py:232` | `"text-red-600"` | `REFLEX_ERROR_TEXT_CLASS` |
| `helao/deploy/test/servers/wssim/reflex/wssim_panel.py:148` | `"text-red-600"` | `REFLEX_ERROR_TEXT_CLASS` |

For example, `logs.py:258` becomes `class_name=REFLEX_TABLE_BODY_CLASS,`, with `from helao.ui.shared.palette import REFLEX_TABLE_BODY_CLASS` after `from helao.ui.shared import log_tail`. Update the comment above it to say "table bodies stay white in light mode, slate-950 in dark".

- [ ] **Step 5: Run the tests and confirm they pass**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_palette.py helao/core/tests/test_reflex_operator.py helao/core/tests/test_reflex_logs_page.py helao/core/tests/test_reflex_runners.py helao/core/tests/test_reflex_retire.py helao/core/tests/test_reflex_data_browser.py helao/core/tests/test_reflex_composition.py helao/core/tests/test_reflex_panels.py helao/deploy/base/tests/test_reflex_pstat_stop.py -q -p no:cacheprovider`
Expected: all pass, and `test_no_raw_color_literals_anywhere` still passes.

- [ ] **Step 6: Commit**

```bash
F="helao/ui/shared/palette.py helao/core/tests/test_palette.py helao/ui/reflex/app.py helao/ui/reflex/composition.py helao/ui/reflex/data_browser.py helao/ui/reflex/logs.py helao/ui/reflex/operator.py helao/ui/reflex/retire.py helao/ui/reflex/runners.py helao/ui/reflex/spectra_page.py helao/deploy/base/servers/reflex/_live.py helao/deploy/base/servers/reflex/_pstat_panel.py helao/deploy/test/servers/cpsim/reflex/oersim_panel.py helao/deploy/test/servers/gpsim/reflex/gpsim_panel.py helao/deploy/test/servers/wssim/reflex/wssim_panel.py"
.helao-env/.pixi/envs/default/bin/python -m black $F
git -C /mnt/STORAGE/repos/helao/helao-async add $F
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "$(cat <<'EOF'
refactor(reflex): hand-written colour classes move into paired palette constants

REFLEX_ERROR_TEXT_CLASS, REFLEX_TABLE_BODY_CLASS, REFLEX_DOC_SURFACE_CLASS,
REFLEX_ESTOP_CLASS; a guard fails on any colour utility in the Reflex stack
without a dark: partner.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh
EOF
)"
```

---

### Task 4: DOM inline colours become `--helao-*` CSS variables

**Files:**
- Modify: `helao/ui/shared/palette.py` (append after `CHART_CHROME`'s docstring)
- Modify: `helao/ui/shared/log_tail.py:13, :281`
- Modify: `helao/ui/reflex/app.py:150-155, :878-:886`
- Test: `helao/core/tests/test_palette.py`, `helao/core/tests/test_log_tail.py:109`, `helao/core/tests/test_reflex_config.py`

**Interfaces:**
- Produces: `palette.REFLEX_CSS_VARS: Mapping[str, tuple[str, str]]` (name to `(light hex, dark hex)`), `palette.LOG_LEVEL_CSS: Mapping[str, str]` (level to `"var(--helao-log-…)"`), and `palette.reflex_theme_css() -> str` (`":root { … }\n.dark { … }\n"`). Task 5 extends the dark block and the var map.

- [ ] **Step 1: Write the failing tests.** Append to `test_palette.py`:

```python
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
    assert all(re.fullmatch(r"#[0-9a-f]{6}", c) for c in palette.LOG_LEVEL_TEXT.values())


def test_reflex_theme_css_declares_every_var_in_both_blocks() -> None:
    css = palette.reflex_theme_css()
    root, dark = css.split(".dark {")
    assert root.startswith(":root {")
    for name, (light, dark_value) in palette.REFLEX_CSS_VARS.items():
        assert f"{name}: {light}" in root
        assert f"{name}: {dark_value}" in dark
    for name, value in palette.CHART_CHROME.items():
        assert f"{name}: {value}" in root
```

In `test_log_tail.py:109` change `rows[0][4].startswith("#")` to `rows[0][4] == "var(--helao-log-error)"`.

Add to `test_reflex_config.py`:

```python
def test_theme_css_is_a_head_component():
    """`:root` and `.dark` var blocks ride the head_components seam."""
    from helao.ui.reflex.app import build_app

    heads = " ".join(str(c) for c in build_app({"servers": {}}, "NOPE").head_components)
    assert "--helao-log-debug" in heads and ".dark" in heads and "--chart-bg" in heads
```

- [ ] **Step 2: Run them and confirm they fail**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_palette.py helao/core/tests/test_log_tail.py helao/core/tests/test_reflex_config.py -q -p no:cacheprovider -k "log or theme"`
Expected: FAIL. `AttributeError: ... 'LOG_LEVEL_CSS'`, `'reflex_theme_css'`, and the `rows[0][4]` assertion.

- [ ] **Step 3: Implement.** Append to `palette.py`, after `CHART_CHROME`'s docstring:

```python
REFLEX_CSS_VARS: Final[Mapping[str, tuple[str, str]]] = {
    "--helao-log-debug": (TW[REFLEX_MUTED_TEXT], TW[REFLEX_MUTED_TEXT_DARK]),
    "--helao-log-info": (TW["slate-900"], TW["slate-200"]),
    "--helao-log-warning": (TW["amber-700"], TW["amber-400"]),
    "--helao-log-error": (TW["red-700"], TW["red-400"]),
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
    dark = {k: pair[1] for k, pair in REFLEX_CSS_VARS.items()}
    return f":root {{ {_declarations(light)}; }}\n.dark {{ {_declarations(dark)}; }}\n"
```

In `log_tail.py`, import `LOG_LEVEL_CSS` instead of `LOG_LEVEL_TEXT` (line 13), and make line 281 `LOG_LEVEL_CSS.get(level, LOG_LEVEL_CSS["INFO"]),`. `logs.py:214` (`style={"color": row[4]}`) is unchanged.

In `app.py`, drop `CHART_CHROME` from the palette import and add `reflex_theme_css`. Delete the `_root_vars = ...` line, and replace `rx.el.style(f":root {{ {_root_vars}; }}"),` with `rx.el.style(reflex_theme_css()),`. In the comment block above it, change "`--chart-*`" to "`--chart-*`/`--helao-*` (`:root` and `.dark`)".

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_palette.py helao/core/tests/test_log_tail.py helao/core/tests/test_reflex_config.py helao/core/tests/test_reflex_logs_page.py helao/core/tests/test_bokeh_theme.py -q -p no:cacheprovider`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
F="helao/ui/shared/palette.py helao/ui/shared/log_tail.py helao/ui/reflex/app.py helao/core/tests/test_palette.py helao/core/tests/test_log_tail.py helao/core/tests/test_reflex_config.py"
.helao-env/.pixi/envs/default/bin/python -m black $F
git -C /mnt/STORAGE/repos/helao/helao-async add $F
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "$(cat <<'EOF'
feat(reflex): inline DOM colours become --helao-* vars with :root/.dark blocks

/logs rows colour through var(--helao-log-*); reflex_theme_css() emits the
:root block (now carrying CHART_CHROME) and a .dark block. LOG_LEVEL_TEXT stays
hex for the CLI.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh
EOF
)"
```

---

### Task 5: Dark chart chrome, and a dual floor for colours baked into chart specs

**Files:**
- Modify: `helao/ui/shared/palette.py` (`GROUP_SHADES` :972, `GROUP_SELECTED_OUTLINE` :1006, `GROUP_EDGE_TEXT` :1009, `GROUP_BADGE_CLASSES["estop"]` :1019; new `CHART_CHROME_DARK` after `CHART_CHROME`; `REFLEX_CSS_VARS`; `reflex_theme_css`)
- Test: `helao/core/tests/test_palette.py` (`test_group_standalone_roles_clear_their_floors`; new section), `helao/core/tests/test_reflex_plots.py`

**Interfaces:**
- Consumes: `REFLEX_CSS_VARS`, `reflex_theme_css`, `_check`, `TRACE_ROWS` (Tasks 1 and 4).
- Produces: `palette.CHART_CHROME_DARK: Mapping[str, str]` (a subset of `CHART_CHROME`'s keys). `palette.GROUP_EDGE_TEXT == "var(--helao-group-edge-text)"`.

- [ ] **Step 1: Write the failing tests.** Append to `test_palette.py`:

```python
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
    "GROUP_SELECTED_OUTLINE": ("slate-500", FLOOR_CONTROL, 4.76, 3.75),
    # ternary edges and timeline partitions bake CHART_CHROME["--chart-axis"]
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
    lightest_ok_on_dark = FLOOR_BODY_TEXT * (_luminance(TW[DARK_CHART_BG]) + 0.05) - 0.05
    assert lightest_ok_on_dark > darkest_ok_on_white


def test_group_edge_text_is_a_mode_switched_var() -> None:
    assert palette.GROUP_EDGE_TEXT == "var(--helao-group-edge-text)"
    light, dark = palette.REFLEX_CSS_VARS["--helao-group-edge-text"]
    assert contrast_ratio(light, WHITE) == pytest.approx(10.35, abs=0.01)
    assert contrast_ratio(dark, TW[DARK_CHART_BG]) == pytest.approx(12.02, abs=0.01)
```

In `test_group_standalone_roles_clear_their_floors`, delete the line `assert contrast_ratio(palette.GROUP_EDGE_TEXT, white) >= FLOOR_BODY_TEXT`.

Add to `test_reflex_plots.py`:

```python
def test_a_var_text_colour_survives_marks_chart():
    """xy validates mark colours; var() must pass through to the browser."""
    from helao.ui.shared.palette import GROUP_EDGE_TEXT

    text = {
        "kind": "text",
        "x": 0.0,
        "y": 0.0,
        "value": "edge",
        "dx": 0.0,
        "dy": 0.0,
        "color": GROUP_EDGE_TEXT,
        "anchor": "start",
    }
    assert GROUP_EDGE_TEXT in str(_mc([text]).spec)
```

(If `marks_chart` rejects that dict shape, copy the exact text-mark dict that `netgraph.NetGraph.marks()` emits at `netgraph.py:220-229`.)

- [ ] **Step 2: Run them and confirm they fail**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_palette.py helao/core/tests/test_reflex_plots.py -q -p no:cacheprovider -k "chart or baked or edge or var_text"`
Expected: FAIL. `AttributeError: ... 'CHART_CHROME_DARK'`. `GROUP_SELECTED_OUTLINE is not slate-500` and `GROUP_STATE_COLORS[estop] is not rose-800`. `GROUP_EDGE_TEXT` is still a hex value.

- [ ] **Step 3: Implement in `palette.py`.**

`GROUP_SHADES["estop"] = "rose-800"`, and `GROUP_BADGE_CLASSES["estop"] = "bg-rose-800 text-white"`. Add to the `GROUP_SHADES` docstring: "`estop` is `rose-800`, not `red-900`: as an edge stroke `red-900` measures 1.78 on the dark chart, under the 2.0 trace floor. `rose-800` is 8.02 / 2.23 and stays ΔE 35 from `error`."

```python
GROUP_SELECTED_OUTLINE: Final[str] = TW["slate-500"]
#: slate-500, not slate-900: the outline is baked into the timeline spec and has
#: to clear 3.0 on both chart backgrounds (4.76 white, 3.75 slate-900).
```

```python
#: Edge and subtext labels on the /group graph. A CSS var: no shade clears 4.5
#: on both white and slate-900 (see test_no_single_shade_carries_body_text...),
#: and xy resolves var() colours in the DOM.
GROUP_EDGE_TEXT: Final[str] = "var(--helao-group-edge-text)"
```

After `CHART_CHROME`'s docstring (before `REFLEX_CSS_VARS`):

```python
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
```

Add `"--helao-group-edge-text": (TW["slate-700"], TW["slate-300"]),` to `REFLEX_CSS_VARS`. In `reflex_theme_css`, change the dark line to `dark = {**CHART_CHROME_DARK, **{k: pair[1] for k, pair in REFLEX_CSS_VARS.items()}}`.

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_palette.py helao/core/tests/test_reflex_plots.py helao/core/tests/test_reflex_netgraph.py helao/core/tests/test_reflex_timeline_strip.py helao/core/tests/test_reflex_group.py helao/core/tests/test_reflex_group_multi.py helao/core/tests/test_bokeh_theme.py -q -p no:cacheprovider`
Expected: all pass. The light `test_chart_chrome_values` and `CHART_SURFACE_ROWS` are unchanged and still green.

- [ ] **Step 5: Commit**

```bash
F="helao/ui/shared/palette.py helao/core/tests/test_palette.py helao/core/tests/test_reflex_plots.py"
.helao-env/.pixi/envs/default/bin/python -m black $F
git -C /mnt/STORAGE/repos/helao/helao-async add $F
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "$(cat <<'EOF'
feat(palette): dark chart chrome; spec-baked colours clear both chart backgrounds

CHART_CHROME_DARK (slate-900 bg) in the .dark block. Baked colours measured on
white and slate-900: selected outline -> slate-500, estop -> rose-800; group edge
text becomes var(--helao-group-edge-text), since no shade clears 4.5 on both.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh
EOF
)"
```

---

### Task 6: Colour-mode toggle in the nav bar

**Files:**
- Modify: `helao/ui/reflex/app.py` (`_nav`, :600-:630)
- Test: `helao/core/tests/test_reflex_favicon.py`

**Interfaces:**
- Produces: `app.COLOR_MODES: tuple[tuple[str, str, str], ...]` (value, Lucide icon, accessible label) and `app._color_mode_toggle() -> rx.Component`. Task 7 clicks by these labels.

- [ ] **Step 1: Write the failing test.** Add to `test_reflex_favicon.py`:

```python
def test_nav_ends_with_the_colour_mode_toggle():
    nav = str(app._nav())
    root = nav.index("RadixThemesSegmentedControl.Root")
    toggle = nav[root:]
    assert nav.index("Admin") < root
    assert 'size:"1"' in toggle
    assert "setColorMode" in toggle and "rawColorMode" in toggle
    assert [v for v, _, _ in app.COLOR_MODES] == ["system", "light", "dark"]
    for value, icon, label in app.COLOR_MODES:
        assert f'value:"{value}"' in toggle
        assert f"Lucide{icon.capitalize()}" in toggle
        assert label in toggle
```

- [ ] **Step 2: Run it and confirm it fails**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_reflex_favicon.py -q -p no:cacheprovider`
Expected: FAIL with `ValueError: substring not found`.

- [ ] **Step 3: Implement in `app.py`.** Add `from reflex.style import color_mode, set_color_mode` with the other imports. Add above `_nav`:

```python
#: Colour-mode toggle entries in display order: (stored value, Lucide icon,
#: accessible label). Reflex keeps the choice in the browser's localStorage.
COLOR_MODES = (
    ("system", "monitor", "Follow the desktop"),
    ("light", "sun", "Light mode"),
    ("dark", "moon", "Dark mode"),
)


def _color_mode_toggle():
    """Light / dark / system control; size "1" keeps it inside the nav bar."""
    return rx.segmented_control.root(
        *[
            rx.segmented_control.item(
                rx.icon(icon, size=14),
                value=value,
                custom_attrs={"aria-label": label, "title": label},
            )
            for value, icon, label in COLOR_MODES
        ],
        on_change=set_color_mode,
        value=color_mode,
        size="1",
    )
```

In `_nav`, add `_color_mode_toggle(),` right after `*[_nav_menu(label, items, gated) for label, items, gated in NAV_MENUS],`.

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_reflex_favicon.py helao/core/tests/test_reflex_config.py helao/core/tests/test_reflex_routes_e2e.py -q -p no:cacheprovider`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
F="helao/ui/reflex/app.py helao/core/tests/test_reflex_favicon.py"
.helao-env/.pixi/envs/default/bin/python -m black $F
git -C /mnt/STORAGE/repos/helao/helao-async add $F
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "$(cat <<'EOF'
feat(reflex): system/light/dark toggle at the right end of the nav bar

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh
EOF
)"
```

---

### Task 7: Full browser check, chart repaint, and docs

**Files:**
- Modify: `helao/core/tests/browser_check_dark_mode.py`
- Test: `helao/core/tests/test_reflex_favicon.py`
- Modify (only if Step 6 fails): `helao/ui/reflex/xy_component.py` (~:530), `helao/core/tests/test_reflex_xy_component.py`
- Modify: `helao/ui/shared/CLAUDE.md`, `helao/ui/reflex/CLAUDE.md`

**Interfaces:**
- Consumes: `app.COLOR_MODES` (Task 6), and `open_page`, `html_mode`, `modal_rgb`, `is_dark`, `nav_height`, `check_binding` (Task 2).

- [ ] **Step 1: Pin the labels the check clicks.** Add to `test_reflex_favicon.py`:

```python
def test_browser_check_clicks_the_labels_the_nav_renders():
    from helao.core.tests import browser_check_dark_mode as check

    assert check.MODE_LABELS == {v: label for v, _, label in app.COLOR_MODES}
```

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_reflex_favicon.py -q -p no:cacheprovider`
Expected: FAIL with `AttributeError: ... 'MODE_LABELS'`.

- [ ] **Step 2: Extend the check.** Add to `browser_check_dark_mode.py` after `nav_height`. Set `NAV_BAR_PX` to the `nav=` value Task 2 Step 6 printed; the spec expects 36.

```python
ROUTES = ("/", "/operator", "/group", "/live", "/logs")
#: Accessible names of the toggle items; equal to app.COLOR_MODES (pinned by
#: test_reflex_favicon.py).
MODE_LABELS = {
    "system": "Follow the desktop",
    "light": "Light mode",
    "dark": "Dark mode",
}
#: The bar's height before the toggle existed (Task 2 measured it).
NAV_BAR_PX = 36.0
FLOOR_BODY_TEXT = 4.5
FLOOR_HEADING_TEXT = 3.0
#: (role, selector, floor). The heading is required on every route. The others
#: are measured wherever a route renders them, and each must be measured at
#: least once in the run: a probe that never matched proves nothing.
TEXT_PROBES = (
    ("heading", "h1", FLOOR_HEADING_TEXT),
    ("body", "p", FLOOR_BODY_TEXT),
    ("muted", '[class~="text-slate-600"]', FLOOR_BODY_TEXT),
    ("table header", 'th[class*="bg-"]', FLOOR_BODY_TEXT),
)


def measure_text(page, selector: str):
    """Contrast of the first match's text colour against its painted background."""
    locator = page.locator(selector)
    if locator.count() == 0:
        return None
    element = locator.first
    fg = to_srgb(page, element.evaluate("(e) => getComputedStyle(e).color"))
    return contrast(fg, modal_rgb(element))


def check_state(page, tag, expect, measured, logos, problems) -> None:
    got = html_mode(page)
    if got != expect:
        problems.append(f"{tag}: html is {got}, expected {expect}")
    shell = modal_rgb(page.locator(SHELL).first)
    if is_dark(shell) != (expect == "dark"):
        problems.append(f"{tag}: shell paints {shell}, not {expect}")
    height = nav_height(page)
    if abs(height - NAV_BAR_PX) > 0.5:
        problems.append(f"{tag}: nav bar {height:.1f}px, expected {NAV_BAR_PX}px")
    logo = page.locator('img[alt="HELAO"]')
    if logo.count() != 1:
        problems.append(f"{tag}: {logo.count()} nav logos, expected 1")
    else:
        logos.setdefault(expect, set()).add(logo.first.get_attribute("src"))
    for role, selector, floor in TEXT_PROBES:
        ratio = measure_text(page, selector)
        if ratio is None:
            if role == "heading":
                problems.append(f"{tag}: no {selector} to measure")
            continue
        measured.add(role)
        if ratio < floor:
            problems.append(f"{tag}: {role} contrast {ratio} < {floor}")


def check_route(browser, base, route, os_scheme, measured, logos, problems) -> None:
    """System follows the OS; the toggle overrides it; the choice survives a reload."""
    page, errors = open_page(browser, base, route, os_scheme)
    opposite = "dark" if os_scheme == "light" else "light"
    check_state(page, f"{route} os={os_scheme} system", os_scheme, measured, logos, problems)
    page.get_by_label(MODE_LABELS[opposite]).click()
    page.wait_for_timeout(500)
    check_state(page, f"{route} os={os_scheme} ->{opposite}", opposite, measured, logos, problems)
    page.reload(wait_until="load")
    page.wait_for_timeout(SETTLE_MS)
    check_state(page, f"{route} os={os_scheme} {opposite} reloaded", opposite, measured, logos, problems)
    problems.extend(f"{route}: {e}" for e in errors if e.startswith("XY-COLOR"))
    page.close()


def check_charts(browser, base, problems) -> None:
    """A drawn chart's background follows the toggle without a reload."""
    for route in ("/live", "/group"):
        page, errors = open_page(browser, base, route, "light")
        page.wait_for_selector("canvas", timeout=60000)
        page.wait_for_timeout(SETTLE_MS)
        host = page.locator("canvas").first.locator("xpath=..")
        before = modal_rgb(host)
        page.get_by_label(MODE_LABELS["dark"]).click()
        page.wait_for_timeout(1000)
        after = modal_rgb(host)
        print(f"{route} chart: light {before} -> dark {after}")
        if is_dark(before) or not is_dark(after):
            problems.append(f"{route}: chart bg {before} -> {after} did not follow the toggle")
        problems.extend(f"{route}: {e}" for e in errors if e.startswith("XY-COLOR"))
        page.close()
```

Replace `main` with:

```python
def main() -> int:
    from playwright.sync_api import sync_playwright

    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    base = args[0].rstrip("/")
    problems: list = []
    measured: set = set()
    logos: dict = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        check_binding(browser, base, problems)
        for route in ROUTES:
            for os_scheme in OS_SCHEMES:
                check_route(browser, base, route, os_scheme, measured, logos, problems)
        if "--charts" in sys.argv:
            check_charts(browser, base, problems)
        browser.close()
    missing = {role for role, _, _ in TEXT_PROBES} - measured
    if missing:
        problems.append(f"text probes never matched: {sorted(missing)}")
    light, dark = logos.get("light", set()), logos.get("dark", set())
    if not light or not dark or light & dark:
        problems.append(f"nav logo does not switch: light={light} dark={dark}")
    for problem in problems:
        print("FAIL", problem)
    print("PASS" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0
```

Run Step 1's test again. Expected: PASS.

- [ ] **Step 3: Rebuild the static harness and run the style checks.** Tasks 3–6 changed `class_name=` usage, so a stale bundle would render the new utilities unstyled. Rerun the Task 2 Step 5 build line, restart the `http.server` on 5099, then:

Run: `PYTHONPATH=$PWD /tmp/claude-1000/darkmode/venv/bin/python helao/core/tests/browser_check_dark_mode.py http://127.0.0.1:5099`
Expected: `PASS`. If a contrast fails, the printed ratio is a rendered one. Fix the shade in `palette.py` (and its pinned row) and do not loosen a floor.

- [ ] **Step 4: Launch the sim group for the chart checks** (two background commands; wait on the marker, not `pgrep`):

```bash
D=/tmp/claude-1000/darkmode
( cd /mnt/STORAGE/repos/helao/helao-async && REFLEX_ALLOW_LOCAL_BUILD=1 bash ./helao.sh launch goldenreflex --no-hot-reload > "$D/launch.log" 2>&1; echo $? > "$D/launch.done" )
for i in $(seq 1 120); do curl -sf -o /dev/null http://127.0.0.1:5010/ && break; sleep 5; done; echo ready
```

`goldenreflex` is the `test` deployment's sim group; its `root:` is `/tmp/helao-reflex`.

- [ ] **Step 5: Run the full check, including charts**

Run: `PYTHONPATH=$PWD /tmp/claude-1000/darkmode/venv/bin/python helao/core/tests/browser_check_dark_mode.py http://127.0.0.1:5010 --charts`
Expected: `/live chart: light (…) -> dark (…)` and `/group chart: …` lines, no `XY-COLOR` failures, `PASS`. Then stop the group: `bash ./helao.sh stop goldenreflex`.

- [ ] **Step 6: Run this only if Step 5 reports `did not follow the toggle`.** xy is expected to repaint on its own: its client observes `class` changes on every ancestor of the chart root and calls `refreshTheme()`. If it does not, re-render on a mode switch in the shim. In `xy_component.py`, right after `st.cleanup = st.module.render({ model: st.model, el: st.el });` (~:530), add:

```js
    // xy reads --chart-* when it renders; re-render when <html> changes mode.
    st.themeObserver ??= new MutationObserver(() => {
      if (st.cleanup) st.cleanup();
      st.cleanup = st.module.render({ model: st.model, el: st.el });
    });
    st.themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
```

Wherever the shim's teardown calls `st.cleanup()`, add `st.themeObserver?.disconnect();`. Add to `test_reflex_xy_component.py`:

```python
def test_shim_rerenders_on_a_colour_mode_switch():
    from helao.ui.reflex import xy_component

    assert "st.themeObserver" in xy_component._SHIM_JS
    assert 'attributeFilter: ["class"]' in xy_component._SHIM_JS
    assert "st.themeObserver?.disconnect()" in xy_component._SHIM_JS
```

Rerun Steps 4–5. Expected: `PASS`.

- [ ] **Step 7: Docs.** Add to `helao/ui/shared/CLAUDE.md`, after the muted-text bullet:

```markdown
- **Every Reflex colour role is a light/dark pair (spec 2026-12-17).** Shade-name roles have `_DARK` twins (`REFLEX_PAGE_TINTS_DARK` is each tint's `-950`, `REFLEX_TABLE_HUES_DARK` is `X-900`/`X-200`/`X-400`, `REFLEX_MUTED_TEXT_DARK` is `slate-400`), and class constants carry their own `dark:` utilities. `test_palette.py` finds every `REFLEX_*_CLASS(ES)`/`GROUP_*_CLASS(ES)` by name and fails on a colour utility without a `dark:` partner, unless the string is in `REFLEX_MODE_INVARIANT_CLASSES` (the /group badges only). The same rule is swept over the Reflex source in this repo. Inline DOM colours are `var(--helao-*)` from `REFLEX_CSS_VARS`, and `reflex_theme_css()` emits the `:root` and `.dark` blocks. Colours baked into xy specs must clear their floor on both chart backgrounds (white, `slate-900`). `GROUP_EDGE_TEXT` cannot, which is proved arithmetically in its test, so it is a CSS var that xy resolves in the DOM. `LOG_LEVEL_TEXT` stays hex because the CLI's ANSI colours read it.
```

Add to `helao/ui/reflex/CLAUDE.md`, after the colour-related bullets. Name the mechanism Task 2 settled on:

```markdown
- **Dark mode keys off one class.** Reflex puts `light`/`dark` on `<html>`. `rxconfig.py` binds Tailwind's `dark:` to that class (`darkMode: "selector"`); Tailwind v4's default is the `prefers-color-scheme` media query, which ignores the nav toggle. Radix and the `--chart-*`/`--helao-*` variables follow the same class. The toggle is `_color_mode_toggle` in `app.py`, and the choice lives in `localStorage["theme"]`. xy re-reads its theme when any ancestor's `class` changes, so open charts repaint without a remount. The data browser's gridjs table deliberately stays light in dark mode. Check with `helao/core/tests/browser_check_dark_mode.py` (static bundle for styles; a launched group plus `--charts` for charts).
```

- [ ] **Step 8: Run the whole palette and Reflex suite one last time**

Run: `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python run_tests.py --filter reflex` and then `PYTHONPATH=. .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_palette.py helao/core/tests/test_log_tail.py helao/core/tests/test_bokeh_theme.py -q -p no:cacheprovider`
Expected: no `FAIL` lines (`ENV`/`FLAKY` as on the baseline), and the pytest run passes.

- [ ] **Step 9: Commit**

```bash
F="helao/core/tests/browser_check_dark_mode.py helao/core/tests/test_reflex_favicon.py helao/ui/shared/CLAUDE.md helao/ui/reflex/CLAUDE.md"
# add helao/ui/reflex/xy_component.py helao/core/tests/test_reflex_xy_component.py to F if Step 6 ran
.helao-env/.pixi/envs/default/bin/python -m black helao/core/tests/browser_check_dark_mode.py helao/core/tests/test_reflex_favicon.py
git -C /mnt/STORAGE/repos/helao/helao-async add $F
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "$(cat <<'EOF'
test(reflex): browser check for dark mode; docs

Five routes at both OS schemes, the toggle set against the OS and reloaded:
html class, rendered text contrast, nav height and logo, chart repaint.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh
EOF
)"
```

---

## Follow-ups (not in this plan)

- The `hte` repo's Reflex panels (cloned at `helao/deploy/hte`) and private deployments' panels: replace their hand-written colour literals with the palette constants, in their own repositories.
