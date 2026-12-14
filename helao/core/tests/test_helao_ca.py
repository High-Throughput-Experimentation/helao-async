"""helao_ca: throwaway CA, host and client issue, .p12, refusals.

Spec: docs/superpowers/specs/2026-12-11-tls-encryption-design.md, sections 1 and 6.
"""

import os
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
    # the client cert has no SAN; without this the hostname check fails first
    # and the test would pass whatever the EKU says
    client.check_hostname = False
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
    for path, days in [
        (pki["ca"], 3650),
        (pki["server_cert"], 730),
        (pki["client_cert"], 730),
    ]:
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
    assert not any(
        (pki["dir"] / f"alice.{ext}").exists() for ext in ("pem", "key", "p12")
    )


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
    # without this the hostname check would reject the cert and mask the EKU check
    client.check_hostname = False
    _, client_err = handshake(server, client)
    assert isinstance(client_err, ssl.SSLCertVerificationError)
    # the same cert is accepted in its intended role, as a client
    good_server = _server_ctx(pki, pki["server_cert"], pki["server_key"])
    assert handshake(good_server, _client_ctx(pki, cert, key)) == (None, None)


def test_cli_without_ca_exits_1(tmp_path, capsys):
    assert helao_ca.main(["client", str(tmp_path), "bob"]) == 1
    assert "run `init" in capsys.readouterr().err


def _pwfile(tmp_path, data: bytes, mode: int = 0o600):
    f = tmp_path / "pw.txt"
    f.write_bytes(data)
    f.chmod(mode)
    return f


def test_cli_p12_password_file_skips_the_prompt(tmp_path, monkeypatch):
    d = tmp_path / "pki"
    helao_ca.init_ca(d)
    _answers(monkeypatch)  # any prompt would raise StopIteration
    f = _pwfile(tmp_path, b"s3cret\r\n")
    assert helao_ca.main(["client", str(d), "dave", "--p12-password-file", str(f)]) == 0
    pkcs12.load_key_and_certificates((d / "dave.p12").read_bytes(), b"s3cret")


@pytest.mark.parametrize("data", [b"", b"\n", b"\nsecond line\n"])
def test_cli_empty_password_file_writes_nothing(tmp_path, capsys, data):
    d = tmp_path / "pki"
    helao_ca.init_ca(d)
    f = _pwfile(tmp_path, data)
    assert helao_ca.main(["client", str(d), "dave", "--p12-password-file", str(f)]) == 1
    assert "empty" in capsys.readouterr().err
    assert not any((d / f"dave.{ext}").exists() for ext in ("pem", "key", "p12"))


@pytest.mark.skipif(os.name != "posix", reason="POSIX mode bits")
def test_cli_group_readable_password_file_is_refused(tmp_path, capsys):
    d = tmp_path / "pki"
    helao_ca.init_ca(d)
    f = _pwfile(tmp_path, b"pw\n", 0o640)
    assert helao_ca.main(["client", str(d), "dave", "--p12-password-file", str(f)]) == 1
    assert "chmod 600" in capsys.readouterr().err
    assert not (d / "dave.pem").exists()


def test_cli_missing_password_file_exits_1(tmp_path, capsys):
    d = tmp_path / "pki"
    helao_ca.init_ca(d)
    missing = str(tmp_path / "nope")
    assert (
        helao_ca.main(["client", str(d), "dave", "--p12-password-file", missing]) == 1
    )
    assert not (d / "dave.pem").exists()


def test_password_file_utf8_bom_is_skipped(tmp_path):
    f = _pwfile(tmp_path, "﻿pässwort\n".encode("utf-8"))
    assert helao_ca.read_password_file(f) == "pässwort".encode("utf-8")


def test_utf16_password_file_is_refused(tmp_path, capsys):
    d = tmp_path / "pki"
    helao_ca.init_ca(d)
    f = _pwfile(tmp_path, "pw\r\n".encode("utf-16"))  # PowerShell 5.1 `echo pw > f`
    assert helao_ca.main(["client", str(d), "dave", "--p12-password-file", str(f)]) == 1
    assert "UTF-8" in capsys.readouterr().err
    assert not (d / "dave.pem").exists()


def test_p12_and_password_file_are_exclusive(tmp_path):
    f = _pwfile(tmp_path, b"pw\n")
    with pytest.raises(SystemExit):
        helao_ca.main(
            ["client", str(tmp_path), "d", "--p12", "--p12-password-file", str(f)]
        )
