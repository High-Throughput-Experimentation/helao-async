"""Headless check of the Reflex UI dark mode (spec 2026-12-17, section 5).

Run from a scratch venv (playwright==1.62.0 and pillow), never the helao env:

    PYTHONPATH=<repo> <venv>/bin/python helao/core/tests/browser_check_dark_mode.py <base url> [--live] [--charts]

``<base url>`` is either a static bundle served by ``python -m http.server`` (no
backend) or a launched group's Reflex frontend. ``--live`` (a launched group)
clicks the toggle; without it the choice is stored in ``localStorage`` and the
page reloaded, since a static bundle never runs the click. ``--charts`` implies
``--live`` and adds the chart checks, because a static bundle draws no chart.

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
    # Page content only: the nav links are Radix accent links, not body text.
    ("body", f"{SHELL} > *:not(:first-child) p", FLOOR_BODY_TEXT),
    ("muted", '[class~="text-slate-600"]', FLOOR_BODY_TEXT),
    ("table header", 'th[class*="bg-"]', FLOOR_BODY_TEXT),
)

#: Probe roles a static bundle (no backend) cannot render.
STATIC_UNRENDERED = {"muted"}


def measure_text(page, selector: str):
    """Contrast of the first match's text colour against its painted background."""
    # Only a visible match can be screenshotted (a closed menu holds hidden text).
    locator = page.locator(f"{selector} >> visible=true")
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


def check_route(
    browser, base, route, os_scheme, measured, logos, problems, click=True
) -> None:
    """System follows the OS; the toggle overrides it; the choice survives a reload.

    *click* needs a connected backend: Reflex runs events in order, and a
    page's on-mount backend events queue behind a missing socket, so on a
    static bundle the client-side ``set_color_mode`` never runs. There the
    choice is stored the way the toggle stores it, then the page is reloaded.
    """
    page, errors = open_page(browser, base, route, os_scheme)
    opposite = "dark" if os_scheme == "light" else "light"
    check_state(
        page, f"{route} os={os_scheme} system", os_scheme, measured, logos, problems
    )
    if click:
        page.get_by_label(MODE_LABELS[opposite]).click()
        page.wait_for_timeout(500)
    else:
        page.evaluate(f"localStorage.setItem('theme', '{opposite}')")
        page.reload(wait_until="load")
        page.wait_for_timeout(SETTLE_MS)
    how = "clicked" if click else "stored"
    check_state(
        page,
        f"{route} os={os_scheme} ->{opposite} ({how})",
        opposite,
        measured,
        logos,
        problems,
    )
    page.reload(wait_until="load")
    page.wait_for_timeout(SETTLE_MS)
    check_state(
        page,
        f"{route} os={os_scheme} {opposite} reloaded",
        opposite,
        measured,
        logos,
        problems,
    )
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
            problems.append(
                f"{route}: chart bg {before} -> {after} did not follow the toggle"
            )
        problems.extend(f"{route}: {e}" for e in errors if e.startswith("XY-COLOR"))
        page.close()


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
    # --live: a launched group (clicks the toggle); otherwise a static bundle.
    live = "--live" in sys.argv or "--charts" in sys.argv
    problems: list = []
    measured: set = set()
    logos: dict = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        check_binding(browser, base, problems)
        for route in ROUTES:
            for os_scheme in OS_SCHEMES:
                check_route(
                    browser,
                    base,
                    route,
                    os_scheme,
                    measured,
                    logos,
                    problems,
                    click=live,
                )
        if "--charts" in sys.argv:
            check_charts(browser, base, problems)
        browser.close()
    missing = {role for role, _, _ in TEXT_PROBES} - measured
    if not live:
        # Muted text sits in backend-fed rows; a static bundle never renders it.
        missing -= STATIC_UNRENDERED
    if missing:
        problems.append(f"text probes never matched: {sorted(missing)}")
    light, dark = logos.get("light", set()), logos.get("dark", set())
    if not light or not dark or light & dark:
        problems.append(f"nav logo does not switch: light={light} dark={dark}")
    for problem in problems:
        print("FAIL", problem)
    print("PASS" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
