"""Private lab CA for helao's opt-in TLS.

Spec: docs/superpowers/specs/2026-12-11-tls-encryption-design.md, section 1.

    python -m helao.helpers.helao_ca init <dir>
    python -m helao.helpers.helao_ca server <dir> <name> --san <host> [--san <host> ...]
    python -m helao.helpers.helao_ca client <dir> <name> [--p12 | --p12-password-file <file>]
    python -m helao.helpers.helao_ca list <dir>

Layout in <dir>: ca.pem, ca.key, <name>.pem, <name>.key, <name>.p12. Keys are
written unencrypted with mode 0600 (POSIX) and nothing is ever overwritten.
Certificates carry the extensions Python 3.13+'s VERIFY_X509_STRICT requires
(basicConstraints, keyUsage, SKI/AKI), so ``ssl.create_default_context``
accepts them. Revocation means a new CA (``init`` elsewhere) and reissuing.
"""

from __future__ import annotations

import argparse
import datetime as dt
import getpass
import ipaddress
import os
import pathlib
import secrets
import sys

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
_EKU_NAMES: dict[x509.ObjectIdentifier, str] = {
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
        [
            x509.NameAttribute(
                NameOID.COMMON_NAME, f"helao lab CA {secrets.token_hex(4)}"
            )
        ]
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
    p12_path = dir / f"{name}.p12"
    cert_path, key_path, cert, key = _issue(
        dir,
        name,
        days=days,
        ekus=[ExtendedKeyUsageOID.CLIENT_AUTH],
        sans=[],
        extra=(p12_path,) if p12_password is not None else (),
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
        _write_new(p12_path, bundle, 0o600)
    return cert_path, key_path


def read_password_file(path: pathlib.Path) -> bytes:
    """The ``.p12`` password: ``path``'s first line, without its line ending.

    Read as UTF-8 (the bytes the prompt gives); a UTF-8 BOM is skipped. Refused
    (ValueError) if empty, not UTF-8 (e.g. UTF-16 from PowerShell 5.1 ``echo >``),
    or on POSIX if group or others have any access to it."""
    path = pathlib.Path(path)
    if os.name == "posix" and path.stat().st_mode & 0o077:
        raise ValueError(f"{path} is accessible by group or others; chmod 600 it")
    data = path.read_bytes()
    try:
        if b"\0" in data:
            raise UnicodeError
        text = data.decode("utf-8-sig")
    except UnicodeError:
        raise ValueError(
            f"{path} is not UTF-8 text (UTF-16? save it as UTF-8)"
        ) from None
    lines = text.splitlines()
    if not lines or not lines[0]:
        raise ValueError(f"{path}: the first line (the password) is empty")
    return lines[0].encode("utf-8")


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
    return [_EKU_NAMES.get(oid) or str(oid.dotted_string) for oid in ext]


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
    g = p.add_mutually_exclusive_group()
    g.add_argument(
        "--p12",
        action="store_true",
        help="also write <name>.p12 for browser import; the password is prompted",
    )
    g.add_argument(
        "--p12-password-file",
        type=pathlib.Path,
        metavar="FILE",
        help="like --p12, but read the password from FILE (one line; POSIX: must "
        "be accessible by group or others)",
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
            if args.p12_password_file is not None:
                p12_password = read_password_file(args.p12_password_file)
                args.p12 = True
            elif args.p12:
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
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
