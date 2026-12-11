"""Throwaway PKI for TLS tests (all phases).

Not a test module (no ``test_`` prefix), so ``run_tests.py`` does not sweep it.
Spec: docs/superpowers/specs/2026-12-11-tls-encryption-design.md, section 6.
"""

import pathlib
import socket
import threading

from helao.helpers.helao_ca import init_ca, issue_client, issue_server


def make_pki(tmp_path) -> dict:
    """A CA with a host cert (``server``) and a client cert (``client``), plus a
    client cert from a second, foreign CA. Host SANs: localhost, 127.0.0.1."""
    main = pathlib.Path(tmp_path) / "pki"
    foreign = pathlib.Path(tmp_path) / "foreign_pki"
    init_ca(main)
    init_ca(foreign)
    server_cert, server_key = issue_server(main, "server", [])
    client_cert, client_key = issue_client(main, "client")
    foreign_cert, foreign_key = issue_client(foreign, "client")
    return {
        "dir": main,
        "ca": main / "ca.pem",
        "server_cert": server_cert,
        "server_key": server_key,
        "client_cert": client_cert,
        "client_key": client_key,
        "foreign_client_cert": foreign_cert,
        "foreign_client_key": foreign_key,
    }


def handshake(
    server_ctx, client_ctx, hostname: str = "localhost"
) -> tuple[BaseException | None, BaseException | None]:
    """One TLS ping/pong over a socketpair.

    Returns ``(server_error, client_error)``; both are None on success. Under
    TLS 1.3 the client may finish its handshake before the server rejects the
    client certificate, so a rejection shows up on either side.
    """
    a, b = socket.socketpair()
    a.settimeout(5)
    b.settimeout(5)
    errors: dict[str, BaseException] = {}

    def serve():
        try:
            with server_ctx.wrap_socket(a, server_side=True) as conn:
                if conn.recv(1) != b"x":
                    raise AssertionError("server got no ping")
                conn.sendall(b"y")
        except Exception as exc:  # handed back to the caller
            errors["server"] = exc

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        with client_ctx.wrap_socket(b, server_hostname=hostname) as conn:
            conn.sendall(b"x")
            if conn.recv(1) != b"y":
                raise AssertionError("client got no pong")
    except Exception as exc:
        errors["client"] = exc
    thread.join(5)
    a.close()
    b.close()
    return errors.get("server"), errors.get("client")


def tls_env(monkeypatch, pki) -> None:
    """Turn TLS on for this test through HELAO_TLS_* (the host cert as this
    process's cert) and clear the settings cache.

    The cache list is also swapped for a fresh one through ``monkeypatch``, so
    the original comes back when the test ends and a cached "on" never leaks
    into the next test.
    """
    from helao.helpers import tls

    monkeypatch.setenv("HELAO_TLS_CA", str(pki["ca"]))
    monkeypatch.setenv("HELAO_TLS_CERT", str(pki["server_cert"]))
    monkeypatch.setenv("HELAO_TLS_KEY", str(pki["server_key"]))
    tls.reset_tls_cache()
    monkeypatch.setattr(tls, "_CACHE", [])
