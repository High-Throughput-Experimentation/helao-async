"""Opt-in TLS: the only module that reads TLS settings.

Spec: docs/superpowers/specs/2026-12-11-tls-encryption-design.md, sections 1-2.

Settings come from the env vars HELAO_TLS_CA / HELAO_TLS_CERT / HELAO_TLS_KEY
(all three or none) or else from the ``tls:`` block of
``config_loader.CONFIG``. With neither, TLS is off and every helper returns
the plaintext answer: ``{}``, ``None``, ``http``/``ws``.
"""

from __future__ import annotations

import functools
import os
import pathlib
import ssl
from dataclasses import dataclass

from helao.helpers import config_loader

_ENV = {"ca": "HELAO_TLS_CA", "cert": "HELAO_TLS_CERT", "key": "HELAO_TLS_KEY"}

# [] = not resolved yet; [settings or None] = resolved. Mutated in place, never
# rebound, so tls_fixtures.tls_env can swap it per test with monkeypatch.
_CACHE: list = []


class TlsConfigError(RuntimeError):
    """TLS settings are incomplete, or a TLS file is missing or unusable."""


@dataclass(frozen=True)
class TlsSettings:
    ca: pathlib.Path
    cert: pathlib.Path
    key: pathlib.Path


def _from_block(block, root) -> TlsSettings:
    """Resolve a config ``tls:`` block; relative paths join ``root``."""
    if not isinstance(block, dict):
        raise TlsConfigError("config tls: must be a mapping with ca, cert and key")
    missing = [k for k in _ENV if not block.get(k)]
    if missing:
        raise TlsConfigError(
            f"config tls: block is missing key(s) {', '.join(missing)}"
        )
    paths = []
    for k in _ENV:
        path = pathlib.Path(str(block[k])).expanduser()
        if not path.is_absolute():
            if not root:
                raise TlsConfigError(
                    f"config tls.{k} {path} is relative and the config has no root"
                )
            path = pathlib.Path(root) / path
        paths.append(path)
    return TlsSettings(*paths)


def tls_settings() -> TlsSettings | None:
    """Resolved CA, cert and key paths, or None when TLS is off.

    Env vars win over the config. The result is cached until
    :func:`reset_tls_cache`, except while ``CONFIG`` is not installed yet: a
    server that asks before its config is loaded must not be pinned to "off".
    """
    if _CACHE:
        return _CACHE[0]
    env = {k: os.environ.get(var) for k, var in _ENV.items()}
    if any(env.values()):
        missing = [_ENV[k] for k, v in env.items() if not v]
        if missing:
            raise TlsConfigError(
                f"TLS env vars are partly set; missing {', '.join(missing)} "
                "(set all of HELAO_TLS_CA, HELAO_TLS_CERT, HELAO_TLS_KEY, or none)"
            )
        settings = TlsSettings(*(pathlib.Path(str(env[k])) for k in _ENV))
    else:
        cfg = config_loader.CONFIG
        if cfg is None:
            return None
        block = cfg.get("tls")
        # an empty block (``tls:`` or ``tls: {}``) is off, as in check_launch
        settings = _from_block(block, cfg.get("root")) if block else None
    _CACHE[:] = [settings]
    return settings


def reset_tls_cache() -> None:
    """Forget resolved settings and the contexts built from them."""
    _CACHE.clear()
    _server_context.cache_clear()
    _client_context.cache_clear()


def tls_enabled() -> bool:
    return tls_settings() is not None


def _build(s: TlsSettings, server: bool) -> ssl.SSLContext:
    try:
        if server:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.verify_mode = ssl.CERT_REQUIRED
            ctx.load_verify_locations(cafile=s.ca)
        else:
            # the CA is the only trust anchor; hostname check, CERT_REQUIRED
            # and a TLS 1.2 floor are create_default_context defaults
            ctx = ssl.create_default_context(cafile=s.ca)
        ctx.load_cert_chain(s.cert, s.key)
    except OSError as exc:  # ssl.SSLError is an OSError
        raise TlsConfigError(
            f"TLS files unusable (ca {s.ca}, cert {s.cert}, key {s.key}): {exc}"
        ) from exc
    return ctx


@functools.cache
def _server_context(s: TlsSettings) -> ssl.SSLContext:
    return _build(s, server=True)


@functools.cache
def _client_context(s: TlsSettings) -> ssl.SSLContext:
    return _build(s, server=False)


def server_context() -> ssl.SSLContext:
    """Server-side context: TLS 1.2+, client certificate required."""
    s = tls_settings()
    if s is None:
        raise TlsConfigError(
            "server_context() needs TLS on (HELAO_TLS_* env vars or a config tls: block)"
        )
    return _server_context(s)


def client_context() -> ssl.SSLContext | None:
    """Client-side context with this host's cert loaded; None when TLS is off."""
    s = tls_settings()
    return None if s is None else _client_context(s)


def uvicorn_kwargs() -> dict:
    s = tls_settings()
    if s is None:
        return {}
    return {
        "ssl_certfile": str(s.cert),
        "ssl_keyfile": str(s.key),
        "ssl_ca_certs": str(s.ca),
        "ssl_cert_reqs": ssl.CERT_REQUIRED,
    }


def requests_kwargs() -> dict:
    s = tls_settings()
    if s is None:
        return {}
    return {"verify": str(s.ca), "cert": (str(s.cert), str(s.key))}


def _url(scheme: str, host: str, port: int, path: str) -> str:
    if ":" in host and not host.startswith("["):  # IPv6 literal
        host = f"[{host}]"
    if path and not path.startswith("/"):
        path = "/" + path
    return f"{scheme}://{host}:{port}{path}"


def http_url(host: str, port: int, path: str = "") -> str:
    return _url("https" if tls_enabled() else "http", host, port, path)


def ws_url(host: str, port: int, path: str = "") -> str:
    return _url("wss" if tls_enabled() else "ws", host, port, path)
