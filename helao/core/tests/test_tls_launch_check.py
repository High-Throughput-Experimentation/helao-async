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
        pki,
        "soon",
        not_before=now - dt.timedelta(days=1),
        not_after=now + dt.timedelta(days=10),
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


def test_absent_key_is_off():
    cfg = {"root": "/r", "servers": {}}
    assert tls.check_launch(cfg) == []
    assert tls.expiry_warning(cfg) is None


_EMPTY = "config tls: is present but empty or not a mapping; remove it or set ca, cert and key"


@pytest.mark.parametrize("block", [None, {}, "", [], False])
def test_present_but_empty_block_is_an_error(block):
    cfg = {"root": "/r", "tls": block, "servers": {}}
    assert tls.check_launch(cfg) == [_EMPTY]
    assert tls.expiry_warning(cfg) is None


def test_misindented_tls_block_is_an_error():
    import yaml

    cfg = yaml.safe_load("tls:\nca: x\n")
    assert cfg["tls"] is None
    assert tls.check_launch(cfg) == [_EMPTY]


def test_encrypted_key_is_an_error_naming_the_file(tmp_path, log):
    pki = make_pki(tmp_path)
    key = serialization.load_pem_private_key(
        pki["server_key"].read_bytes(), password=None
    )
    enc = pki["dir"] / "enc.key"
    enc.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.BestAvailableEncryption(b"x"),
        )
    )
    errors = tls.check_launch(_cfg(pki, key=str(enc)))
    assert errors == [
        f"tls.key {enc}: key is encrypted; helao needs an unencrypted key"
    ]
