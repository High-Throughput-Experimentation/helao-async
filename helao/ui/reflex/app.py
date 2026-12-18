"""The single multi-page Reflex app for one HELAO orchestration group.

One process, one frontend build, and one route per page — rather than the
Bokeh stack's one server process and port per config entry. Panels are
discovered from the same ``live_vis`` / ``action_vis`` config keys the Bokeh
visualizers use, so a config that already declares visualizers needs no new
keys.

A panel module must expose:

* ``WS_PATH`` — ``"ws_live"`` or ``"ws_data"``
* ``STATE_BASE`` — :class:`LiveVisState` or :class:`ActionVisState`
* ``build(server_key, state_cls) -> rx.Component``
"""

__all__ = [
    "PanelTarget",
    "as_list",
    "as_dict",
    "panel_targets",
    "route_map",
    "server_links",
    "build_app",
    "app",
]

import asyncio
import base64
import contextlib
import os
import pathlib
from urllib.parse import urlsplit
from dataclasses import dataclass

import reflex as rx
from reflex.style import color_mode, set_color_mode
from fastapi import FastAPI

from helao.helpers import config_loader
from helao.helpers import helao_logging as logging
from helao.helpers.launcher_bootstrap import load_alert_config
from helao.helpers.quiet_connection_reset import quiet_connection_reset
from helao.helpers.tls import http_url

FAVICON_SVG = (
    pathlib.Path(__file__).resolve().parents[3]
    / "docs"
    / "assets"
    / "helao_icon_dark.svg"
)


#: Nav logos per colour mode.
NAV_LOGO_LIGHT = FAVICON_SVG.with_name("helao_icon_light.svg")
NAV_LOGO_DARK = FAVICON_SVG


def icon_href(svg: pathlib.Path) -> str:
    """*svg* as a data URI.

    Inline, so the same exported bundle shows it at the station root and behind
    the hub proxy's path prefix, with no asset path to rewrite.
    """
    return "data:image/svg+xml;base64," + base64.b64encode(svg.read_bytes()).decode(
        "ascii"
    )


def favicon_href() -> str:
    """The dark HELAO icon as a data URI for the tab/bookmark icon."""
    return icon_href(FAVICON_SVG)


def _load_backend_config() -> None:
    """Install the config and the server logger in a Reflex child process.

    ``reflex_launcher`` spawns ``reflex run --backend-only`` as a *child*
    process, and ``reflex export`` runs in its own process too. Both import this
    module fresh, where ``config_loader.CONFIG`` is ``None`` -- it is installed
    only in the launcher's own process. Without reading ``HELAO_REFLEX_CONFIG``
    here, both build a bare ``rx.App()`` with zero pages: the backend serves
    nothing, and the exported bundle ships no routes at all while still looking
    plausible, because assets are copied verbatim regardless of page content.

    Runs before the panel imports below: each binds ``LOGGER`` at import, so a
    logger installed later never reaches them and every module builds its own,
    without the alert handlers from ``alert_config_path``.
    """
    conf_arg = os.environ.get("HELAO_REFLEX_CONFIG")
    if config_loader.CONFIG or not conf_arg:
        return
    cfg_dict, _validated = config_loader.read_validated_config(conf_arg)
    config_loader.install_global_config(cfg_dict)
    cfg = config_loader.CONFIG
    assert cfg is not None  # install_global_config just set it
    key = os.environ.get("HELAO_REFLEX_SERVER_KEY", "")
    # bokeh_launcher sets this in its own process; the Reflex backend is
    # a child that loads the config itself, so it must too. Without it
    # deployment_search_order never tries the config's own deployment
    # and every panel resolves to "module not found".
    entry = (cfg.get("servers") or {}).get(key) or {}
    cfg["deployment"] = entry.get(
        "deployment",
        os.path.basename(
            os.path.dirname(os.path.dirname(cfg.get("loaded_config_path", "")))
        ),
    )
    # Logs go to ``<root>/LOGS/<key>_backend.jsonl`` (or the launcher's unified
    # file), not a temp dir no operator looks at. Its own file rather than
    # reflex_launcher's `<key>.jsonl`: two processes rotating one file collide
    # on Windows.
    root = cfg.get("root")
    if not root or logging.LOGGER is not None:
        return
    key = key or "reflex"
    # frontend and backend are one server; ``logger`` tells them apart
    logging.set_server_key(key)
    logging.LOGGER = logging.make_logger(
        logger_name=f"{key}_backend",
        log_dir=os.path.join(root, "LOGS"),
        email_config=load_alert_config(cfg),
        log_level=cfg["servers"]
        .get(key, {})
        .get("log_level", cfg.get("log_level", 20)),
    )


