"""Who is on the other end of a TLS connection: client-cert CN helpers.

Spec: docs/superpowers/specs/2026-12-16-control-lock-design.md, "Station console vs remote".

Reflex: uvicorn gives the ASGI app no peer cert, so :func:`track_peer_certs` wraps its
protocol classes to remember each connection's cert by peer address, and the
relay (``reflex_launcher``) forwards the CN as ``CLIENT_CN_HEADER`` to the loopback
backend. Bokeh: ``doc.session_context.request.connection.stream.socket.getpeercert()``.
"""

from __future__ import annotations

CLIENT_CN_HEADER = "x-helao-client-cn"

#: Fixed CN of the hub proxy's client cert (specs/2026-12-15-jupyterhub-helao-proxy-design.md).
HUB_CN = "hte-note-01-proxy"

#: (host, port) of a live TLS connection -> its ``getpeercert()`` dict.
PEER_CERTS: dict = {}


def peer_cn_from_cert(cert: dict | None) -> str | None:
    """Subject commonName of an ``ssl.getpeercert()`` dict, or None."""
    for rdn in (cert or {}).get("subject", ()):
        for key, value in rdn:
            if key == "commonName":
                return value
    return None


def peer_cn(scope: dict) -> str | None:
    """CN of the client cert behind an ASGI scope served by :func:`track_peer_certs`."""
    client = scope.get("client")
    return peer_cn_from_cert(PEER_CERTS.get(tuple(client[:2]))) if client else None


def track_peer_certs(protocol):
    """Subclass a uvicorn protocol class so ``PEER_CERTS`` follows its connections."""

    class Tracked(protocol):
        _peer_key = None
        _cert = None

        def connection_made(self, transport):
            ssl_object = transport.get_extra_info("ssl_object")
            peer = transport.get_extra_info("peername")
            if ssl_object is not None and peer:
                self._peer_key = tuple(peer[:2])
                self._cert = PEER_CERTS[self._peer_key] = ssl_object.getpeercert()
            super().connection_made(transport)

        def connection_lost(self, exc):
            # Only our own entry: a newer connection may reuse this peername.
            if self._cert is not None and PEER_CERTS.get(self._peer_key) is self._cert:
                del PEER_CERTS[self._peer_key]
            super().connection_lost(exc)

    return Tracked


def is_station_console(cn: str | None, station_host: str) -> bool:
    """True when ``cn`` is this station's console cert, ``<station-host>-console``."""
    return cn is not None and cn.lower() == f"{station_host}-console".lower()


def holder_label(cn: str | None, station_host: str, hub_cn: str | None) -> str:
    """Display label for whoever holds control."""
    if is_station_console(cn, station_host):
        return "station console"
    if cn is None:
        return "remote"
    if hub_cn is not None and cn.lower() == hub_cn.lower():
        return "remote (hub)"
    return f"remote ({cn})"
