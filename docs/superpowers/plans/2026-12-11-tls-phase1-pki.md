# TLS Phase 1 (PKI, settings, launch checks) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship the opt-in TLS foundation: a `helao_ca` CLI and library for a private lab CA, `helao/helpers/tls.py` (settings, SSL contexts, URL and kwargs helpers, launch checks), the `tls:` config field, a launch abort on a bad `tls:` block, shared test fixtures, and `cryptography` as a declared dependency. No server or client is switched to TLS yet.

**Architecture:** `helao_ca.py` wraps `cryptography`'s x509 API (ECDSA P-256, SHA-256) and writes `ca.pem`/`ca.key`/`<name>.pem`/`<name>.key`/`<name>.p12` into one directory, never overwriting. `tls.py` is the only reader of TLS settings: env vars `HELAO_TLS_*` first, then `config_loader.CONFIG["tls"]`; it builds cached server and client `ssl.SSLContext`s and returns `{}`/`None`/`http`/`ws` when TLS is off. `tls.check_launch(cfg)` validates the config's files, chain, EKUs, expiry and SANs; `launch.py` exits 1 on any error before anything starts. It also strips `HELAO_TLS_*` from its environment first, so servers use only the checked config block, and prints a near-expiry warning in its banner.

**Tech Stack:** Python 3.14, stdlib `ssl`, `cryptography` 51 (`x509`, `ec`, `pkcs12`), pydantic, pytest.

**Spec:** `docs/superpowers/specs/2026-12-11-tls-encryption-design.md` (sections 1, 5, 6 "Unit", 7 dependency line; section 8 phase 1).

**Interface contract (binding for all 5 TLS phases):** `docs/superpowers/specs/2026-12-11-tls-interface-contract.md`. Use its names and signatures exactly; phases 2-5 consume them.

## Global Constraints

- Opt-in: with no `HELAO_TLS_*` env vars and no `tls:` block, every helper returns the plaintext answer (`{}`, `None`, `http`, `ws`) and helao behaves exactly as today.
- `tls.py` must not import `cryptography` at module scope (only inside `check_launch`), so TLS-off imports stay as light as today.
- Env vars `HELAO_TLS_CA`, `HELAO_TLS_CERT`, `HELAO_TLS_KEY`: all three or none. A partial set is a `TlsConfigError` naming the missing variable(s). Env vars take precedence over any config block. They are for off-host clients (scripts, Jupyter kernels).
- Servers take TLS only from the config's `tls:` block, which `check_launch` validates. `launch.py` removes every `HELAO_TLS_*` variable from `os.environ` at the top of `main()`, before anything resolves TLS settings or spawns a child. It logs one INFO line naming the removed variables when there were any. Reason: JupyterHub kernels on a station host share the helao env and keep `HELAO_TLS_*` as clients, but a server must never run on unchecked certificates from the environment.
- The `tls:` block holds paths only (`ca`, `cert`, `key`), never key material. A relative path resolves against the config's `root`.
- Keys: ECDSA P-256 (`ec.SECP256R1()`), signatures SHA-256. CA: 10 years (3650 days). Host and client certs: 2 years (730 days).
- Host (server) certs: EKU serverAuth + clientAuth; `localhost` and `127.0.0.1` SANs always added. Client certs: EKU clientAuth only.
- Certificates must pass Python 3.13+'s `VERIFY_X509_STRICT` (default in `ssl.create_default_context`): CA has critical `BasicConstraints(ca=True)`, critical `KeyUsage(key_cert_sign, crl_sign)` and an SKI; leaves have critical `BasicConstraints(ca=False)`, critical `KeyUsage(digital_signature)`, SKI and AKI.
- Server context: `PROTOCOL_TLS_SERVER`, minimum TLS 1.2, `CERT_REQUIRED`, CA loaded, chain loaded. Client context: `ssl.create_default_context(cafile=ca)` (CA is the only trust anchor), hostname check on, chain loaded.
- Key files and `.p12` are created with mode 0600 (POSIX; the mode assert is skipped on Windows). Nothing in a CA directory is ever overwritten.
- The `.p12` password is prompted with `getpass`, never taken as a CLI argument.
- Any text IO uses explicit `encoding="utf-8"`. Logging uses `LOGGER = logging.make_logger(__file__) if logging.LOGGER is None else logging.LOGGER` with `from helao.helpers import helao_logging as logging`.
- Tests are pytest modules under `helao/core/tests/`, one file per process: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest <file> -q` from the repo root. Tests bind nothing on the LAN and build throwaway CAs in `tmp_path`.
- This repo is a public remote: never name private deployments in tracked files.
- `cryptography` is declared in `pixi.toml` and both `helao_dev_*.yml`; `helao/core/tests/test_env_parity.py` must pass.
- Final step of every task: `.helao-env/.pixi/envs/default/bin/black <changed files>`, then commit only the files the task names (no `git add -A`).
- Out of scope (phases 2-5): any server or client using these helpers, pooled httpx clients, the AST guard, ZMQ CURVE, Reflex, `goldentls`, `docs/tls.md`, the CLAUDE.md section, README Params.

## Review Focus

1. A certificate name with a path separator, a drive colon, `..` or the name `ca` (e.g. `../evil`, `ca`) must be refused with nothing written outside the CA directory and the CA untouched. Test: Task 1 `test_bad_names_are_refused`.
2. A `.p12` request with an empty or mismatched password must leave no half-issued identity (`<name>.pem`/`.key`/`.p12`) behind. Tests: Task 1 `test_empty_p12_password_writes_nothing`, Task 2 `test_cli_p12_mismatch_writes_nothing`.
3. `tls_settings()` called before a server installs `CONFIG` (an import-time call) must not pin TLS off for the life of the process. Test: Task 3 `test_config_installed_after_first_call_is_seen`.
4. A config `host` spelled in a different case than the cert's SAN (Windows hostnames are often upper case) must pass the SAN check; DNS names are case-insensitive. Test: Task 4 `test_host_case_differs_from_san`.
5. A malformed `tls:` block (`tls: true`, or a block missing `key`) must abort the launch with a message naming the problem, not a traceback. Test: Task 4 `test_malformed_block_is_an_error_not_a_crash`.

---

## File map

| File | Responsibility |
|---|---|
| `pixi.toml`, `helao_dev_linux-64.yml`, `helao_dev_win-64.yml`, `pixi.lock` | declare `cryptography` (Task 1) |
| `helao/helpers/helao_ca.py` (new) | CA library (Task 1) and CLI (Task 2) |
| `helao/helpers/tls.py` (new) | settings, contexts, kwargs, URLs (Task 3); `check_launch` (Task 4) |
| `helao/helpers/config_loader.py` | `TlsConfig` model, `HelaoConfig.tls` (Task 3) |
| `launch.py` | `strip_tls_env`, `abort_on_tls_errors`, `print_tls_banner`, their call sites (Task 5) |
| `helao/core/tests/tls_fixtures.py` (new) | `make_pki`, `handshake` (Task 1); `tls_env` (Task 3) |
| `helao/core/tests/test_helao_ca.py` (new) | Tasks 1-2 |
| `helao/core/tests/test_tls.py` (new) | Task 3 |
| `helao/core/tests/test_tls_launch_check.py` (new) | Task 4 |
| `helao/core/tests/test_launch_tls.py` (new) | Task 5 |

---

### Task 1: `cryptography` dependency and the `helao_ca` library

**Files:**
- Modify: `pixi.toml` (`[dependencies]`, after `colorlog`)
- Modify: `helao_dev_linux-64.yml`, `helao_dev_win-64.yml` (after `- colorlog`)
- Modify: `pixi.lock` (re-lock only)
- Create: `helao/helpers/helao_ca.py`
- Create: `helao/core/tests/tls_fixtures.py`
- Test: `helao/core/tests/test_helao_ca.py`, `helao/core/tests/test_env_parity.py` (existing)

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `helao_ca.CA_CERT = "ca.pem"`, `helao_ca.CA_KEY = "ca.key"`
  - `init_ca(dir: pathlib.Path, *, days: int = 3650) -> None`
  - `issue_server(dir: pathlib.Path, name: str, sans: list[str], *, days: int = 730) -> tuple[pathlib.Path, pathlib.Path]` (cert, key)
  - `issue_client(dir: pathlib.Path, name: str, *, days: int = 730, p12_password: bytes | None = None) -> tuple[pathlib.Path, pathlib.Path]`
  - `cert_sans(cert: x509.Certificate) -> list[str]`, `cert_ekus(cert: x509.Certificate) -> list[str]` (names `serverAuth`/`clientAuth`, else dotted OID), `list_certs(dir) -> list[dict]` (keys `name`, `subject`, `sans`, `eku`, `not_after`)
  - Errors: `FileExistsError` (would overwrite), `FileNotFoundError` (no CA in dir), `ValueError` (bad name, empty p12 password, non-EC CA key)
  - `tls_fixtures.make_pki(tmp_path) -> dict` with keys `dir`, `ca`, `server_cert`, `server_key`, `client_cert`, `client_key`, `foreign_client_cert`, `foreign_client_key` (main CA in `tmp_path/"pki"`, cert names `server`/`client`; foreign CA in `tmp_path/"foreign_pki"`)
  - `tls_fixtures.handshake(server_ctx, client_ctx, hostname="localhost") -> tuple[BaseException | None, BaseException | None]` (server error, client error)

- [ ] **Step 1: Declare `cryptography` in `pixi.toml` only, to see the parity test fail**

In `pixi.toml` `[dependencies]`, between `colorlog = "*"` and `docformatter = "*"`, add:

```toml
cryptography = "*"
```

- [ ] **Step 2: Run the parity test to verify it fails**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_env_parity.py -q`
Expected: FAIL in `test_pixi_and_conda_list_the_same_packages[linux-64]` and `[win-64]` with `['cryptography']` in the pixi-minus-conda list.