_load_backend_config()

# Imported at module scope, not inside the page callable: creating the state
# class is what registers its event handlers, and `--backend-only` never
# evaluates a page callable. No cycle -- app_reflex reaches back only as far as
# `plots`, which knows nothing about this module.
from helao.ui.reflex.composition import build_page as composition_page
from helao.ui.reflex.composition import configure as configure_composition
from helao.ui.reflex.data_browser import BrowserState
from helao.ui.reflex.data_browser import build_page as browser_page
from helao.ui.reflex.operator import (
    OperatorLibState,
    OperatorPlanState,
    OperatorPlateState,
    OperatorQueueState,
    OperatorSpecState,
    prewarm_libraries as prewarm_operator_libraries,
)
from helao.ui.reflex.operator import build_page as operator_page
from helao.ui.reflex.uvvis import UvvisState
from helao.ui.reflex.uvvis import build_page as uvvis_page
from helao.ui.reflex.xafs import XafsState
from helao.ui.reflex.xafs import build_page as xafs_page
from helao.ui.reflex.xrds import XrdsState
from helao.ui.reflex.xrds import build_page as xrds_page
from helao.ui.reflex.operator import configure as configure_operator
from helao.ui.shared.palette import (
    reflex_theme_css,
    reflex_font_css,
    reflex_gridjs_header_css,
    reflex_page_class,
    REFLEX_ERROR_TEXT_CLASS,
)
from helao.ui.shared.discovery import resolve_panel_module
from helao.ui.reflex.ingest import (
    VIS_KEY_TO_WS_PATH,
    IngestRegistry,
    set_registry,
)
from helao.ui.reflex import plots
from helao.ui.reflex.control import (
    ControlState,
    configure_control,
    control_page,
)
from helao.ui.reflex.retire import RetireState, configure_retire, retire_page
from helao.ui.reflex.sync_quarantine import (
    QuarantineState,
    configure_quarantine,
    sync_quarantine_page,
)
from helao.ui.reflex.logs import LogsState, configure_logs, logs_page
from helao.ui.reflex.versions import VersionsState, configure_versions, versions_page
from helao.ui.reflex.runners import RunnersState, configure_runners, runners_page
from helao.ui.reflex.group import (
    GroupState,
    configure_group,
    group_page,
    start_feed,
    stop_feed,
)
from helao.ui.reflex.state import make_panel_state
from helao.ui.reflex.xy_component import make_buffer_router
from helao.ui.reflex.runner_registry import REGISTRY as RUNNERS, make_runner_router

LOGGER = logging.LOGGER or logging.make_logger(__file__)

#: Routes always registered so the navigation shell is complete even when a
#: page has no content yet.
SHELL_ROUTES = (
    "/",
    "/live",
    "/action",
    "/operator",
    "/group",
    "/runners",
    "/browser",
    "/control",
    "/composition",
    "/uvvis",
    "/xafs",
    "/xrds",
    "/retire",
    "/quarantine",
    "/logs",
    "/versions",
)

#: Page name -> the config key whose panels belong on it.
PAGE_TO_VIS_KEY = {"live": "live_vis", "action": "action_vis"}

#: Routes that read the metadata API or S3 and so need ``HELAO_CREDENTIALS``.
#: Without it they are hidden from the navigation and render a note instead.
CREDENTIAL_ROUTES = ("/composition", "/uvvis", "/xafs", "/xrds", "/retire")

CREDENTIALS_NOTE = (
    "This page needs metadata-API and S3 credentials. Set HELAO_CREDENTIALS "
    "to a readable credentials file on the machine running this UI, then "
    "restart it."
)


def credentials_available() -> bool:
    """Whether ``HELAO_CREDENTIALS`` names an existing file in this process."""
    path = os.environ.get("HELAO_CREDENTIALS", "")
    return bool(path) and os.path.isfile(path)


class CredentialsState(rx.State):
    """Carries :func:`credentials_available` to the browser.

    Decided in the backend at runtime, not when the bundle is built: the
    bundle stamp does not cover environment variables, so a link removed at
    build time would stay removed after credentials are added. The exported
    bundle carries the build machine's value only until the page hydrates.
    """

    @rx.var
    def has_credentials(self) -> bool:
        """Whether the credential-gated pages are usable."""
        return credentials_available()


