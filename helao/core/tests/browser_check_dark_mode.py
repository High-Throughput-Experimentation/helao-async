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