- [ ] **Step 3: Declare it in both conda files**

In `helao_dev_linux-64.yml` and in `helao_dev_win-64.yml`, between `  - colorlog` and `  - docformatter`, add:

```yaml
  - cryptography
```

`helao_pinned_linux-64.yml` and `helao_pinned_win-64.yml` already pin `cryptography=51.0.1`; do not touch them.

- [ ] **Step 4: Run the parity test to verify it passes**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_env_parity.py -q`
Expected: PASS.

- [ ] **Step 5: Re-lock pixi**

Run (repo root): `~/.pixi/bin/pixi lock`, then `git -C /mnt/STORAGE/repos/helao/helao-async diff --stat pixi.lock`.
Expected: a small diff that records `cryptography` as a direct requirement; `cryptography-51.0.1` is already in the lock for `linux-64`, `linux-64-cuda` and `win-64`. If any other package's version changes, stop and report it instead of committing the lock (escalate, do not choose).

- [ ] **Step 6: Write the fixtures module**

Create `helao/core/tests/tls_fixtures.py`:

```python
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


def handshake(server_ctx, client_ctx, hostname: str = "localhost"):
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
```

- [ ] **Step 7: Write the failing library tests**

Create `helao/core/tests/test_helao_ca.py`:

```python
"""helao_ca: throwaway CA, host and client issue, .p12, refusals.

Spec: docs/superpowers/specs/2026-12-11-tls-encryption-design.md, sections 1 and 6.
"""

import datetime as dt
import ssl
import sys

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.serialization import pkcs12

from helao.core.tests.tls_fixtures import handshake, make_pki
from helao.helpers import helao_ca


def _server_ctx(pki, cert, key):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_verify_locations(cafile=pki["ca"])
    ctx.load_cert_chain(cert, key)
    return ctx


def _client_ctx(pki, cert=None, key=None):
    ctx = ssl.create_default_context(cafile=pki["ca"])
    if cert is not None:
        ctx.load_cert_chain(cert, key)
    return ctx


def _load(path):
    return x509.load_pem_x509_certificate(path.read_bytes())


def test_host_and_client_certs_complete_a_mutual_handshake(tmp_path):
    pki = make_pki(tmp_path)
    server = _server_ctx(pki, pki["server_cert"], pki["server_key"])
    client = _client_ctx(pki, pki["client_cert"], pki["client_key"])
    assert handshake(server, client) == (None, None)
    assert handshake(server, client, hostname="127.0.0.1") == (None, None)


def test_chain_verifies_and_foreign_does_not(tmp_path):
    pki = make_pki(tmp_path)
    ca = _load(pki["ca"])
    _load(pki["server_cert"]).verify_directly_issued_by(ca)
    _load(pki["client_cert"]).verify_directly_issued_by(ca)
    with pytest.raises(ValueError):
        _load(pki["foreign_client_cert"]).verify_directly_issued_by(ca)


def test_host_cert_has_requested_and_default_sans(tmp_path):
    pki = make_pki(tmp_path)
    cert, _ = helao_ca.issue_server(pki["dir"], "st1", ["station1", "10.0.0.5"])
    assert helao_ca.cert_sans(_load(cert)) == [
        "station1",
        "localhost",
        "10.0.0.5",
        "127.0.0.1",
    ]


def test_ekus(tmp_path):
    pki = make_pki(tmp_path)
    assert helao_ca.cert_ekus(_load(pki["server_cert"])) == ["serverAuth", "clientAuth"]
    assert helao_ca.cert_ekus(_load(pki["client_cert"])) == ["clientAuth"]


def test_client_cert_is_rejected_as_server_cert(tmp_path):
    pki = make_pki(tmp_path)
    server = _server_ctx(pki, pki["client_cert"], pki["client_key"])
    client = _client_ctx(pki, pki["server_cert"], pki["server_key"])
    _, client_err = handshake(server, client)
    assert isinstance(client_err, ssl.SSLCertVerificationError)


def test_foreign_and_certless_clients_are_rejected(tmp_path):
    pki = make_pki(tmp_path)
    server = _server_ctx(pki, pki["server_cert"], pki["server_key"])
    foreign = _client_ctx(pki, pki["foreign_client_cert"], pki["foreign_client_key"])
    assert handshake(server, foreign)[0] is not None
    assert handshake(server, _client_ctx(pki))[0] is not None


def test_validity_periods(tmp_path):
    pki = make_pki(tmp_path)
    for path, days in [(pki["ca"], 3650), (pki["server_cert"], 730), (pki["client_cert"], 730)]:
        cert = _load(path)
        span = cert.not_valid_after_utc - cert.not_valid_before_utc
        assert span == dt.timedelta(days=days) + helao_ca._SKEW, path


@pytest.mark.skipif(sys.platform == "win32", reason="mode bits do not apply on Windows")
def test_key_files_are_0600(tmp_path):
    pki = make_pki(tmp_path)
    helao_ca.issue_client(pki["dir"], "alice", p12_password=b"pw")
    for path in [
        pki["dir"] / "ca.key",
        pki["server_key"],
        pki["client_key"],
        pki["dir"] / "alice.key",
        pki["dir"] / "alice.p12",
    ]:
        assert path.stat().st_mode & 0o777 == 0o600, path


def test_overwrite_is_refused(tmp_path):
    pki = make_pki(tmp_path)
    ca_key = (pki["dir"] / "ca.key").read_bytes()
    server_key = pki["server_key"].read_bytes()
    with pytest.raises(FileExistsError, match="refusing to overwrite"):
        helao_ca.init_ca(pki["dir"])
    with pytest.raises(FileExistsError, match="refusing to overwrite"):
        helao_ca.issue_server(pki["dir"], "server", [])
    assert (pki["dir"] / "ca.key").read_bytes() == ca_key
    assert pki["server_key"].read_bytes() == server_key


def test_p12_round_trips_with_password(tmp_path):
    pki = make_pki(tmp_path)
    helao_ca.issue_client(pki["dir"], "alice", p12_password=b"s3cret")
    data = (pki["dir"] / "alice.p12").read_bytes()
    key, cert, extra = pkcs12.load_key_and_certificates(data, b"s3cret")
    assert key is not None and cert is not None
    assert cert.subject.rfc4514_string() == "CN=alice"
    assert [c.subject for c in extra] == [_load(pki["ca"]).subject]
    with pytest.raises(ValueError):
        pkcs12.load_key_and_certificates(data, b"wrong")


def test_empty_p12_password_writes_nothing(tmp_path):
    pki = make_pki(tmp_path)
    with pytest.raises(ValueError, match="must not be empty"):
        helao_ca.issue_client(pki["dir"], "alice", p12_password=b"")
    assert not any((pki["dir"] / f"alice.{ext}").exists() for ext in ("pem", "key", "p12"))


@pytest.mark.parametrize("name", ["../evil", "a/b", "a\\b", "C:x", "ca", "", ".."])
def test_bad_names_are_refused(tmp_path, name):
    pki = make_pki(tmp_path)
    before = sorted(p.name for p in tmp_path.rglob("*"))
    ca_key = (pki["dir"] / "ca.key").read_bytes()
    with pytest.raises(ValueError, match="bad certificate name"):
        helao_ca.issue_server(pki["dir"], name, [])
    with pytest.raises(ValueError, match="bad certificate name"):
        helao_ca.issue_client(pki["dir"], name, p12_password=b"pw")
    assert sorted(p.name for p in tmp_path.rglob("*")) == before
    assert (pki["dir"] / "ca.key").read_bytes() == ca_key