@dataclass(frozen=True)
class PanelTarget:
    """One panel to render: a module bound to a server and a WebSocket path.

    Attributes:
        server_key: Action server the panel reads.
        module_name: Panel module short name.
        ws_path: ``ws_live`` or ``ws_data``.
        vis_key: The config key that produced this target.
    """

    server_key: str
    module_name: str
    ws_path: str
    vis_key: str


def as_list(value) -> list:
    """Coerce a config value to a list, tolerating a bare scalar.

    YAML makes ``pages: live`` and ``pages: [live]`` easy to confuse, and the
    former silently degrades: ``set("live")`` is ``{"l","i","v","e"}``, so every
    requested page vanishes with no error. Same hazard for ``limit_vis``, where
    membership degrades to a substring test.
    """
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


def as_dict(value, *, what: str) -> dict:
    """Return ``value`` when it is a mapping, otherwise ``{}`` with a warning.

    ``build_app`` runs at import time, so an unguarded ``.get`` on a malformed
    block takes down the module — and with it the Reflex CLI entrypoint.
    """
    if isinstance(value, dict):
        return value
    if value is not None:
        LOGGER.warning(f"{what} is not a mapping ({type(value).__name__}); ignoring")
    return {}


def declared_ws_path(module_name: str, key_default: str) -> str:
    """The socket a panel module reads, falling back to the config key's.

    ``live_vis`` normally implies ``ws_live``, but the key says which *page* a
    panel belongs on and the module says which *socket* it reads -- and those
    genuinely differ: a potentiostat panel can belong on the live page while
    reading per-action packets. Deriving the socket from the key alone
    subscribes the ingest to one path while the panel waits on another, and
    the panel then reports no ingest for a path nothing is feeding.

    Unresolvable modules keep the key's default: discovery must not break on a
    module that cannot be imported, and :func:`_render_panel` already renders
    that case as an error card.
    """
    try:
        module = resolve_panel_module(module_name)
    except Exception:
        return key_default
    declared = getattr(module, "WS_PATH", None)
    if isinstance(declared, str) and declared in VIS_KEY_TO_WS_PATH.values():
        return declared
    return key_default


def panel_targets(world_cfg: dict, limit_vis=None) -> list:
    """Discover every panel declared by the config's action servers.

    Args:
        world_cfg: The loaded HELAO world config.
        limit_vis: Optional allow-list of server keys, mirroring the Bokeh
            visualizers' ``limit_vis`` server param.

    Returns:
        list: :class:`PanelTarget` entries, config order preserved.
    """
    targets = []
    allowed = as_list(limit_vis)
    for server_key, server_cfg in (world_cfg.get("servers") or {}).items():
        if not isinstance(server_cfg, dict):
            continue
        if allowed and server_key not in allowed:
            continue
        for vis_key, ws_path in VIS_KEY_TO_WS_PATH.items():
            module_names = server_cfg.get(vis_key)
            if not module_names:
                continue
            for module_name in as_list(module_names):
                targets.append(
                    PanelTarget(
                        server_key,
                        module_name,
                        declared_ws_path(module_name, ws_path),
                        vis_key,
                    )
                )
    return targets


def route_map(world_cfg: dict, pages, limit_vis=None) -> dict:
    """Group panel targets into routes.

    Every entry of :data:`SHELL_ROUTES` is present in the result, with an empty
    list where a page was not requested or has no panels — a requested-but-empty
    page still renders and says so, rather than 404ing.

    **``pages`` does not decide which pages exist**, despite the name. It is
    read only through :data:`PAGE_TO_VIS_KEY`, so all it selects is which
    *panels* mount on ``/live`` and ``/action``; every route is registered
    unconditionally by ``build_app``, and ``/operator``, ``/browser`` and
    ``/control`` have never consulted it at all. A page is made empty by
    config, never absent. What opts a station into the control page is a
    server declaring ``control_vis``.

    Args:
        world_cfg: The loaded HELAO world config.
        pages: Page names from the Reflex server's ``params.pages``.
        limit_vis: Optional allow-list of server keys.

    Returns:
        dict: ``{route_path: [PanelTarget, ...]}``.
    """
    wanted = set(as_list(pages))
    all_targets = panel_targets(world_cfg, limit_vis=limit_vis)
    routes = {path: [] for path in SHELL_ROUTES}
    for page, vis_key in PAGE_TO_VIS_KEY.items():
        if page not in wanted:
            continue
        routes[f"/{page}"] = [t for t in all_targets if t.vis_key == vis_key]
    return routes


_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}  # same set as helao.hub.registry


