import base64

from helao.ui.reflex import app


def test_favicon_is_the_dark_helao_icon_inline():
    href = app.favicon_href()
    prefix = "data:image/svg+xml;base64,"
    assert href.startswith(prefix)
    assert base64.b64decode(href[len(prefix) :]) == app.FAVICON_SVG.read_bytes()
    assert app.FAVICON_SVG.name == "helao_icon_dark.svg"


def test_nav_logo_follows_the_color_mode():
    nav = str(app._nav())
    light = app.icon_href(app.NAV_LOGO_LIGHT)
    dark = app.icon_href(app.NAV_LOGO_DARK)
    assert app.NAV_LOGO_LIGHT.name == "helao_icon_light.svg"
    assert app.NAV_LOGO_DARK == app.FAVICON_SVG
    assert "resolvedColorMode" in nav
    assert nav.index(light) < nav.index("HELAO dashboard")
    assert nav.index(dark) < nav.index("HELAO dashboard")
    assert nav.count(f'["height"] : "{app.NAV_LOGO_HEIGHT}"') == 2


def test_nav_has_no_bottom_padding_above_the_page_gap():
    # the page stack's own gap already spaces the divider; bottom padding doubled it
    assert '["padding"] : "0.75em 1em 0"' in str(app._nav())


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


def test_browser_check_clicks_the_labels_the_nav_renders():
    from helao.core.tests import browser_check_dark_mode as check

    assert check.MODE_LABELS == {v: label for v, _, label in app.COLOR_MODES}
