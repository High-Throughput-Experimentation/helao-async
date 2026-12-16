import base64

from helao.ui.reflex import app


def test_favicon_is_the_dark_helao_icon_inline():
    href = app.favicon_href()
    prefix = "data:image/svg+xml;base64,"
    assert href.startswith(prefix)
    assert base64.b64decode(href[len(prefix):]) == app.FAVICON_SVG.read_bytes()
    assert app.FAVICON_SVG.name == "helao_icon_dark.svg"