def server_links(world_cfg: dict) -> tuple[list, list]:
    """Links for the route index: the group's Bokeh apps and Swagger UIs.

    Each is a list of ``(server_key, url)`` in config order. A Bokeh server is
    served at ``/<bokeh module>``; a FastAPI server's Swagger UI at ``/docs``.
    URLs come from :func:`http_url`, so they are https under ``tls:``. An entry
    without ``host``/``port`` is skipped. A hub bundle (served under a frontend
    path) links each non-loopback Bokeh server by its hub proxy path and has no
    Swagger links: the proxy never serves ``fast:`` servers.
    """
    bokeh, swagger = [], []
    hub = os.environ.get("HELAO_REFLEX_FRONTEND_PATH")
    # Absolute on the hub origin (``tls.hub_proxy``): rx.link routes a bare
    # ``/path`` through React Router, which prepends this bundle's base path.
    hp = urlsplit(((world_cfg.get("tls") or {}).get("hub_proxy")) or "")
    hub_origin = f"{hp.scheme}://{hp.netloc}" if hp.netloc else ""
    for key, cfg in (world_cfg.get("servers") or {}).items():
        if not isinstance(cfg, dict) or not cfg.get("host") or not cfg.get("port"):
            continue
        host, port = str(cfg["host"]), int(cfg["port"])
        if hub:
            if cfg.get("bokeh") and host not in _LOOPBACK_HOSTS:
                path = f"{hub.rsplit('/', 1)[0]}/{key}/{cfg['bokeh']}"
                bokeh.append((key, hub_origin + path))
            continue
        if cfg.get("bokeh"):
            bokeh.append((key, http_url(host, port, f"/{cfg['bokeh']}")))
        if cfg.get("fast"):
            swagger.append((key, http_url(host, port, "/docs")))
    return bokeh, swagger


def _error_card(title: str, detail: str):
    """Render a visible failure instead of a blank slot."""
    return rx.card(
        rx.vstack(
            rx.heading(title, size="2", class_name=REFLEX_ERROR_TEXT_CLASS),
            rx.text(detail, size="1"),
            align="start",
            spacing="2",
        ),
        width="100%",
    )


def _render_panel(target: PanelTarget):
    """Build one panel, degrading to an error card if its module misbehaves.

    A broken panel module must not take down the whole page, so import and
    build failures are caught here and rendered in place.
    """
    try:
        module = resolve_panel_module(target.module_name)
    except ModuleNotFoundError as exc:
        LOGGER.warning(f"reflex panel module missing: {exc}")
        return _error_card(f"{target.server_key}: panel module not found", str(exc))
    except Exception as exc:
        # A module that exists but raises while importing -- a bad transitive
        # import, a NameError, any bug in a deployment's panel. Catching only
        # ModuleNotFoundError here would let that escape and take down the
        # whole page, defeating the isolation this function exists for.
        LOGGER.exception(f"reflex panel module failed to import: {exc}")
        return _error_card(
            f"{target.server_key}: panel module failed to import",
            f"{type(exc).__name__}: {exc}",
        )
    try:
        state_cls = make_panel_state(
            target.module_name,
            target.server_key,
            module.STATE_BASE,
            module.WS_PATH,
        )
        # The tick is added here, not by the panel module: it must exist in
        # the tree so it stops when the tab closes, and adding it here means
        # panel modules -- including ones in deployments outside this repo --
        # need no change to stop leaking a render loop per abandoned tab.
        return rx.fragment(
            module.build(target.server_key, state_cls),
            rx.moment(
                interval=state_cls.tick_ms,
                on_change=state_cls.render_tick,
                display="none",
            ),
        )
    except Exception as exc:
        # .exception, not .warning: without the traceback a real bug in an
        # otherwise-working panel is far harder to place.
        LOGGER.exception(f"reflex panel build failed for {target.server_key}: {exc}")
        return _error_card(
            f"{target.server_key}: panel failed to build",
            f"{type(exc).__name__}: {exc}",
        )


def _menu_item(text: str, href: str):
    """One navigation entry inside a dropdown group."""
    return rx.menu.item(_icon_label(NAV_ICONS[text], text), on_click=rx.redirect(href))


def _icon_label(icon: str, text: str):
    """A Lucide icon beside its label, so nav entries read at a glance.

    Size 2 matches the Data/Admin menu buttons (a size-2 Radix button sets
    font-size-2); a bare ``rx.text`` in a link would render at size 3.
    """
    return rx.hstack(
        rx.icon(icon, size=16), rx.text(text, size="2"), spacing="1", align="center"
    )


