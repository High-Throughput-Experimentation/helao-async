"""Every route the Reflex backend registers is relayed in TLS mode, and no page
route is (spec section 4.3). A new backend route without a relay entry would be
unreachable from a TLS browser, since port + 1 is loopback-only there."""

import pathlib
import re

import pytest
from starlette.routing import Route, WebSocketRoute

import reflex_launcher as rl
from helao.helpers import config_loader

pytestmark = pytest.mark.usefixtures("reflex_registration")


@pytest.fixture
def backend():
    """The FastAPI app ``build_app`` hands Reflex as its ``api_transformer``."""
    saved = config_loader.CONFIG
    cfg, _ = config_loader.read_validated_config("goldenreflex")
    config_loader.install_global_config(cfg)
    from helao.ui.reflex.app import build_app

    yield build_app(cfg, "UI").api_transformer
    config_loader.CONFIG = saved


def _flat_routes(routes, prefix=""):
    """``(full path, route)`` pairs. FastAPI 0.16x nests ``include_router`` in an
    ``_IncludedRouter`` (``original_router`` + ``include_context.prefix``)
    instead of copying the routes up, so ``app.routes`` alone is empty of them."""
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from _flat_routes(
                inner.routes, prefix + (route.include_context.prefix or "")
            )
        else:
            yield prefix + getattr(route, "path", ""), route


def test_every_helao_backend_route_is_relayed_in_tls_mode(backend):
    routes = rl.relay_routes(True)
    # FastAPI's generated docs are not part of the UI; in TLS mode they stay
    # loopback-only. See the plan's open questions.
    docs = {
        backend.openapi_url,
        backend.docs_url,
        backend.redoc_url,
        backend.swagger_ui_oauth2_redirect_url,
    }
    checked = 0
    for path, route in _flat_routes(backend.routes):
        if isinstance(route, WebSocketRoute):
            methods = {"WEBSOCKET"}
        elif isinstance(route, Route) and path not in docs:
            methods = set(route.methods or {"GET"}) - {"HEAD"}
        else:
            continue
        sample = re.sub(r"\{[^}]+\}", "x", path)
        for method in methods:
            assert rl.relayed(routes, sample, method), (
                f"{method} {path} is registered on the Reflex backend but "
                f"reflex_launcher.relay_routes does not relay it"
            )
        checked += 1
    # buffer, frame, delete, runners_busy: an empty sweep would prove nothing.
    assert checked >= 4


def test_every_reflex_endpoint_is_relayed_in_tls_mode():
    from reflex_base.constants import Endpoint

    rxconfig = pathlib.Path(rl.__file__).parent / rl.APP_DIR / "rxconfig.py"
    # The relay matches the bare endpoint paths; a backend_path would move them.
    assert "backend_path" not in rxconfig.read_text(encoding="utf-8")
    routes = rl.relay_routes(True)
    for endpoint in Endpoint:
        assert rl.relayed(routes, str(endpoint), "GET"), str(endpoint)
    assert rl.relayed(routes, "/_event/", "WEBSOCKET")
    assert rl.relayed(routes, "/_upload/some/file.png", "GET")


def test_no_page_route_is_relayed():
    from helao.ui.reflex.app import SHELL_ROUTES

    routes = rl.relay_routes(True)
    for page in SHELL_ROUTES:
        for path in {page, page.rstrip("/") + "/"}:
            assert not rl.relayed(routes, path, "GET"), path
