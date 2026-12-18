# Reflex UI dark mode — design

Date: 2026-12-17. Status: approved design, awaiting spec review.

## Problem

Reflex's default colour mode is `system`, and helao never overrides it. With the
desktop in dark mode, Radix switches its default text to near-white
(`rgb(237,238,240)`, measured in Chromium on `/operator`), while every helao
surface keeps its light shade from `palette.py` (`bg-*-50` page tints, white table
bodies, white chart backgrounds). Most body text inherits the Radix default, so it
becomes near-white on near-white. The opposite failure also exists: text that
helao colours explicitly for light surfaces (`text-slate-600` muted, `text-red-600`
errors, `text-amber-700` warnings, `GROUP_EDGE_TEXT`) loses contrast once its
surface turns dark.

## Owner decisions

1. **Dark hue tints.** In dark mode each route keeps its own hue as a dark canvas
   (the `*-950` shade of its light `*-50` tint), so the "which page am I on" signal
   survives.
2. **Dark charts.** xy charts take a dark background in dark mode; the colours
   drawn on them are re-measured against it.
3. **Reflex only.** The Bokeh stack stays light. Its shadow-DOM theming
   (`helao/ui/shared/CLAUDE.md`) makes dark mode there a separate project.
4. **Nav toggle.** A light / dark / system control in the nav bar. `system` is the
   default and follows the desktop; the choice is remembered per browser.

## Design

### 1. Mode selection

