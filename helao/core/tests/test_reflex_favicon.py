import base64

from helao.ui.reflex import app


def test_favicon_is_the_dark_helao_icon_inline():
    href = app.favicon_href()
    prefix = "data:image/svg+xml;base64,"
    assert href.startswith(prefix)
    assert base64.b64decode(href[len(prefix) :]) == app.FAVICON_SVG.read_bytes()
    assert app.FAVICON_SVG.name == "helao_icon_dark.svg"


def test_nav_shows_the_logo_left_of_the_heading_at_heading_height():
    nav = str(app._nav())
    logo = nav.index(app.favicon_href())
    assert logo < nav.index("HELAO dashboard")
    assert f'["height"] : "{app.NAV_LOGO_HEIGHT}"' in nav