def _nav_menu(label: str, items: tuple, gated: tuple):
    """A navigation button that drops down its pages.

    ``items`` are always shown; ``gated`` only when credentials are available
    (see :data:`CREDENTIAL_ROUTES`). Each is a ``(text, href)`` pair.
    """
    return rx.menu.root(
        rx.menu.trigger(
            rx.button(
                _icon_label(NAV_ICONS[label], label),
                rx.icon("chevron-down", size=14),
                variant="ghost",
            )
        ),
        rx.menu.content(
            *[_menu_item(text, href) for text, href in items],
            rx.cond(
                CredentialsState.has_credentials,
                rx.fragment(*[_menu_item(text, href) for text, href in gated]),
            ),
        ),
    )


#: Dropdown groups in the nav: ``(label, always shown, credential-gated)``.
#: The gated entries together must be exactly :data:`CREDENTIAL_ROUTES`.
NAV_MENUS = (
    (
        "Data",
        (("Browser", "/browser"),),
        (
            ("Composition", "/composition"),
            ("UV-Vis", "/uvvis"),
            ("XAFS", "/xafs"),
            ("XRD", "/xrds"),
        ),
    ),
    (
        "Admin",
        (
            ("Control", "/control"),
            ("Runners", "/runners"),
            ("Quarantine", "/quarantine"),
            ("Logs", "/logs"),
            ("Versions", "/versions"),
        ),
        (("Retire", "/retire"),),
    ),
)


#: Top-level nav links, in display order: ``(text, href)``.
NAV_LINKS = (
    ("Routes", "/"),
    ("Group", "/group"),
    ("Operator", "/operator"),
    ("Action", "/action"),
    ("Live", "/live"),
)

#: Lucide icon per nav entry (top-level and menu items), keyed by its label.
NAV_ICONS = {
    "Routes": "house",
    "Group": "network",
    "Runners": "play",
    "Operator": "list-checks",
    "Action": "zap",
    "Live": "activity",
    "Data": "database",
    "Browser": "folder-open",
    "Composition": "flask-conical",
    "UV-Vis": "sun",
    "XAFS": "atom",
    "XRD": "gem",
    "Admin": "settings",
    "Control": "sliders-horizontal",
    "Quarantine": "shield-alert",
    "Logs": "scroll-text",
    "Versions": "git-commit-horizontal",
    "Retire": "archive",
}


# Config prefix (e.g. "eche10"), set by build_app; tells hub proxy tiles apart.
_CONFIG_PREFIX = ""


def config_prefix(world_cfg: dict) -> str:
    """Return the config file's stem, or "" when the config has no loaded path."""
    return pathlib.Path(world_cfg.get("loaded_config_path") or "").stem


def _tab_title(name: str = "") -> str:
    """Browser tab title: "HELAO [eche10] operator"."""
    tag = f" [{_CONFIG_PREFIX}]" if _CONFIG_PREFIX else ""
    return f"HELAO{tag} {name}".rstrip()


#: Logo height in the nav: below the 32px nav buttons, so the bar keeps its height.
NAV_LOGO_HEIGHT = "24px"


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


def _nav(title: str = ""):
    """Render the shared navigation bar, with the page *title* after the brand."""
    brand = (
        f"HELAO dashboard [{_CONFIG_PREFIX}]" if _CONFIG_PREFIX else "HELAO dashboard"
    )
    heading = f"{brand} - {title}" if title else brand
    return rx.hstack(
        rx.hstack(
            rx.color_mode_cond(
                light=rx.image(
                    src=icon_href(NAV_LOGO_LIGHT), height=NAV_LOGO_HEIGHT, alt="HELAO"
                ),
                dark=rx.image(
                    src=icon_href(NAV_LOGO_DARK), height=NAV_LOGO_HEIGHT, alt="HELAO"
                ),
            ),
            rx.heading(heading, size="4"),
            align="center",
            spacing="2",
        ),
        rx.spacer(),
        *[
            rx.link(_icon_label(NAV_ICONS[text], text), href=href)
            for text, href in NAV_LINKS
        ],
        *[_nav_menu(label, items, gated) for label, items, gated in NAV_MENUS],
        _color_mode_toggle(),
        width="100%",
        padding="0.75em 1em 0",
        align="center",
        spacing="4",
    )