- A three-way segmented control (`system` / `light` / `dark`; Lucide icons
  `monitor`, `sun`, `moon`) at the right end of the nav bar, after Admin. It is
  Reflex's documented recipe: `rx.segmented_control.root(..., on_change=set_color_mode,
  value=color_mode)` from `reflex.style`. Reflex stores the choice in the browser;
  nothing is stored server-side.
- Size `"1"`, so the control fits inside the nav's 36px height (see the nav padding
  fix, 407fe823). The browser check asserts the bar height is unchanged.
- `rxconfig.py` sets `default_color_mode="system"` explicitly, so a Reflex default
  change cannot silently move it.
- The nav logo already switches with the mode (`rx.color_mode_cond`, abff7779).

### 2. One switch: the `.dark` class

Reflex applies the resolved mode as a `light`/`dark` class on `<html>`. Tailwind
v4's `dark:` variant defaults to the `prefers-color-scheme` media query, which
ignores the toggle. So `dark:` is bound to the class: Tailwind, Radix and the CSS
variables below all key off `.dark`, and the toggle overrides the desktop for all
three at once.

Mechanism: the Tailwind plugin compiles through a legacy `tailwind.config.js`
(`@config`), so `TailwindV4Plugin(config={"darkMode": "selector"})` (or an
injected `@custom-variant dark (&:where(.dark, .dark *));`) binds it. The plan
picks whichever one a browser check proves, at both OS schemes, with the toggle
set against the OS.

### 3. Palette: every Reflex role becomes a pair

`palette.py` stays the single source of every colour; nothing outside it gains a
colour literal, and the AST sweep stays as it is.

- **Shade-name roles** (`REFLEX_PAGE_TINTS`, `REFLEX_TABLE_HUES`,
  `REFLEX_MUTED_TEXT`, `REFLEX_HEADER_TRIM`, the `REFLEX_CONTROL_*`,
  `REFLEX_MOTION_*`, `REFLEX_PSTAT_STOP_CLASS`, `GROUP_BADGE_CLASSES`,
  `GROUP_ERROR_TEXT_CLASS`, `REFLEX_WARNING_TEXT_CLASS`) each gain a dark
  counterpart, kept beside the light one. The class helpers
  (`reflex_page_class`, `reflex_header_class`, `reflex_table_class`,
  `reflex_muted_text_class`, …) emit both, e.g. `bg-sky-50 dark:bg-sky-950`.
  Call sites that already go through a helper change nothing.
- **Page tints:** light `X-50` pairs with dark `X-950`. Table bodies, which stay
  white in light mode, become one neutral dark surface (a slate shade one step off
  the canvas, chosen by the surface floor below). Table header rows keep their
  per-kind hue: a dark `X-900` header with light `X-200` text, bordered in `X-800`
  (final shades chosen by the contrast tables, not by this spec).
- **Hand-written literals.** The ~18 `class_name` strings written outside the
  palette (`bg-white`, `bg-slate-50`, `text-red-600`, `text-amber-700`,
  `bg-red-900 … text-white`, and so on in `helao/ui/reflex/`) move into named
  palette constants that carry both modes. A new test fails on any `bg-`, `text-`
  or `border-` colour utility in the Reflex stack that has no `dark:` partner,
  unless it is listed as mode-invariant (white text on a saturated button reads in
  both).
- **Inline style colours in the DOM** (`LOG_LEVEL_TEXT` in `logs.py`, the pstat
  panel, and other `style={"color": hex}` sites) become CSS custom properties:
  the palette emits a `:root { --helao-… }` block and a `.dark { --helao-… }`
  block through the existing `head_components` seam, and the site writes
  `var(--helao-…)`. The palette authors both blocks, so the sweep is unaffected.
- **Reflex panels in deployments** use the same helpers and pick up dark pairs
  without edits. Hand-written literals in panels outside this repo are fixed in
  their own repositories, after this lands; the new guard covers this repo's
  Reflex stack only.

### 4. Charts

- `CHART_CHROME` gains a dark counterpart, emitted as `.dark { --chart-… }` after
  the existing `:root` block: dark `--chart-bg`, light axis/tick text, a grid one
  step off the background. `marks_chart`'s transparent background override is
  unaffected.
- **Colours baked into xy specs do not switch with the mode.** Series colours
  (`SERIES`), `AVERAGE_SPECTRUM`, `WINDOW_BAND`, the `GROUP_*` node, edge and
  label colours, and timeline marks are hex values inside the chart spec, which
  the server builds without knowing the browser's mode. Rule: each such colour
  must clear its floor on **both** chart backgrounds. The contrast tables measure
  every one against the light and the dark `--chart-bg`. A colour that fails on
  dark is replaced by one shade that passes on both. A per-mode spec is a fallback
  only if no such shade exists; the plan must record why.
- Colormaps (`PLATEMAP`, `TOTALS`, `WINDOW_COLORMAP`, the spectra ramp) and the
  plate-photo underlay are data encodings and are not changed.
- **xy must repaint on toggle.** If xy reads `--chart-*` only when a chart is
  created, flipping the toggle leaves open charts in the old mode until remount.
  The browser check toggles with charts open and asserts the computed chart
  background follows. If it does not, the shim re-applies the variables when the
  `<html>` class changes (one `MutationObserver` in `xy_component.py`).

### 5. Tests

- **Dark contrast tables** in `test_palette.py`, mirroring the light ones with the
  same per-role floors: body text 4.5, headings 3.0, controls 3.0, traces 2.0 with
  CIE76 ΔE ≥ 15 between adjacent `SERIES`, surfaces 1.20. Same `_check` mechanics:
  each measured ratio pinned to 2 dp and cleared against its floor;
  `ACCEPTED_CONTRAST_EXCEPTIONS` stays empty. The existing light tables are not
  changed.
- **Pairing completeness:** every light Reflex role has a dark counterpart, and
  every helper's output contains a `dark:` utility for each colour utility it emits.
- **Chart dual floor:** every spec-baked colour clears its floor on both
  `--chart-bg` values.
- **No unpaired utility** in `helao/ui/reflex/` (the guard in §3).
- **Browser check** (headless Chromium, the existing static-bundle harness): on
  `/`, `/operator`, `/group`, `/live` and `/logs`, at OS light and OS dark, and
  with the toggle forced against the OS:
  - the `<html>` class matches the chosen mode;
  - the computed contrast of heading, body, muted and table-header text against
    its actual rendered background clears its floor (measured pixels, not hex:
    Tailwind v4 renders OKLCH, see `helao/ui/shared/CLAUDE.md`);
  - the nav bar stays 36px and the right logo shows;
  - a chart's computed background follows a toggle without a reload.

## Out of scope

- Bokeh dark mode.
- Recolouring colormaps or the plate photo.
- A server-side per-user preference (the browser remembers the toggle).

## Rollout

Bundles rebuild themselves on the next launch (the stamp covers every changed
module). No config change. Stations that never open the toggle keep following
their desktop, so a station on a light desktop sees no change.
