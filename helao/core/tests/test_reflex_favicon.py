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
