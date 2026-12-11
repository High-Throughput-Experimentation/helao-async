"""tls.py: settings resolution, contexts, kwargs and URL helpers.

Spec: docs/superpowers/specs/2026-12-11-tls-encryption-design.md, sections 1, 2, 6.
"""

import ssl
import subprocess
import sys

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


def test_config_without_tls_key_is_off(monkeypatch):
    monkeypatch.setattr(config_loader, "CONFIG", {"root": "/r", "servers": {}})
    assert tls.tls_settings() is None
    assert tls.http_url("h", 1) == "http://h:1"


@pytest.mark.parametrize("value", [None, {}, "", [], False])
def test_present_but_empty_tls_is_an_error_not_off(monkeypatch, value):
    monkeypatch.setattr(config_loader, "CONFIG", {"root": "/r", "tls": value})
    with pytest.raises(tls.TlsConfigError, match="present but empty"):
        tls.tls_settings()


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
        {
            "root": "/r",
            "tls": {"ca": "/c/ca.pem", "cert": "/c/h.pem", "key": "/c/h.key"},
        },
    )
    tls_env(monkeypatch, pki)
    settings = tls.tls_settings()
    assert settings is not None and settings.cert == pki["server_cert"]


@pytest.mark.parametrize(
    "present", [("HELAO_TLS_CA",), ("HELAO_TLS_CA", "HELAO_TLS_KEY")]
)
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
    pki = make_pki(tmp_path)
    monkeypatch.setenv("HELAO_TLS_CA", str(pki["ca"]))
    monkeypatch.setenv("HELAO_TLS_CERT", str(tmp_path / "gone-cert.pem"))
    monkeypatch.setenv("HELAO_TLS_KEY", str(pki["server_key"]))
    with pytest.raises(tls.TlsConfigError) as exc:
        tls.client_context()
    msg = str(exc.value)
    assert str(tmp_path / "gone-cert.pem") in msg
    assert str(pki["ca"]) not in msg and str(pki["server_key"]) not in msg


def test_encrypted_key_fails_without_prompting(tmp_path, monkeypatch):
    from cryptography.hazmat.primitives import serialization

    pki = make_pki(tmp_path)
    key = serialization.load_pem_private_key(
        pki["server_key"].read_bytes(), password=None
    )
    enc = tmp_path / "enc.key"
    enc.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.BestAvailableEncryption(b"pw"),
        )
    )
    monkeypatch.setenv("HELAO_TLS_CA", str(pki["ca"]))
    monkeypatch.setenv("HELAO_TLS_CERT", str(pki["server_cert"]))
    monkeypatch.setenv("HELAO_TLS_KEY", str(enc))
    with pytest.raises(tls.TlsConfigError, match="needs an unencrypted key"):
        tls.server_context()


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
    cfg = HelaoConfig.model_validate(
        {**base, "tls": {"ca": "a", "cert": "b", "key": "c"}}
    )
    assert cfg.tls == TlsConfig(ca="a", cert="b", key="c")
    assert HelaoConfig.model_validate(base).tls is None
    with pytest.raises(ValidationError):
        HelaoConfig.model_validate({**base, "tls": {"ca": "a"}})


def test_importing_tls_does_not_load_cryptography():
    code = (
        "import sys; import helao.helpers.tls; "
        "sys.exit(1 if 'cryptography' in sys.modules else 0)"
    )
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0
