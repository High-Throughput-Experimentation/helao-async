"""Where each of a Reflex server's two ports is reached from.

A Reflex server serves its static frontend on ``port`` and runs the Reflex
backend on ``port + 1``. With TLS off the browser talks to both, as it always
has. With TLS on (spec ``2026-12-11-tls-encryption-design.md`` section 4) the
backend binds loopback, the frontend is the only TLS origin, and it relays the
backend's routes, so the browser's backend URL *is* the frontend's origin.

``tls`` is always passed in, never looked up here. ``reflex_launcher`` and
``build_reflex_bundle`` decide it with ``helao.helpers.tls.tls_enabled()``,
which is the same rule ``uvicorn_kwargs()`` serves the frontend by. Runners and
``launch.py`` read the config's ``tls:`` key, the same rule as the runner's own
bind (``"tls" in cfg``, key presence, never truthiness).

Stdlib only: ``reflex_bundle`` re-exports two of these and must stay light.
"""

__all__ = [
    "LOOPBACK",
    "SAME_DOMAIN_HOSTS",
    "api_url_for",
    "backend_host",
    "backend_port",
    "deploy_url_for",
    "hub_api_url",
    "hub_frontend_path",
    "validate_hub_proxy",
    "local_backend_url",
    "tls_host_problem",
]

from urllib.parse import urlsplit

LOOPBACK = "127.0.0.1"

#: Hostnames Reflex's browser client treats as "the page's own host". For these
#: it swaps in ``window.location.hostname`` and, on an https page, drops the
#: port, assuming a load balancer on 443, so a TLS frontend on any other port
#: is never reached. Covers ``SAME_DOMAIN_HOSTNAMES`` in
#: ``reflex_base/.templates/web/utils/state.js`` across reflex versions (0.11
#: lists "::", 0.12 lists "[::]"); ``test_reflex_urls.py`` fails when reflex
#: adds a host this does not refuse.
SAME_DOMAIN_HOSTS = ("localhost", "0.0.0.0", "::", "0:0:0:0:0:0:0:0")


def backend_port(port: int) -> int:
    """Return the Reflex backend port for a server whose frontend is on ``port``."""
    return int(port) + 1


def backend_host(host: str, tls: bool) -> str:
    """Return the host the Reflex backend binds: loopback in TLS mode, else ``host``."""
    return LOOPBACK if tls else host


def local_backend_url(host: str, port: int, tls: bool) -> str:
    """Return the base URL a process on the station host uses for the backend.

    Plain HTTP in both modes. In TLS mode the backend listens on loopback only,
    which the spec leaves unencrypted (local users are trusted).
    """
    return f"http://{backend_host(host, tls)}:{backend_port(port)}"


def api_url_for(host: str, port: int, tls: bool = False) -> str:
    """Return the backend URL baked into a bundle (Reflex ``api_url``).

    One definition, used both to build the child environment and to stamp the
    bundle. Two spellings of the same string would make every bundle read as
    stale, or, worse, a genuinely mismatched one read as current. In TLS mode it
    is the frontend's own origin, which relays the backend, so the TLS mode is
    part of the stamp through this field.
    """
    if tls:
        return f"https://{host}:{int(port)}"
    return f"http://{host}:{backend_port(port)}"


def deploy_url_for(host: str, port: int, tls: bool = False) -> str:
    """Return the frontend origin the backend's websocket origin check accepts.

    reflex >= 0.11 prod mode rejects event websockets from any origin but the
    backend's own unless ``REFLEX_DEPLOY_URL`` names the frontend.
    """
    if tls:
        return f"https://{host}:{int(port)}"
    return f"http://{host}:{int(port)}"


def hub_frontend_path(config_prefix: str, server_key: str) -> str:
    """Return the path the JupyterHub proxy serves one Reflex server under."""
    return f"/services/helao/{config_prefix}/{server_key}"


def validate_hub_proxy(hub_proxy: str) -> str:
    """Return ``tls.hub_proxy`` without a trailing ``/``, or raise ``ValueError``.

    It is the full service base URL, ``https://<host>[:port]/services/helao``.
    The path must be exactly that: the bundle's frontend path is fixed at
    ``/services/helao/...``, and a different base path would send the baked API
    URL and the assets to different places.
    """
    raw = str(hub_proxy)
    parts = urlsplit(raw)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.path.rstrip("/") != "/services/helao"
        or parts.query
        or parts.fragment
        or "?" in raw  # urlsplit drops an empty query/fragment
        or "#" in raw
    ):
        raise ValueError(
            f"tls.hub_proxy {hub_proxy!r} must be "
            "https://<host>[:port]/services/helao"
        )
    return f"https://{parts.netloc}/services/helao"


def hub_api_url(hub_proxy: str, config_prefix: str, server_key: str) -> str:
    """Return the backend URL baked into a hub bundle."""
    return f"{validate_hub_proxy(hub_proxy)}/{config_prefix}/{server_key}"


def tls_host_problem(host: str) -> str:
    """Explain why a TLS Reflex server cannot use ``host``, or return ``""``."""
    # Browsers lowercase hostnames, so "Localhost" is the same host; reflex
    # 0.12 matches URL.hostname, which brackets IPv6 ("[::]").
    if host.lower().strip("[]") in SAME_DOMAIN_HOSTS:
        return (
            f"a TLS Reflex server cannot use host {host!r}: Reflex's browser "
            f"client drops the port of an https backend URL on that host and "
            f"connects to 443 instead, so the page would render and never "
            f"connect. Set the server's host to the station's hostname or "
            f"127.0.0.1."
        )
    return ""
