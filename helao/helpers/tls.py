"""Opt-in TLS: the only module that reads TLS settings.

Spec: docs/superpowers/specs/2026-12-11-tls-encryption-design.md, sections 1-2.

Settings come from the env vars HELAO_TLS_CA / HELAO_TLS_CERT / HELAO_TLS_KEY
(all three or none) or else from the ``tls:`` block of
``config_loader.CONFIG``. With neither, TLS is off and every helper returns
the plaintext answer: ``{}``, ``None``, ``http``/``ws``.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import functools
import ipaddress
import os
import pathlib
import ssl
from dataclasses import dataclass

from helao.helpers import config_loader
from helao.helpers import helao_logging as logging

# Resolved on first use (see _log): importing this module must not log or open a sink.
LOGGER = None


def _log():
    return LOGGER or logging.LOGGER or logging.make_logger(__file__)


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


_EMPTY = "config tls: is present but empty or not a mapping; remove it or set ca, cert and key"


def _from_block(block, root) -> TlsSettings:
    """Resolve a config ``tls:`` block; relative paths join ``root``."""
    if not block:
        raise TlsConfigError(_EMPTY)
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
        # off only when the key is absent: a mis-indented ``tls:`` loads as
        # None and must not silently run plaintext
        settings = _from_block(cfg["tls"], cfg.get("root")) if "tls" in cfg else None
    _CACHE[:] = [settings]
    return settings


def reset_tls_cache() -> None:
    """Forget resolved settings and the contexts built from them."""
    _CACHE.clear()
    _server_context.cache_clear()
    _client_context.cache_clear()


def tls_enabled() -> bool:
    return tls_settings() is not None


def _no_passphrase(key: pathlib.Path):
    """A ``password`` callback that fails, so OpenSSL never prompts on the tty."""

    def fail() -> bytes:
        raise TlsConfigError(f"key {key} is encrypted; helao needs an unencrypted key")

    return fail


def _build(s: TlsSettings, server: bool) -> ssl.SSLContext:
    gone = [str(f) for f in (s.ca, s.cert, s.key) if not f.is_file()]
    if gone:
        raise TlsConfigError(f"TLS file(s) not found: {', '.join(gone)}")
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
        ctx.load_cert_chain(s.cert, s.key, password=_no_passphrase(s.key))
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
    host = str(host)  # host=None renders as "None", as the old f-strings did
    if ":" in host and not host.startswith("["):  # IPv6 literal
        host = f"[{host}]"
    if path and not path.startswith("/"):
        path = "/" + path
    return f"{scheme}://{host}:{port}{path}"


def http_url(host: str, port: int, path: str = "") -> str:
    return _url("https" if tls_enabled() else "http", host, port, path)


def ws_url(host: str, port: int, path: str = "") -> str:
    return _url("wss" if tls_enabled() else "ws", host, port, path)


def _host_key(host: str) -> str:
    """Comparable form of a host: canonical IP text, else a lower-case name."""
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return host.lower()


def expiry_warning(cfg: dict) -> str | None:
    """The message when ``cfg``'s tls cert expires within 30 days, else None.

    Also None when there is no block, the cert is unreadable, or it has
    already expired: check_launch reports those as errors.
    """
    if "tls" not in cfg:
        return None
    from cryptography import x509

    try:
        s = _from_block(cfg["tls"], cfg.get("root"))
        cert = x509.load_pem_x509_certificate(s.cert.read_bytes())
    except (TlsConfigError, OSError, ValueError):
        return None
    expires = cert.not_valid_after_utc
    left = expires - dt.datetime.now(dt.UTC)
    if dt.timedelta(0) < left < dt.timedelta(days=30):
        return f"tls cert {s.cert} expires on {expires:%Y-%m-%d}, within 30 days"
    return None


def check_launch(cfg: dict) -> list[str]:
    """Launch-time checks of ``cfg``'s ``tls:`` block; [] means go ahead.

    Files exist and parse, the key matches the cert, the cert was issued by
    the CA and has serverAuth and clientAuth, it has not expired (a warning is
    logged within 30 days of expiry), and its SANs cover every server host.
    Each message names the file and the problem.
    """
    if "tls" not in cfg:
        return []
    from helao.helpers.reflex_urls import tls_host_problem  # lazy, stdlib-only

    # First, and needing no cert, so no early return below can hide a host problem.
    errors: list[str] = []
    servers = cfg.get("servers")
    if not isinstance(servers, dict):
        servers = {}
    for key_, srv in servers.items():
        if isinstance(srv, dict) and "reflex" in srv and srv.get("host"):
            problem = tls_host_problem(str(srv["host"]))
            if problem:
                errors.append(f"server {key_!r}: {problem}")
    try:
        s = _from_block(cfg["tls"], cfg.get("root"))
    except TlsConfigError as exc:
        return errors + [str(exc)]
    import zmq  # lazy: importing tls.py must stay side-effect free

    if not zmq.has("curve"):
        return errors + [
            "TLS needs libzmq with CURVE; this pyzmq/libzmq build has none"
        ]
    # cryptography only on this path, so a TLS-off import of tls.py stays light
    from cryptography import x509
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import serialization

    from helao.helpers.helao_ca import cert_ekus, cert_sans

    def load(path: pathlib.Path, what: str, parse):
        try:
            return parse(path.read_bytes())
        except FileNotFoundError:
            errors.append(f"tls {what} {path}: file not found")
        except (OSError, ValueError, TypeError) as exc:
            errors.append(f"tls {what} {path}: cannot read or parse ({exc})")
        return None

    ca = load(s.ca, "ca", x509.load_pem_x509_certificate)
    cert = load(s.cert, "cert", x509.load_pem_x509_certificate)
    try:
        key = serialization.load_pem_private_key(s.key.read_bytes(), password=None)
    except FileNotFoundError:
        key = None
        errors.append(f"tls key {s.key}: file not found")
    except TypeError:  # an encrypted key: a server would hang on the passphrase prompt
        key = None
        errors.append(
            f"tls.key {s.key}: key is encrypted; helao needs an unencrypted key"
        )
    except (OSError, ValueError) as exc:
        key = None
        errors.append(f"tls key {s.key}: cannot read or parse ({exc})")
    if cert is None:
        return errors
    spki = (serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if key is not None and key.public_key().public_bytes(
        *spki
    ) != cert.public_key().public_bytes(*spki):
        errors.append(f"tls key {s.key} does not match cert {s.cert}")
    if ca is not None:
        try:
            cert.verify_directly_issued_by(ca)
        except (ValueError, TypeError, InvalidSignature):
            errors.append(f"tls cert {s.cert} was not issued by ca {s.ca}")
    lacking = [e for e in ("serverAuth", "clientAuth") if e not in cert_ekus(cert)]
    if lacking:
        errors.append(
            f"tls cert {s.cert} lacks extended key usage {', '.join(lacking)}"
        )
    expires = cert.not_valid_after_utc
    if expires <= dt.datetime.now(dt.UTC):
        errors.append(f"tls cert {s.cert} expired on {expires:%Y-%m-%d}")
    warning = expiry_warning(cfg)
    if warning:
        _log().warning(warning)
    covered = {_host_key(name) for name in cert_sans(cert)}
    hosts = sorted(
        {
            str(srv["host"])
            for srv in servers.values()
            if isinstance(srv, dict) and srv.get("host")
        }
    )
    gap = [h for h in hosts if _host_key(h) not in covered]
    if gap:
        errors.append(
            f"tls cert {s.cert} SANs {sorted(covered)} do not cover server host(s) {gap}"
        )
    return errors


def startup_banner() -> str | None:
    """The line each server logs once at startup (spec section 1), or None when off.

    ``cryptography`` is imported here, not at module load, as in check_launch.
    """
    settings = tls_settings()
    if settings is None:
        return None
    from cryptography import x509

    ca = x509.load_pem_x509_certificate(settings.ca.read_bytes())
    cert = x509.load_pem_x509_certificate(settings.cert.read_bytes())
    expires = cert.not_valid_after_utc.date().isoformat()
    return (
        f"TLS: mTLS required (CA {ca.subject.rfc4514_string()}, "
        f"cert expires {expires})"
    )


def explain_tls_error(exc: BaseException, host: str, port: int) -> str:
    """One line for an operator: target, original error, trust anchor, client cert."""
    settings = tls_settings()
    if settings is None:
        trusted = "the httpx/websockets default trust store (helao TLS is off)"
        client = "not loaded (no HELAO_TLS_* and no tls: block)"
    else:
        trusted = str(settings.ca)
        client = f"loaded ({settings.cert})"
    return (
        f"TLS failure talking to {host}:{port}: {type(exc).__name__}: {exc}. "
        f"Trusted CA: {trusted}. Client certificate: {client}."
    )


def _has_ssl_cause(outer: BaseException) -> bool:
    """An ssl.SSLError in the chain. EOF / zero-return (the peer hung up) count
    only behind a connect-phase failure: a refused client cert shows up that way,
    but on an established connection (ReadError) it is a mid-stream drop."""
    import httpx

    eof_ok = isinstance(outer, httpx.ConnectError)
    seen: set[int] = set()
    exc: BaseException | None = outer
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, ssl.SSLError) and (
            eof_ok or not isinstance(exc, (ssl.SSLEOFError, ssl.SSLZeroReturnError))
        ):
            return True
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return False


def _same_type(exc: BaseException, message: str) -> BaseException:
    """``exc``'s own type carrying ``message``, so every existing ``except`` matches."""
    try:
        request = exc.request  # type: ignore[attr-defined]  # httpx.RequestError
    except (AttributeError, RuntimeError):  # not httpx / request unset
        request = None
    if request is not None:
        return type(exc)(message, request=request)  # type: ignore[call-arg]
    return type(exc)(message)


@contextlib.contextmanager
def tls_hint(host, port):
    """Re-raise a TLS failure with explain_tls_error's text (spec section 5).

    Only exceptions with an ``ssl.SSLError`` in their cause/context chain are
    touched: they are re-raised as the same type with the hint as the message
    and the original as ``__cause__``. Everything else passes through as is.
    Nothing is swallowed.
    """
    try:
        yield
    except Exception as exc:
        if not _has_ssl_cause(exc):
            raise
        hint = explain_tls_error(exc, host, port)
        try:
            hinted = _same_type(exc, hint)
        except TypeError:  # a constructor that takes no message: keep the original
            exc.add_note(hint)
            raise exc
        raise hinted from exc