def _page(title: str, body, route: str):
    """Wrap page content in the shared shell, tinted for *route*.

    The tint is the functional-section signal: each route carries its own canvas
    so a glance tells you which page you are on. It goes on this outermost
    ``vstack`` rather than on ``html``/``body`` because Reflex's ``App.style``
    cannot reach ``<html>`` (see :func:`build_app`), and it carries
    ``min-h-screen`` so a short page does not read as two colours.

    Args:
        title: Page title, shown in the nav bar after "HELAO dashboard - ".
        body: Page content.
        route: The route being rendered, a key of ``REFLEX_PAGE_TINTS``.
    """
    if route in CREDENTIAL_ROUTES:
        body = rx.cond(
            CredentialsState.has_credentials,
            body,
            rx.text(CREDENTIALS_NOTE, padding_x="1em"),
        )
    return rx.vstack(
        _nav(title),
        rx.divider(),
        body,
        width="100%",
        spacing="3",
        padding_bottom="2em",
        class_name=reflex_page_class(route),
    )


def _panel_page(title: str, targets: list, empty_note: str, route: str):
    """Render a page of panels, or an explanatory note when there are none."""
    if not targets:
        return _page(title, rx.text(empty_note, padding_x="1em"), route)
    return _page(
        title,
        rx.vstack(
            *[_render_panel(t) for t in targets],
            width="100%",
            spacing="4",
            padding_x="1em",
        ),
        route,
    )


def _section(summary: str, rows: list, open: bool = False):
    """A ``<details>`` section; its open state stays in the browser."""
    return rx.el.details(
        rx.el.summary(summary, style={"cursor": "pointer"}),
        rx.vstack(
            *rows,
            align="start",
            spacing="1",
            padding_left="1.5em",
            padding_top="0.5em",
        ),
        open=open,
    )


def _link_section(title: str, links: list, open: bool = False):
    """A section of external links, ``(label, url)`` each, opening in a new tab."""
    rows = [
        rx.hstack(
            rx.text(key, size="2", width="12em"),
            rx.link(url, href=url, is_external=True, size="2"),
            spacing="3",
        )
        for key, url in links
    ]
    return _section(f"{title} ({len(links)})", rows, open)


def _index_page(routes: dict, links: tuple[list, list] = ([], [])):
    """Render the index: Bokeh servers (open), Swagger UI, Reflex routes (open)."""

    def _entry(path, targets):
        row = rx.hstack(
            rx.link(path, href=path, size="2"),
            rx.text(f"{len(targets)} panel(s)", size="1"),
            spacing="3",
        )
        if path in CREDENTIAL_ROUTES:
            return rx.cond(CredentialsState.has_credentials, row)
        return row

    entries = [_entry(path, t) for path, t in routes.items() if path != "/"]
    return _page(
        "Routes",
        rx.vstack(
            _link_section("Bokeh servers", links[0], open=True),
            _link_section("Swagger UI", links[1]),
            # no count: credential-gated routes are hidden at runtime
            _section("Reflex routes", entries, open=True),
            align="start",
            spacing="2",
            padding_x="1em",
        ),
        "/",
    )


def _ensure_panel_states(routes: dict) -> None:
    """Mint every panel's state class at build time.

    ``add_page`` takes a *callable*, which Reflex evaluates only when it
    compiles the frontend. ``reflex run --backend-only`` never compiles, so a
    state class created inside that callable is never created in the serving
    process at all. Reflex registers a state's event handlers when the class is
    created, and the browser runs a bundle built by a separate ``reflex export``
    process where the pages *were* compiled -- so it calls handlers the backend
    has never heard of, and every panel sits at "connecting" forever::

        KeyError: No registered handler found for event:
        ...wssim_panel_sim__state.render_loop

    Minting the classes here, before any page is added, keeps the two processes
    in agreement; :func:`_render_panel` then reuses the cached classes.

    Import and build failures stay silent beyond a log line: ``_render_panel``
    is what turns them into a visible error card, and it runs per panel.

    Args:
        routes: The mapping from :func:`route_map`.
    """
    for targets in routes.values():
        for target in targets:
            try:
                module = resolve_panel_module(target.module_name)
                make_panel_state(
                    target.module_name,
                    target.server_key,
                    module.STATE_BASE,
                    module.WS_PATH,
                )
            except Exception as exc:
                LOGGER.warning(
                    f"reflex panel state not created for {target.server_key} "
                    f"({target.module_name}): {type(exc).__name__}: {exc}"
                )


