"""The /versions page builds, is registered under Admin, and binds Refresh."""


def test_versions_registered_under_admin():
    from helao.ui.reflex import app

    assert "/versions" in app.SHELL_ROUTES
    admin = dict((m[0], m) for m in app.NAV_MENUS)["Admin"]
    assert ("Versions", "/versions") in admin[1]
    assert "Versions" in app.NAV_ICONS


def test_versions_tint_exists():
    from helao.ui.shared.palette import REFLEX_PAGE_TINTS

    assert "/versions" in REFLEX_PAGE_TINTS


def test_versions_page_renders():
    # Rendering, not importing, is what surfaces event-binding errors
    # (EventHandlerArgTypeMismatchError) -- see helao/ui/reflex/CLAUDE.md.
    from helao.ui.reflex.versions import configure_versions, versions_page

    configure_versions({"root": "/nonexistent", "servers": {}})
    versions_page().render()


def test_versions_rows_render_with_data():
    from helao.ui.reflex.versions import _repo_row, _server_row

    import reflex as rx

    rx.vstack(
        _repo_row(["r", "abc", "2026-01-01T00:00:00+00:00", ""]),
        _server_row(["k", "h:1", "action", "online", "abc", "drift", ""]),
    ).render()