def test_issue_without_a_ca_says_run_init(tmp_path):
    with pytest.raises(FileNotFoundError, match="run `init"):
        helao_ca.issue_server(tmp_path, "st1", ["station1"])


def test_list_certs(tmp_path):
    pki = make_pki(tmp_path)
    rows = {r["name"]: r for r in helao_ca.list_certs(pki["dir"])}
    assert set(rows) == {"ca", "server", "client"}
    assert rows["server"]["eku"] == ["serverAuth", "clientAuth"]
    assert rows["server"]["sans"] == ["localhost", "127.0.0.1"]
    assert rows["client"]["eku"] == ["clientAuth"]
    assert rows["server"]["not_after"] == _load(pki["server_cert"]).not_valid_after_utc
```

- [ ] **Step 8: Run the tests to verify they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_helao_ca.py -q`
Expected: collection error, `ModuleNotFoundError: No module named 'helao.helpers.helao_ca'`.

- [ ] **Step 9: Implement the library**

Create `helao/helpers/helao_ca.py`:

```python
"""Private lab CA for helao's opt-in TLS.

Spec: docs/superpowers/specs/2026-12-11-tls-encryption-design.md, section 1.

    python -m helao.helpers.helao_ca init <dir>
    python -m helao.helpers.helao_ca server <dir> <name> --san <host> [--san <host> ...]
    python -m helao.helpers.helao_ca client <dir> <name> [--p12]
    python -m helao.helpers.helao_ca list <dir>

Layout in <dir>: ca.pem, ca.key, <name>.pem, <name>.key, <name>.p12. Keys are
written unencrypted with mode 0600 (POSIX) and nothing is ever overwritten.
Certificates carry the extensions Python 3.13+'s VERIFY_X509_STRICT requires
(basicConstraints, keyUsage, SKI/AKI), so ``ssl.create_default_context``
accepts them. Revocation means a new CA (``init`` elsewhere) and reissuing.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import os
import pathlib
import secrets

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CA_CERT = "ca.pem"
CA_KEY = "ca.key"
# backdate not_valid_before so a station whose clock runs a little behind
# still accepts a certificate issued minutes ago
_SKEW = dt.timedelta(minutes=5)
_EKU_NAMES = {
    ExtendedKeyUsageOID.SERVER_AUTH: "serverAuth",
    ExtendedKeyUsageOID.CLIENT_AUTH: "clientAuth",
}


def _key_usage(ca: bool) -> x509.KeyUsage:
    return x509.KeyUsage(
        digital_signature=True,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=ca,
        crl_sign=ca,
        encipher_only=False,
        decipher_only=False,
    )


def _write_new(path: pathlib.Path, data: bytes, mode: int = 0o644) -> None:
    """Create ``path`` with ``mode`` set at creation; fail if it exists."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags, mode), "wb") as fh:
        fh.write(data)


def _refuse_existing(*paths: pathlib.Path) -> None:
    taken = [str(p) for p in paths if p.exists()]
    if taken:
        raise FileExistsError(f"refusing to overwrite {', '.join(taken)}")


def _key_pem(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def _san(host: str) -> x509.GeneralName:
    try:
        return x509.IPAddress(ipaddress.ip_address(host))
    except ValueError:
        return x509.DNSName(host)


def _check_name(name: str) -> None:
    if not name or name in (".", "..", "ca") or any(c in name for c in "/\\:"):
        raise ValueError(
            f"bad certificate name {name!r}: use a plain file stem other than 'ca'"
        )


def init_ca(dir: pathlib.Path, *, days: int = 3650) -> None:
    """Create ``ca.key`` (mode 0600) and a self-signed ``ca.pem`` in ``dir``."""
    dir = pathlib.Path(dir)
    dir.mkdir(parents=True, exist_ok=True)
    cert_path, key_path = dir / CA_CERT, dir / CA_KEY
    _refuse_existing(cert_path, key_path)
    key = ec.generate_private_key(ec.SECP256R1())
    # the random suffix tells a rotated CA from the old one in browser stores
    name = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, f"helao lab CA {secrets.token_hex(4)}")]
    )
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - _SKEW)
        .not_valid_after(now + dt.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(_key_usage(ca=True), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    _write_new(key_path, _key_pem(key), 0o600)
    _write_new(cert_path, cert.public_bytes(serialization.Encoding.PEM))


def _load_ca(dir: pathlib.Path) -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate]:
    key_path = dir / CA_KEY
    if not key_path.exists():
        raise FileNotFoundError(
            f"no CA in {dir} (missing {CA_KEY}); run `init {dir}` first"
        )
    ca_key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    if not isinstance(ca_key, ec.EllipticCurvePrivateKey):
        raise ValueError(f"{key_path} is not an EC private key")
    ca_cert = x509.load_pem_x509_certificate((dir / CA_CERT).read_bytes())
    return ca_key, ca_cert


def _issue(
    dir: pathlib.Path,
    name: str,
    *,
    days: int,
    ekus: list[x509.ObjectIdentifier],
    sans: list[str],
    extra: tuple[pathlib.Path, ...] = (),
) -> tuple[pathlib.Path, pathlib.Path, x509.Certificate, ec.EllipticCurvePrivateKey]:
    """Sign a leaf for ``name`` and write ``<name>.pem``/``<name>.key``.

    ``extra`` lists further outputs the caller will write, so the overwrite
    check covers them before anything is created.
    """
    _check_name(name)
    ca_key, ca_cert = _load_ca(dir)
    cert_path, key_path = dir / f"{name}.pem", dir / f"{name}.key"
    _refuse_existing(cert_path, key_path, *extra)
    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - _SKEW)
        .not_valid_after(now + dt.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(_key_usage(ca=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage(ekus), critical=False)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
    )
    if sans:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([_san(h) for h in sans]), critical=False
        )
    cert = builder.sign(ca_key, hashes.SHA256())
    _write_new(key_path, _key_pem(key), 0o600)
    _write_new(cert_path, cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path, cert, key


def issue_server(
    dir: pathlib.Path, name: str, sans: list[str], *, days: int = 730
) -> tuple[pathlib.Path, pathlib.Path]:
    """Host certificate (serverAuth + clientAuth); ``localhost`` and
    ``127.0.0.1`` are always added to ``sans``. Returns (cert, key)."""
    hosts = list(dict.fromkeys([*sans, "localhost", "127.0.0.1"]))
    cert_path, key_path, _, _ = _issue(
        pathlib.Path(dir),
        name,
        days=days,
        ekus=[ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH],
        sans=hosts,
    )
    return cert_path, key_path


def issue_client(
    dir: pathlib.Path,
    name: str,
    *,
    days: int = 730,
    p12_password: bytes | None = None,
) -> tuple[pathlib.Path, pathlib.Path]:
    """Client certificate (clientAuth). With ``p12_password`` also writes a
    password-protected ``<name>.p12`` (key, cert, CA) for browser import."""
    dir = pathlib.Path(dir)
    if p12_password is not None and not p12_password:
        raise ValueError("the PKCS#12 password must not be empty")
    extra = (dir / f"{name}.p12",) if p12_password is not None else ()
    cert_path, key_path, cert, key = _issue(
        dir,
        name,
        days=days,
        ekus=[ExtendedKeyUsageOID.CLIENT_AUTH],
        sans=[],
        extra=extra,
    )
    if p12_password is not None:
        _, ca_cert = _load_ca(dir)
        bundle = pkcs12.serialize_key_and_certificates(
            name.encode("utf-8"),
            key,
            cert,
            [ca_cert],
            serialization.BestAvailableEncryption(p12_password),
        )
        _write_new(extra[0], bundle, 0o600)
    return cert_path, key_path


def cert_sans(cert: x509.Certificate) -> list[str]:
    """DNS names, then IP addresses, from the SAN extension ([] if absent)."""
    try:
        ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return []
    return [
        *ext.get_values_for_type(x509.DNSName),
        *(str(ip) for ip in ext.get_values_for_type(x509.IPAddress)),
    ]


def cert_ekus(cert: x509.Certificate) -> list[str]:
    """EKU names (``serverAuth``/``clientAuth``, else the dotted OID)."""
    try:
        ext = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    except x509.ExtensionNotFound:
        return []
    return [_EKU_NAMES.get(oid, oid.dotted_string) for oid in ext]


def list_certs(dir: pathlib.Path) -> list[dict]:
    """One row per ``*.pem`` in ``dir`` (the CA included), sorted by file name."""
    rows = []
    for path in sorted(pathlib.Path(dir).glob("*.pem")):
        cert = x509.load_pem_x509_certificate(path.read_bytes())
        rows.append(
            {
                "name": path.stem,
                "subject": cert.subject.rfc4514_string(),
                "sans": cert_sans(cert),
                "eku": cert_ekus(cert),
                "not_after": cert.not_valid_after_utc,
            }
        )
    return rows
```