def build_app(world_cfg: dict, server_key: str):
    """Build the Reflex app for one orchestration group.

    Args:
        world_cfg: The loaded HELAO world config.
        server_key: Config key of the Reflex server entry.

    Returns:
        rx.App: The configured app, with ingest registered on its lifespan.
    """
    server_cfg = as_dict(
        (world_cfg.get("servers") or {}).get(server_key), what=f"server '{server_key}'"
    )
    params = as_dict(server_cfg.get("params"), what=f"server '{server_key}' params")
    pages = as_list(params.get("pages")) or ["live", "action"]
    limit_vis = as_list(params.get("limit_vis"))
    routes = route_map(world_cfg, pages, limit_vis=limit_vis)
    global _CONFIG_PREFIX
    _CONFIG_PREFIX = config_prefix(world_cfg)

    registry = IngestRegistry(world_cfg)
    set_registry(registry)

    # Before add_page: the page callables are lazy, and the backend-only
    # process never runs them.
    _ensure_panel_states(routes)
    # Same reason, for the browser: Reflex registers a state's event handlers
    # when the class is created, and a class first touched inside add_page's
    # callable is never created in a `--backend-only` process -- leaving every
    # control on the page silently doing nothing. Importing at module scope is
    # what creates it; this reference is what keeps that import from looking
    # unused and being removed.
    assert BrowserState is not None
    # Same for the operator's four states.
    assert None not in (
        OperatorQueueState,
        OperatorLibState,
        OperatorPlanState,
        OperatorPlateState,
        OperatorSpecState,
    )
    # Same for the control page's single state, and the UV-Vis page's.
    assert ControlState is not None
    assert UvvisState is not None
    assert XafsState is not None
    assert XrdsState is not None
    assert RetireState is not None
    assert QuarantineState is not None
    assert LogsState is not None
    assert VersionsState is not None
    # And the /group page's state: created at import, before add_page.
    assert GroupState is not None
    assert RunnersState is not None
    # The operator's backend is built per session from this config; without
    # this the page renders but can never reach an orchestrator.
    configure_operator(world_cfg, server_key)
    # And the control page's targets, which are enumerated from the config the
    # same way -- the export process has no orchestration group to read.
    configure_control(world_cfg, server_key)
    # And the composition page's plate-metadata API target, same reasoning.
    configure_composition(world_cfg, server_key)
    # And the retire page, which is off unless this server opts in.
    configure_retire(world_cfg, server_key)
    # And the sync-quarantine page, off unless this server opts in.
    configure_quarantine(world_cfg, server_key)
    configure_logs(world_cfg, server_key)
    configure_versions(world_cfg)
    configure_group(world_cfg)
    configure_runners(world_cfg, world_cfg.get("helao_repo_root", ""))

    # The buffer route carries bulk column data out-of-band, so megabyte float
    # arrays never traverse Reflex's JSON state channel. `api_transformer` is
    # the public seam for this: Reflex 0.9.7 exposes no `app.api` before build
    # and `_api` is private.
    backend = FastAPI()
    backend.include_router(make_buffer_router(plots.STORE))
    backend.include_router(make_runner_router(RUNNERS))

    # `App.style={":root": ...}` does *not* reach `<html>`: Reflex merges
    # `App.style` per-component (`_get_component_style` matches only on
    # component type), so an unmatched string key like ":root" falls through
    # to the generic nested-selector path and Emotion serializes it as a
    # *descendant* rule -- `.css-XXXX *:root{...}` -- scoped under whichever
    # wrapper component happened to carry it. `:root` only ever matches
    # `<html>`, and `<html>` is never a descendant of anything in the page
    # body, so the rule can never match and the properties never apply
    # anywhere (confirmed empty via `getComputedStyle` on every element).
    # A real `<style>` tag in `<head>` is a genuine top-level rule instead.
    # `reflex_theme_css()` carries `--chart-*`/`--helao-*` in a `:root` and a
    # `.dark` block, so DOM colours set inline follow the colour mode.
    #
    # The gridjs header rule rides the same seam. It cannot be a Tailwind
    # utility: `rx.data_table` does not forward `class_name` to the grid, and
    # gridjs's own `th.gridjs-th` is unlayered CSS, which outranks anything in
    # `@layer utilities`. See `palette.reflex_gridjs_header_css`.
    # The font CSS is first, and it has to be: it opens with two `@import`
    # lines, and an `@import` is only valid ahead of every style rule in its own
    # stylesheet. Each `rx.el.style` is a separate stylesheet, so the ordering
    # that matters is *within* `reflex_font_css()` -- but keeping it first here
    # too means a later edit that merges these blocks cannot silently drop both
    # webfonts. Nothing else about it is order-dependent: its selectors are
    # specificity-qualified precisely because `head_components` does not control
    # where it lands relative to the bundled Radix and Tailwind stylesheets.
    application = rx.App(
        api_transformer=backend,
        head_components=[
            rx.el.link(rel="icon", type="image/svg+xml", href=favicon_href()),
            rx.el.style(reflex_font_css()),
            rx.el.style(reflex_theme_css()),
            rx.el.style(reflex_gridjs_header_css()),
        ],
    )

    links = server_links(world_cfg)
    application.add_page(
        lambda: _index_page(routes, links), route="/", title=_tab_title()
    )
    application.add_page(
        lambda: _panel_page(
            "Live visualizers",
            routes["/live"],
            "No server in this config declares a `live_vis` panel.",
            "/live",
        ),
        route="/live",
        title=_tab_title("live"),
    )
    application.add_page(
        lambda: _panel_page(
            "Action visualizers",
            routes["/action"],
            "No server in this config declares an `action_vis` panel.",
            "/action",
        ),
        route="/action",
        title=_tab_title("action"),
    )
    application.add_page(
        lambda: _page("Operator", operator_page(), "/operator"),
        route="/operator",
        title=_tab_title("operator"),
    )
    application.add_page(
        lambda: _page("Server group", group_page(), "/group"),
        route="/group",
        title=_tab_title("group"),
    )
    application.add_page(
        lambda: _page("Runners", runners_page(), "/runners"),
        route="/runners",
        title=_tab_title("runners"),
    )
    application.add_page(
        lambda: _page("Data browser", browser_page(), "/browser"),
        route="/browser",
        title=_tab_title("browser"),
    )
    application.add_page(
        lambda: _page("Engineering controls", control_page(), "/control"),
        route="/control",
        title=_tab_title("control"),
    )
    application.add_page(
        lambda: _page("Composition", composition_page(), "/composition"),
        route="/composition",
        title=_tab_title("composition"),
    )
    application.add_page(
        lambda: _page("UV-Vis", uvvis_page(), "/uvvis"),
        route="/uvvis",
        title=_tab_title("UV-Vis"),
    )
    application.add_page(
        lambda: _page("XAFS", xafs_page(), "/xafs"),
        route="/xafs",
        title=_tab_title("XAFS"),
    )
    application.add_page(
        lambda: _page("XRD", xrds_page(), "/xrds"),
        route="/xrds",
        title=_tab_title("XRD"),
    )
    application.add_page(
        lambda: _page("Retire sequence", retire_page(), "/retire"),
        route="/retire",
        title=_tab_title("retire"),
    )
    application.add_page(
        lambda: _page("Sync quarantine", sync_quarantine_page(), "/quarantine"),
        route="/quarantine",
        title=_tab_title("quarantine"),
    )
    application.add_page(
        lambda: _page("Logs", logs_page(), "/logs"),
        route="/logs",
        title=_tab_title("logs"),
    )
    application.add_page(
        lambda: _page("Versions", versions_page(), "/versions"),
        route="/versions",
        title="HELAO versions",
    )

    @contextlib.asynccontextmanager
    async def _ingest_lifespan():
        """Own the ingest registry for the app's lifetime.

        An asynccontextmanager, not a plain coroutine: Reflex tracks the former
        through an ``AsyncExitStack`` and awaits its teardown, while a plain
        coroutine is only ``create_task``-ed and cancelled. Since
        ``registry.start()`` returns immediately after spawning the drain tasks,
        a plain coroutine would leave nothing to cancel and every ``WsIngest``
        loop would outlive the app.
        """
        # A closed browser tab resets its socket; on Windows that prints a
        # harmless traceback per connection (see quiet_connection_reset).
        quiet_connection_reset(asyncio.get_running_loop())
        registry.start()
        start_feed()
        # Off the loop (off-loop IO spec 9): the first /operator session would
        # otherwise import every library inside its backend build.
        warm = asyncio.create_task(prewarm_operator_libraries())
        LOGGER.info(f"reflex ingest started for targets: {registry.targets()}")
        try:
            yield
        finally:
            warm.cancel()
            try:
                await stop_feed()
            finally:
                await registry.stop()
            LOGGER.info("reflex ingest stopped")

    application.register_lifespan_task(_ingest_lifespan)
    return application


def _build_from_global_config():
    """Build the app from the config ``_load_backend_config`` or a launcher installed."""
    cfg = config_loader.CONFIG
    if not cfg:
        LOGGER.warning(
            "no HELAO config available (HELAO_REFLEX_CONFIG unset and none "
            "installed); building an empty app with no routes"
        )
        return rx.App()

    key = os.environ.get("HELAO_REFLEX_SERVER_KEY", "")
    if not key:
        for candidate, entry in (cfg.get("servers") or {}).items():
            if isinstance(entry, dict) and entry.get("reflex"):
                key = candidate
                break
    return build_app(cfg, key)


#: Module-level app imported by the Reflex CLI entrypoint.
app = _build_from_global_config()