- [ ] **Step 10: Run the tests to verify they pass**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_helao_ca.py -q`
Expected: all PASS (`test_key_files_are_0600` skipped on Windows only).

Then: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_env_parity.py -q`
Expected: PASS.

- [ ] **Step 11: Format**

Run: `.helao-env/.pixi/envs/default/bin/black helao/helpers/helao_ca.py helao/core/tests/tls_fixtures.py helao/core/tests/test_helao_ca.py`

- [ ] **Step 12: Commit**

```bash
git add pixi.toml pixi.lock helao_dev_linux-64.yml helao_dev_win-64.yml helao/helpers/helao_ca.py helao/core/tests/tls_fixtures.py helao/core/tests/test_helao_ca.py
git commit -m "feat(tls): helao_ca library for a private lab CA; declare cryptography"
```

---

### Task 2: `helao_ca` command line

**Files:**
- Modify: `helao/helpers/helao_ca.py` (imports; append `main` and the `__main__` guard)
- Test: `helao/core/tests/test_helao_ca.py` (append)

**Interfaces:**
- Consumes: Task 1 `init_ca`, `issue_server`, `issue_client`, `list_certs`, `CA_CERT`, `CA_KEY`.
- Produces: `helao_ca.main(argv: list[str] | None = None) -> int` (0 ok, 1 on a refused or failed operation, argparse exits 2 on bad usage); `python -m helao.helpers.helao_ca {init,server,client,list}`. `server --san` is optional and repeatable (`localhost` and `127.0.0.1` are always added). Jupyter users get `client <dir> jupyter`: a clientAuth-only cert that cannot serve as a station server.

- [ ] **Step 1: Write the failing CLI tests**

Append to `helao/core/tests/test_helao_ca.py`:

```python
def _answers(monkeypatch, *replies):
    it = iter(replies)
    monkeypatch.setattr(helao_ca.getpass, "getpass", lambda prompt="": next(it))


def test_cli_init_server_client_list(tmp_path, capsys):
    d = str(tmp_path / "ca")
    assert helao_ca.main(["init", d]) == 0
    assert "offline" in capsys.readouterr().out
    assert helao_ca.main(["server", d, "st1", "--san", "station1"]) == 0
    assert helao_ca.main(["client", d, "bob"]) == 0
    capsys.readouterr()
    assert helao_ca.main(["list", d]) == 0
    out = capsys.readouterr().out
    assert "st1:" in out and "station1" in out and "serverAuth,clientAuth" in out
    assert "bob:" in out and "ca:" in out


def test_cli_p12_prompts_for_the_password(tmp_path, monkeypatch):
    d = tmp_path / "ca"
    helao_ca.init_ca(d)
    _answers(monkeypatch, "pw", "pw")
    assert helao_ca.main(["client", str(d), "carol", "--p12"]) == 0
    pkcs12.load_key_and_certificates((d / "carol.p12").read_bytes(), b"pw")


def test_cli_p12_mismatch_writes_nothing(tmp_path, monkeypatch, capsys):
    d = tmp_path / "ca"
    helao_ca.init_ca(d)
    _answers(monkeypatch, "pw", "other")
    assert helao_ca.main(["client", str(d), "carol", "--p12"]) == 1
    assert "passwords differ" in capsys.readouterr().err
    assert not any((d / f"carol.{ext}").exists() for ext in ("pem", "key", "p12"))


def test_cli_empty_p12_password_exits_1(tmp_path, monkeypatch, capsys):
    d = tmp_path / "ca"
    helao_ca.init_ca(d)
    _answers(monkeypatch, "", "")
    assert helao_ca.main(["client", str(d), "carol", "--p12"]) == 1
    assert "must not be empty" in capsys.readouterr().err


def test_cli_refuses_overwrite_with_exit_1(tmp_path, capsys):
    d = str(tmp_path / "ca")
    assert helao_ca.main(["init", d]) == 0
    assert helao_ca.main(["init", d]) == 1
    assert "refusing to overwrite" in capsys.readouterr().err


def test_cli_server_without_san_gets_the_loopback_names(tmp_path):
    d = tmp_path / "ca"
    helao_ca.init_ca(d)
    assert helao_ca.main(["server", str(d), "lo"]) == 0
    assert helao_ca.cert_sans(_load(d / "lo.pem")) == ["localhost", "127.0.0.1"]


def test_cli_jupyter_client_cert_cannot_serve(tmp_path):
    """A leaked Jupyter cert must not work as a station server certificate."""
    pki = make_pki(tmp_path)
    assert helao_ca.main(["client", str(pki["dir"]), "jupyter"]) == 0
    cert, key = pki["dir"] / "jupyter.pem", pki["dir"] / "jupyter.key"
    assert helao_ca.cert_ekus(_load(cert)) == ["clientAuth"]
    server = _server_ctx(pki, cert, key)
    client = _client_ctx(pki, pki["client_cert"], pki["client_key"])
    _, client_err = handshake(server, client)
    assert isinstance(client_err, ssl.SSLCertVerificationError)
    # the same cert is accepted in its intended role, as a client
    good_server = _server_ctx(pki, pki["server_cert"], pki["server_key"])
    assert handshake(good_server, _client_ctx(pki, cert, key)) == (None, None)


def test_cli_without_ca_exits_1(tmp_path, capsys):
    assert helao_ca.main(["client", str(tmp_path), "bob"]) == 1
    assert "run `init" in capsys.readouterr().err
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_helao_ca.py -q`
Expected: the 8 new tests FAIL with `AttributeError: module 'helao.helpers.helao_ca' has no attribute 'main'` (or `... has no attribute 'getpass'`); Task 1 tests still pass.

- [ ] **Step 3: Implement the CLI**

In `helao/helpers/helao_ca.py`, add to the stdlib import block (keep it sorted):

```python
import argparse
import getpass
import sys
```

Append at the end of the file:

```python
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m helao.helpers.helao_ca",
        description="Private lab CA for helao's opt-in TLS.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init", help="create ca.key and ca.pem (ECDSA P-256, 10 years)")
    p.add_argument("dir", type=pathlib.Path)
    p = sub.add_parser(
        "server", help="host certificate (serverAuth + clientAuth, 2 years)"
    )
    p.add_argument("dir", type=pathlib.Path)
    p.add_argument("name")
    p.add_argument(
        "--san",
        action="append",
        default=[],
        metavar="HOST",
        help="hostname or IP, repeat per name; localhost and 127.0.0.1 are always added",
    )
    p = sub.add_parser("client", help="client certificate (clientAuth, 2 years)")
    p.add_argument("dir", type=pathlib.Path)
    p.add_argument("name")
    p.add_argument(
        "--p12",
        action="store_true",
        help="also write <name>.p12 for browser import; the password is prompted",
    )
    p = sub.add_parser("list", help="issued certificates: SANs, EKU, expiry")
    p.add_argument("dir", type=pathlib.Path)
    args = parser.parse_args(argv)

    try:
        if args.cmd == "init":
            init_ca(args.dir)
            print(
                f"wrote {args.dir / CA_CERT} and {args.dir / CA_KEY}. Keep this "
                f"directory offline: whoever holds {CA_KEY} can issue certificates "
                "every helao station trusts."
            )
        elif args.cmd == "server":
            cert, key = issue_server(args.dir, args.name, args.san)
            print(f"wrote {cert} and {key}")
        elif args.cmd == "client":
            p12_password: bytes | None = None
            if args.p12:
                first = getpass.getpass("PKCS#12 password: ")
                if first != getpass.getpass("Repeat password: "):
                    print("error: passwords differ; nothing written", file=sys.stderr)
                    return 1
                p12_password = first.encode("utf-8")
            cert, key = issue_client(args.dir, args.name, p12_password=p12_password)
            print(f"wrote {cert} and {key}")
            if args.p12:
                print(f"wrote {args.dir / (args.name + '.p12')}")
        else:
            for row in list_certs(args.dir):
                print(
                    f"{row['name']}: {row['subject']}; "
                    f"expires {row['not_after']:%Y-%m-%d}; "
                    f"EKU {','.join(row['eku']) or '-'}; "
                    f"SAN {','.join(row['sans']) or '-'}"
                )
    except (FileExistsError, FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_helao_ca.py -q`
Expected: all PASS.

Smoke the module entry point: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m helao.helpers.helao_ca init /tmp/claude-1000/helao_ca_smoke && PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m helao.helpers.helao_ca list /tmp/claude-1000/helao_ca_smoke`
Expected: the offline reminder, then one `ca:` line. Then `rm -r /tmp/claude-1000/helao_ca_smoke`.

- [ ] **Step 5: Format**

Run: `.helao-env/.pixi/envs/default/bin/black helao/helpers/helao_ca.py helao/core/tests/test_helao_ca.py`

- [ ] **Step 6: Commit**

```bash
git add helao/helpers/helao_ca.py helao/core/tests/test_helao_ca.py
git commit -m "feat(tls): helao_ca CLI (init, server, client --p12, list)"
```

---

### Task 3: `tls.py` settings, contexts and helpers; `HelaoConfig.tls`

**Files:**
- Create: `helao/helpers/tls.py`
- Modify: `helao/helpers/config_loader.py` (new `TlsConfig` above `class HelaoConfig` at line 233; new field and docstring line in `HelaoConfig`)
- Modify: `helao/core/tests/tls_fixtures.py` (append `tls_env`)
- Test: `helao/core/tests/test_tls.py`

**Interfaces:**
- Consumes: Task 1 `tls_fixtures.make_pki`, `tls_fixtures.handshake`; `helao.helpers.config_loader.CONFIG` (module global, may be `None`).
- Produces (contract names, exact):
  - `class TlsConfigError(RuntimeError)`
  - `@dataclass(frozen=True) class TlsSettings: ca: pathlib.Path; cert: pathlib.Path; key: pathlib.Path`
  - `tls_settings() -> TlsSettings | None`, `reset_tls_cache() -> None`, `tls_enabled() -> bool`
  - `server_context() -> ssl.SSLContext` (raises `TlsConfigError` when TLS is off or a file is unusable)
  - `client_context() -> ssl.SSLContext | None`
  - `uvicorn_kwargs() -> dict`, `requests_kwargs() -> dict`
  - `http_url(host: str, port: int, path: str = "") -> str`, `ws_url(host: str, port: int, path: str = "") -> str`
  - Private, used by Task 4: `_from_block(block, root) -> TlsSettings`, module list `_CACHE`
  - `config_loader.TlsConfig(BaseModel): ca: str; cert: str; key: str`; `HelaoConfig.tls: Optional[TlsConfig] = None`
  - `tls_fixtures.tls_env(monkeypatch, pki) -> None`

- [ ] **Step 1: Add `tls_env` to the fixtures**

Append to `helao/core/tests/tls_fixtures.py`:

```python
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
```

- [ ] **Step 2: Write the failing tests**

Create `helao/core/tests/test_tls.py`:

```python
"""tls.py: settings resolution, contexts, kwargs and URL helpers.

Spec: docs/superpowers/specs/2026-12-11-tls-encryption-design.md, sections 1, 2, 6.
"""

import ssl

import pytest
from pydantic import ValidationError

from helao.core.tests.tls_fixtures import handshake, make_pki, tls_env
from helao.helpers import config_loader, tls
from helao.helpers.config_loader import HelaoConfig, TlsConfig

ENV = ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY")


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for var in ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(config_loader, "CONFIG", None)
    tls.reset_tls_cache()
    yield
    tls.reset_tls_cache()


def _cfg_block(pki):
    return {
        "ca": str(pki["ca"]),
        "cert": str(pki["server_cert"]),
        "key": str(pki["server_key"]),
    }


def test_off_returns_plaintext_answers():
    assert tls.tls_settings() is None
    assert tls.tls_enabled() is False
    assert tls.uvicorn_kwargs() == {}
    assert tls.requests_kwargs() == {}
    assert tls.client_context() is None
    assert tls.http_url("h", 8001, "/x") == "http://h:8001/x"
    assert tls.ws_url("h", 8001, "/ws_status") == "ws://h:8001/ws_status"


@pytest.mark.parametrize("extra", [{}, {"tls": None}, {"tls": {}}])
def test_config_without_tls_block_is_off(monkeypatch, extra):
    monkeypatch.setattr(config_loader, "CONFIG", {"root": "/r", "servers": {}, **extra})
    assert tls.tls_settings() is None
    assert tls.http_url("h", 1) == "http://h:1"


def test_server_context_needs_tls_on():
    with pytest.raises(tls.TlsConfigError, match="TLS on"):
        tls.server_context()


def test_env_turns_everything_on(tmp_path, monkeypatch):
    pki = make_pki(tmp_path)
    tls_env(monkeypatch, pki)
    assert tls.tls_settings() == tls.TlsSettings(
        pki["ca"], pki["server_cert"], pki["server_key"]
    )
    assert tls.tls_enabled() is True
    assert tls.uvicorn_kwargs() == {
        "ssl_certfile": str(pki["server_cert"]),
        "ssl_keyfile": str(pki["server_key"]),
        "ssl_ca_certs": str(pki["ca"]),
        "ssl_cert_reqs": ssl.CERT_REQUIRED,
    }
    assert tls.requests_kwargs() == {
        "verify": str(pki["ca"]),
        "cert": (str(pki["server_cert"]), str(pki["server_key"])),
    }
    assert tls.http_url("h", 8001, "x") == "https://h:8001/x"
    assert tls.ws_url("h", 8001) == "wss://h:8001"


def test_context_flags_and_caching(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    srv = tls.server_context()
    assert srv.verify_mode == ssl.CERT_REQUIRED
    assert srv.minimum_version == ssl.TLSVersion.TLSv1_2
    cli = tls.client_context()
    assert cli is not None
    assert cli.check_hostname is True
    assert cli.verify_mode == ssl.CERT_REQUIRED
    assert cli.minimum_version >= ssl.TLSVersion.TLSv1_2
    assert tls.server_context() is srv
    assert tls.client_context() is cli


def test_contexts_complete_a_mutual_handshake(tmp_path, monkeypatch):
    tls_env(monkeypatch, make_pki(tmp_path))
    assert handshake(tls.server_context(), tls.client_context()) == (None, None)


def test_server_context_rejects_foreign_and_certless_clients(tmp_path, monkeypatch):
    pki = make_pki(tmp_path)
    tls_env(monkeypatch, pki)
    foreign = ssl.create_default_context(cafile=pki["ca"])
    foreign.load_cert_chain(pki["foreign_client_cert"], pki["foreign_client_key"])
    assert handshake(tls.server_context(), foreign)[0] is not None
    certless = ssl.create_default_context(cafile=pki["ca"])
    assert handshake(tls.server_context(), certless)[0] is not None


def test_env_wins_over_config(tmp_path, monkeypatch):
    pki = make_pki(tmp_path)
    monkeypatch.setattr(
        config_loader,
        "CONFIG",
        {"root": "/r", "tls": {"ca": "/c/ca.pem", "cert": "/c/h.pem", "key": "/c/h.key"}},
    )
    tls_env(monkeypatch, pki)
    settings = tls.tls_settings()
    assert settings is not None and settings.cert == pki["server_cert"]


@pytest.mark.parametrize("present", [("HELAO_TLS_CA",), ("HELAO_TLS_CA", "HELAO_TLS_KEY")])
def test_partial_env_names_the_missing_vars(monkeypatch, present):
    for var in present:
        monkeypatch.setenv(var, "/x")
    with pytest.raises(tls.TlsConfigError) as exc:
        tls.tls_settings()
    for var in set(ENV) - set(present):
        assert var in str(exc.value)


def test_config_block_relative_paths_resolve_against_root(tmp_path, monkeypatch):
    pki = make_pki(tmp_path)
    monkeypatch.setattr(
        config_loader,
        "CONFIG",
        {
            "root": str(pki["dir"]),
            "tls": {"ca": "ca.pem", "cert": "server.pem", "key": "server.key"},
        },
    )
    assert tls.tls_settings() == tls.TlsSettings(
        pki["ca"], pki["server_cert"], pki["server_key"]
    )


def test_config_installed_after_first_call_is_seen(tmp_path, monkeypatch):
    assert tls.tls_settings() is None  # CONFIG not installed yet
    pki = make_pki(tmp_path)
    monkeypatch.setattr(
        config_loader, "CONFIG", {"root": str(tmp_path), "tls": _cfg_block(pki)}
    )
    assert tls.tls_enabled() is True


def test_result_is_cached_until_reset(tmp_path, monkeypatch):
    pki = make_pki(tmp_path)
    monkeypatch.setattr(
        config_loader, "CONFIG", {"root": str(tmp_path), "tls": _cfg_block(pki)}
    )
    assert tls.tls_enabled() is True
    monkeypatch.setattr(config_loader, "CONFIG", {"root": str(tmp_path)})
    assert tls.tls_enabled() is True
    tls.reset_tls_cache()
    assert tls.tls_enabled() is False


def test_missing_file_is_named_at_first_use(tmp_path, monkeypatch):
    for var in ENV:
        monkeypatch.setenv(var, str(tmp_path / "nope.pem"))
    with pytest.raises(tls.TlsConfigError) as exc:
        tls.client_context()
    assert str(tmp_path / "nope.pem") in str(exc.value)


@pytest.mark.parametrize(
    "block, words",
    [(True, "mapping"), ({"ca": "a", "cert": "b"}, "missing key")],
)
def test_bad_tls_block_shapes(monkeypatch, block, words):
    monkeypatch.setattr(config_loader, "CONFIG", {"root": "/r", "tls": block})
    with pytest.raises(tls.TlsConfigError, match=words):
        tls.tls_settings()


def test_relative_path_without_root_is_an_error(monkeypatch):
    monkeypatch.setattr(
        config_loader,
        "CONFIG",
        {"tls": {"ca": "ca.pem", "cert": "h.pem", "key": "h.key"}},
    )
    with pytest.raises(tls.TlsConfigError, match="no root"):
        tls.tls_settings()


def test_url_paths_and_ipv6():
    assert tls.http_url("h", 1) == "http://h:1"
    assert tls.http_url("h", 1, "a/b") == "http://h:1/a/b"
    assert tls.ws_url("::1", 1, "/a") == "ws://[::1]:1/a"
    assert tls.http_url("[::1]", 1) == "http://[::1]:1"


def test_helao_config_accepts_a_tls_block():
    base = {"run_type": "x", "root": "/r"}
    cfg = HelaoConfig.model_validate({**base, "tls": {"ca": "a", "cert": "b", "key": "c"}})
    assert cfg.tls == TlsConfig(ca="a", cert="b", key="c")
    assert HelaoConfig.model_validate(base).tls is None
    with pytest.raises(ValidationError):
        HelaoConfig.model_validate({**base, "tls": {"ca": "a"}})
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_tls.py -q`
Expected: collection error, `ImportError: cannot import name 'tls' from 'helao.helpers'` (or `cannot import name 'TlsConfig'`).

- [ ] **Step 4: Add `TlsConfig` and the `HelaoConfig.tls` field**

In `helao/helpers/config_loader.py`, directly above `class HelaoConfig(BaseModel):`, add:

```python
class TlsConfig(BaseModel):
    """The optional top-level ``tls:`` block: paths only, never key material.

    A relative path resolves against the config's ``root``. Read through
    :mod:`helao.helpers.tls`, never directly. Spec:
    docs/superpowers/specs/2026-12-11-tls-encryption-design.md, section 1.

    Attributes:
        ca: CA certificate (the trust anchor).
        cert: This host's certificate, used as server and client certificate.
        key: The private key of ``cert``.
    """

    ca: str
    cert: str
    key: str
```

In the `HelaoConfig` docstring, after the `builtin_ref_motorxy:` line, add:

```
        tls: Opt-in mutual TLS (:class:`TlsConfig`); absent means TLS off.
```

and after the field `builtin_ref_motorxy: Optional[list[float]] = None` add:

```python
    tls: Optional[TlsConfig] = None
```

- [ ] **Step 5: Implement `tls.py`**

Create `helao/helpers/tls.py`:

```python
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
        raise TlsConfigError(f"config tls: block is missing key(s) {', '.join(missing)}")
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
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_tls.py -q`
Expected: all PASS.

Regression check on the config model: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_loader_parity.py -q`
Expected: same result as before this task (PASS).

- [ ] **Step 7: Format**

Run: `.helao-env/.pixi/envs/default/bin/black helao/helpers/tls.py helao/helpers/config_loader.py helao/core/tests/tls_fixtures.py helao/core/tests/test_tls.py`

- [ ] **Step 8: Commit**

```bash
git add helao/helpers/tls.py helao/helpers/config_loader.py helao/core/tests/tls_fixtures.py helao/core/tests/test_tls.py
git commit -m "feat(tls): tls.py settings, contexts and URL helpers; HelaoConfig.tls"
```

---

### Task 4: `tls.check_launch`

**Files:**
- Modify: `helao/helpers/tls.py` (imports, `LOGGER`, `_host_key`, `expiry_warning`, `check_launch`)
- Test: `helao/core/tests/test_tls_launch_check.py`

**Interfaces:**
- Consumes: Task 3 `_from_block`, `TlsConfigError`; Task 1 `helao_ca.cert_sans`, `helao_ca.cert_ekus`, `helao_ca.issue_server`, `tls_fixtures.make_pki`.
- Produces: `tls.check_launch(cfg: dict) -> list[str]`: `[]` when there is no `tls:` block or every check passes; otherwise one message per problem, each naming the file. Logs `LOGGER.warning(expiry_warning(cfg))` when the cert expires within 30 days. `tls.expiry_warning(cfg: dict) -> str | None`: that message, or None (no block, unreadable cert, already expired, or 30+ days left); Task 5 prints it in the banner. Module attribute `tls.LOGGER`.

- [ ] **Step 1: Write the failing tests**

Create `helao/core/tests/test_tls_launch_check.py`:

```python
"""tls.check_launch: each bad tls: block yields a message naming the file.

Spec: docs/superpowers/specs/2026-12-11-tls-encryption-design.md, "Launch checks"
and section 6.
"""

import datetime as dt

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization

from helao.core.tests.tls_fixtures import make_pki
from helao.helpers import helao_ca, tls


class _Recorder:
    def __init__(self):
        self.warnings = []

    def warning(self, msg, *args, **kwargs):
        self.warnings.append(msg)


@pytest.fixture
def log(monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(tls, "LOGGER", rec)
    return rec


def _cfg(pki, hosts=("127.0.0.1", "localhost"), **tls_over):
    block = {
        "ca": str(pki["ca"]),
        "cert": str(pki["server_cert"]),
        "key": str(pki["server_key"]),
    }
    block.update(tls_over)
    servers = {
        f"S{i}": {"host": h, "port": 8001 + i, "group": "action"}
        for i, h in enumerate(hosts)
    }
    return {"root": str(pki["dir"]), "tls": block, "servers": servers}


def _reissue(pki, name, *, not_before, not_after):
    """The host cert re-signed with other dates (same key, same extensions)."""
    ca_key = serialization.load_pem_private_key(
        (pki["dir"] / "ca.key").read_bytes(), password=None
    )
    src = x509.load_pem_x509_certificate(pki["server_cert"].read_bytes())
    builder = (
        x509.CertificateBuilder()
        .subject_name(src.subject)
        .issuer_name(src.issuer)
        .public_key(src.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
    )
    for ext in src.extensions:
        builder = builder.add_extension(ext.value, ext.critical)
    path = pki["dir"] / f"{name}.pem"
    cert = builder.sign(ca_key, hashes.SHA256())  # type: ignore[arg-type]
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return path


def test_no_tls_block_passes():
    assert tls.check_launch({"root": "/r", "servers": {}}) == []


def test_good_block_passes_without_warning(tmp_path, log):
    assert tls.check_launch(_cfg(make_pki(tmp_path))) == []
    assert log.warnings == []


def test_relative_paths_resolve_against_root(tmp_path, log):
    pki = make_pki(tmp_path)
    cfg = _cfg(pki, ca="ca.pem", cert="server.pem", key="server.key")
    assert tls.check_launch(cfg) == []


def test_missing_key_file(tmp_path, log):
    pki = make_pki(tmp_path)
    gone = pki["dir"] / "gone.key"
    errors = tls.check_launch(_cfg(pki, key=str(gone)))
    assert len(errors) == 1
    assert str(gone) in errors[0] and "file not found" in errors[0]


def test_key_does_not_match_cert(tmp_path, log):
    pki = make_pki(tmp_path)
    errors = tls.check_launch(_cfg(pki, key=str(pki["client_key"])))
    assert errors == [
        f"tls key {pki['client_key']} does not match cert {pki['server_cert']}"
    ]


def test_foreign_ca(tmp_path, log):
    pki = make_pki(tmp_path)
    cfg = _cfg(
        pki,
        cert=str(pki["foreign_client_cert"]),
        key=str(pki["foreign_client_key"]),
    )
    errors = tls.check_launch(cfg)
    assert any(
        str(pki["foreign_client_cert"]) in e and "was not issued by ca" in e
        for e in errors
    )


def test_client_only_cert_lacks_server_auth(tmp_path, log):
    pki = make_pki(tmp_path)
    cfg = _cfg(pki, cert=str(pki["client_cert"]), key=str(pki["client_key"]))
    errors = tls.check_launch(cfg)
    assert any("lacks extended key usage serverAuth" in e for e in errors)


def test_expired_cert(tmp_path, log):
    pki = make_pki(tmp_path)
    now = dt.datetime.now(dt.UTC)
    old = _reissue(
        pki,
        "old",
        not_before=now - dt.timedelta(days=60),
        not_after=now - dt.timedelta(days=1),
    )
    errors = tls.check_launch(_cfg(pki, cert=str(old)))
    assert len(errors) == 1
    assert str(old) in errors[0] and "expired on" in errors[0]


def test_expiry_within_30_days_warns_but_passes(tmp_path, log):
    pki = make_pki(tmp_path)
    now = dt.datetime.now(dt.UTC)
    soon = _reissue(
        pki, "soon", not_before=now - dt.timedelta(days=1), not_after=now + dt.timedelta(days=10)
    )
    assert tls.check_launch(_cfg(pki, cert=str(soon))) == []
    assert len(log.warnings) == 1 and str(soon) in log.warnings[0]
    assert tls.expiry_warning(_cfg(pki, cert=str(soon))) == log.warnings[0]


def test_expiry_warning_is_none_when_not_due(tmp_path):
    pki = make_pki(tmp_path)
    now = dt.datetime.now(dt.UTC)
    old = _reissue(
        pki,
        "old",
        not_before=now - dt.timedelta(days=60),
        not_after=now - dt.timedelta(days=1),
    )
    assert tls.expiry_warning({"root": "/r", "servers": {}}) is None
    assert tls.expiry_warning(_cfg(pki)) is None  # 730 days left
    assert tls.expiry_warning(_cfg(pki, cert=str(old))) is None  # an error instead
    assert tls.expiry_warning(_cfg(pki, cert=str(pki["dir"] / "gone.pem"))) is None


def test_san_gap(tmp_path, log):
    pki = make_pki(tmp_path)
    errors = tls.check_launch(_cfg(pki, hosts=("127.0.0.1", "station9")))
    assert len(errors) == 1
    assert "station9" in errors[0] and str(pki["server_cert"]) in errors[0]


def test_host_case_differs_from_san(tmp_path, log):
    pki = make_pki(tmp_path)
    cert, key = helao_ca.issue_server(pki["dir"], "st1", ["STATION1"])
    cfg = _cfg(pki, hosts=("station1", "Station1"), cert=str(cert), key=str(key))
    assert tls.check_launch(cfg) == []


@pytest.mark.parametrize(
    "block, words", [(True, "mapping"), ({"ca": "a", "cert": "b"}, "missing key")]
)
def test_malformed_block_is_an_error_not_a_crash(block, words):
    errors = tls.check_launch({"root": "/r", "tls": block, "servers": {}})
    assert len(errors) == 1 and words in errors[0]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_tls_launch_check.py -q`
Expected: FAIL, `AttributeError: module 'helao.helpers.tls' has no attribute 'check_launch'` (the `log` fixture fails first with `... has no attribute 'LOGGER'`).

- [ ] **Step 3: Implement `check_launch`**

In `helao/helpers/tls.py`, replace the import block:

```python
import functools
import os
import pathlib
import ssl
from dataclasses import dataclass

from helao.helpers import config_loader
```

with:

```python
import datetime as dt
import functools
import ipaddress
import os
import pathlib
import ssl
from dataclasses import dataclass

from helao.helpers import config_loader
from helao.helpers import helao_logging as logging

LOGGER = logging.make_logger(__file__) if logging.LOGGER is None else logging.LOGGER
```

Append at the end of `helao/helpers/tls.py`:

```python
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
    block = cfg.get("tls")
    if not block:
        return None
    from cryptography import x509

    try:
        s = _from_block(block, cfg.get("root"))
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
    block = cfg.get("tls")
    if not block:
        return []
    try:
        s = _from_block(block, cfg.get("root"))
    except TlsConfigError as exc:
        return [str(exc)]
    # cryptography only on this path, so a TLS-off import of tls.py stays light
    from cryptography import x509
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import serialization

    from helao.helpers.helao_ca import cert_ekus, cert_sans

    errors: list[str] = []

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
    key = load(
        s.key, "key", lambda data: serialization.load_pem_private_key(data, None)
    )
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
        LOGGER.warning(warning)
    covered = {_host_key(name) for name in cert_sans(cert)}
    hosts = sorted(
        {
            str(srv["host"])
            for srv in (cfg.get("servers") or {}).values()
            if isinstance(srv, dict) and srv.get("host")
        }
    )
    gap = [h for h in hosts if _host_key(h) not in covered]
    if gap:
        errors.append(
            f"tls cert {s.cert} SANs {sorted(covered)} do not cover server host(s) {gap}"
        )
    return errors
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_tls_launch_check.py -q`
Expected: all PASS.

Then re-run Task 3's file (the import block changed): `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_tls.py -q`
Expected: all PASS.

Check the TLS-off import stays free of `cryptography`:
`PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -c "import sys, helao.helpers.tls; print('cryptography' in sys.modules)"`
Expected: `False`.

- [ ] **Step 5: Format**

Run: `.helao-env/.pixi/envs/default/bin/black helao/helpers/tls.py helao/core/tests/test_tls_launch_check.py`

- [ ] **Step 6: Commit**

```bash
git add helao/helpers/tls.py helao/core/tests/test_tls_launch_check.py
git commit -m "feat(tls): check_launch validates files, chain, EKU, expiry and SANs; expiry_warning"
```

---

### Task 5: `launch.py` strips `HELAO_TLS_*`, aborts on TLS errors, shows TLS in the banner

**Files:**
- Modify: `launch.py`:
  - new functions after `validateConfig`, which ends at line 1326;
  - `strip_tls_env()` call as the second statement of `main()` (line 2106);
  - `abort_on_tls_errors(config)` right after `config = read_config(confArg)` (line 2151);
  - `print_tls_banner(config)` after the `using config:` `cprint` (lines 2224-2226);
  - an INFO line right after `LAUNCH_LOGGER = logging.make_logger(...)` (lines 2264-2266).
- Test: `helao/core/tests/test_launch_tls.py`

**Interfaces:**
- Consumes: Task 4 `tls.check_launch(cfg: dict) -> list[str]` and `tls.expiry_warning(cfg: dict) -> str | None`; Task 3 `tls.tls_settings`, `tls.reset_tls_cache`, `tls.TlsSettings`; Task 1 `tls_fixtures.make_pki`.
- Produces:
  - `launch.strip_tls_env() -> list[str]`: deletes every `HELAO_TLS_*` key from `os.environ` and returns the removed names, sorted.
  - `launch.abort_on_tls_errors(config: dict) -> None`: returns when the config has no `tls:` block or every check passes. Otherwise it prints every message in red and calls `sys.exit(1)`.
  - `launch.print_tls_banner(config: dict) -> None`: nothing when TLS is off. Otherwise a `TLS: mTLS required on every server` line, plus `WARNING: <expiry_warning>` when the cert expires within 30 days.

Read `helao/helpers/CLAUDE.md` first. This task does not touch the spawn path or containment. Every spawn in `launch.py` (`subprocess.Popen` at lines 1703, 1718, 1728 and 2534) passes `env=CONSOLE.child_env()`. That is either `None` (the child inherits `os.environ`) or `dict(os.environ)` plus two variables. So removing the variables from `os.environ` once, at the top of `main()`, covers every child the launcher starts, and the children they start in turn. It also runs before anything imports `helao.helpers.tls`, so the launcher's own `tls_settings()` never sees them either. The TLS check runs before the screen clear, the collector and any spawn, so nothing needs to be torn down when it aborts.

- [ ] **Step 1: Write the failing tests**

Create `helao/core/tests/test_launch_tls.py`:

```python
"""launch.py: HELAO_TLS_* is stripped before anything; a bad tls: block aborts;
TLS shows in the banner.

Spec: docs/superpowers/specs/2026-12-11-tls-encryption-design.md, "Launch checks".
Servers take TLS only from the config's checked tls: block; the env vars are
for off-host clients and Jupyter kernels sharing the env.
"""

import subprocess
import sys

import pytest

import launch
from helao.core.tests.tls_fixtures import make_pki
from helao.helpers import config_loader, tls

ENV = ("HELAO_TLS_CA", "HELAO_TLS_CERT", "HELAO_TLS_KEY")


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for var in ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(config_loader, "CONFIG", None)
    tls.reset_tls_cache()
    yield
    tls.reset_tls_cache()


def _cfg(pki, **tls_over):
    block = {
        "ca": str(pki["ca"]),
        "cert": str(pki["server_cert"]),
        "key": str(pki["server_key"]),
    }
    block.update(tls_over)
    return {
        "root": str(pki["dir"]),
        "tls": block,
        "servers": {"a": {"host": "127.0.0.1", "port": 8001, "group": "action"}},
    }


def _child_tls_vars() -> str:
    """The HELAO_TLS_* names a child of this process sees. launch.py's children
    inherit os.environ, directly or through ConsoleMux.child_env."""
    code = "import os; print(sorted(k for k in os.environ if k.startswith('HELAO_TLS_')))"
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return done.stdout.strip()


def test_strip_removes_every_tls_var_from_children(monkeypatch):
    for var in (*ENV, "HELAO_TLS_EXTRA"):
        monkeypatch.setenv(var, "/x")
    assert _child_tls_vars() != "[]"
    assert launch.strip_tls_env() == sorted([*ENV, "HELAO_TLS_EXTRA"])
    assert _child_tls_vars() == "[]"


def test_strip_with_nothing_set():
    assert launch.strip_tls_env() == []


def test_env_and_config_block_settings_come_from_config(tmp_path, monkeypatch):
    pki = make_pki(tmp_path)
    monkeypatch.setenv("HELAO_TLS_CA", str(pki["ca"]))
    monkeypatch.setenv("HELAO_TLS_CERT", str(pki["foreign_client_cert"]))
    monkeypatch.setenv("HELAO_TLS_KEY", str(pki["foreign_client_key"]))
    launch.strip_tls_env()
    monkeypatch.setattr(config_loader, "CONFIG", _cfg(pki))
    assert tls.tls_settings() == tls.TlsSettings(
        pki["ca"], pki["server_cert"], pki["server_key"]
    )


def test_env_without_config_block_leaves_servers_off(tmp_path, monkeypatch):
    pki = make_pki(tmp_path)
    monkeypatch.setenv("HELAO_TLS_CA", str(pki["ca"]))
    monkeypatch.setenv("HELAO_TLS_CERT", str(pki["server_cert"]))
    monkeypatch.setenv("HELAO_TLS_KEY", str(pki["server_key"]))
    launch.strip_tls_env()
    monkeypatch.setattr(config_loader, "CONFIG", {"root": "/r", "servers": {}})
    assert tls.tls_settings() is None


def test_partial_env_is_stripped_not_fatal(monkeypatch):
    monkeypatch.setenv("HELAO_TLS_CA", "/x")
    assert launch.strip_tls_env() == ["HELAO_TLS_CA"]
    monkeypatch.setattr(config_loader, "CONFIG", {"root": "/r", "servers": {}})
    assert tls.tls_settings() is None


def test_no_tls_block_does_not_abort():
    assert launch.abort_on_tls_errors({"root": "/r", "servers": {}}) is None


def test_good_tls_block_does_not_abort(tmp_path):
    assert launch.abort_on_tls_errors(_cfg(make_pki(tmp_path))) is None


def test_bad_tls_block_exits_1_naming_the_file(tmp_path, capsys):
    pki = make_pki(tmp_path)
    gone = pki["dir"] / "gone.key"
    with pytest.raises(SystemExit) as exc:
        launch.abort_on_tls_errors(_cfg(pki, key=str(gone)))
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "TLS launch check failed" in out and str(gone) in out


def test_banner_off_prints_nothing(capsys):
    launch.print_tls_banner({"root": "/r", "servers": {}})
    assert capsys.readouterr().out == ""


def test_banner_on_shows_the_tag(tmp_path, capsys):
    launch.print_tls_banner(_cfg(make_pki(tmp_path)))
    out = capsys.readouterr().out
    assert "TLS: mTLS required on every server" in out
    assert "WARNING" not in out


def test_banner_shows_the_expiry_warning(tmp_path, monkeypatch, capsys):
    msg = "tls cert /p/h.pem expires on 2027-01-01, within 30 days"
    monkeypatch.setattr(tls, "expiry_warning", lambda cfg: msg)
    launch.print_tls_banner(_cfg(make_pki(tmp_path)))
    assert f"WARNING: {msg}" in capsys.readouterr().out
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_launch_tls.py -q`
Expected: FAIL with `AttributeError: module 'launch' has no attribute 'strip_tls_env'` (and `abort_on_tls_errors` / `print_tls_banner`).

- [ ] **Step 3: Add the three functions**

In `launch.py`, directly after `validateConfig` (after its final `return True`, before `def stdin_is_interactive`), add:

```python
def strip_tls_env() -> list[str]:
    """Remove every ``HELAO_TLS_*`` variable from this process's environment.

    Returns the removed names, sorted. :func:`main` calls it first, so neither
    the launcher's own TLS settings nor any child it spawns see them. Children
    inherit ``os.environ``, directly or through ``ConsoleMux.child_env``.
    Servers take TLS only from the config's ``tls:`` block, which
    :func:`abort_on_tls_errors` has checked. JupyterHub kernels that share this
    env keep the variables as clients.
    """
    names = sorted(k for k in os.environ if k.startswith("HELAO_TLS_"))
    for name in names:
        del os.environ[name]
    return names


def abort_on_tls_errors(config: dict) -> None:
    """Exit 1 before anything starts when the config's ``tls:`` block is unusable.

    Spec: docs/superpowers/specs/2026-12-11-tls-encryption-design.md,
    "Launch checks". No ``tls:`` block: returns at once and TLS stays off.
    """
    if not config.get("tls"):
        return
    from helao.helpers.tls import check_launch

    errors = check_launch(config)
    if errors:
        cprint(
            "\nTLS launch check failed:\n"
            + "\n".join(f"  - {e}" for e in errors)
            + "\n",
            "red",
            attrs=["bold"],
        )
        sys.exit(1)


def print_tls_banner(config: dict) -> None:
    """Banner lines for TLS mode: the tag, and the near-expiry warning."""
    if not config.get("tls"):
        return
    from helao.helpers.tls import expiry_warning

    cprint("TLS: mTLS required on every server\n", "green", attrs=["bold"])
    warning = expiry_warning(config)
    if warning:
        cprint(f"WARNING: {warning}\n", "yellow", attrs=["bold"])
```

- [ ] **Step 4: Strip first thing in `main()`**

In `main()`, replace:

```python
    colorama.init(strip=not sys.stdout.isatty())  # strip colors if stdout is redirected
```

with:

```python
    colorama.init(strip=not sys.stdout.isatty())  # strip colors if stdout is redirected
    # before anything resolves TLS settings or spawns: servers use only the
    # config's checked tls: block (logged once LAUNCH_LOGGER exists)
    stripped_tls_env = strip_tls_env()
```

- [ ] **Step 5: Abort on a bad block right after the config is read**

In `main()`, replace:

```python
    confArg = positional[0]
    config = read_config(confArg)
```

with:

```python
    confArg = positional[0]
    config = read_config(confArg)
    abort_on_tls_errors(config)
```

- [ ] **Step 6: Banner**

In `main()`, replace:

```python
    cprint(
        f"\n\nusing config: {config['loaded_config_path']}\n", "white", attrs=["bold"]
    )
```

with:

```python
    cprint(
        f"\n\nusing config: {config['loaded_config_path']}\n", "white", attrs=["bold"]
    )
    print_tls_banner(config)
```

- [ ] **Step 7: Log the stripped names once**

In `main()`, replace:

```python
    LAUNCH_LOGGER = logging.make_logger(
        __file__, log_dir=helaodirs.log_root, log_level=config.get("log_level", 20)
    )
```

with:

```python
    LAUNCH_LOGGER = logging.make_logger(
        __file__, log_dir=helaodirs.log_root, log_level=config.get("log_level", 20)
    )
    if stripped_tls_env:
        LAUNCH_LOGGER.info(
            f"removed {', '.join(stripped_tls_env)} from the launcher environment: "
            "servers take TLS only from the config's tls: block"
        )
```

- [ ] **Step 8: Run the tests to verify they pass**

Run: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_launch_tls.py -q`
Expected: all PASS.

Check the call order in `main()`: `grep -n "strip_tls_env()\|abort_on_tls_errors(config)\|print_tls_banner(config)\|stripped_tls_env:" launch.py`
Expected: four lines inside `main()` in this order: `strip_tls_env()`, `abort_on_tls_errors(config)`, `print_tls_banner(config)`, `if stripped_tls_env:`. Each line number must be above the first `subprocess.Popen` call that `main()` reaches through `launcher()`.

Regression: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python -m pytest helao/core/tests/test_launch_validate_config.py -q`
Expected: PASS.

Phase-1 sweep, one file per process: `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python run_tests.py --filter tls` then `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python run_tests.py --filter helao_ca` then `PYTHONPATH=$PWD .helao-env/.pixi/envs/default/bin/python run_tests.py --filter env_parity`
Expected: every listed file PASS.

- [ ] **Step 9: Format**

Run: `.helao-env/.pixi/envs/default/bin/black launch.py helao/core/tests/test_launch_tls.py`

- [ ] **Step 10: Commit**

```bash
git add launch.py helao/core/tests/test_launch_tls.py
git commit -m "feat(tls): launch.py strips HELAO_TLS_*, aborts on tls: check errors, TLS banner"
```
