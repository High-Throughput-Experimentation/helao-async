# Shared interface contract for the TLS plans (all 5 phases)

Spec: /mnt/STORAGE/repos/helao/helao-async/docs/superpowers/specs/2026-12-11-tls-encryption-design.md

Every plan uses these exact names. Phase 1 creates them; phases 2-5 consume them
and must not redefine or rename them.

## helao/helpers/tls.py (phase 1)

```python
class TlsConfigError(RuntimeError): ...

@dataclass(frozen=True)
class TlsSettings:
    ca: pathlib.Path
    cert: pathlib.Path
    key: pathlib.Path

def tls_settings() -> TlsSettings | None
    # Env HELAO_TLS_CA / HELAO_TLS_CERT / HELAO_TLS_KEY: all three set -> use them;
    # partial set -> TlsConfigError naming the missing var(s).
    # Else helao.helpers.config_loader.CONFIG (module global dict, may be None)
    # key "tls" -> {"ca","cert","key"}; relative paths resolve against CONFIG["root"].
    # None means TLS off. Result cached; reset_tls_cache() clears it.
def reset_tls_cache() -> None
def tls_enabled() -> bool
def server_context() -> ssl.SSLContext        # PROTOCOL_TLS_SERVER, min TLSv1_2,
                                              # CERT_REQUIRED, CA loaded, chain loaded
def client_context() -> ssl.SSLContext | None # create_default_context(cafile=ca),
                                              # check_hostname True, chain loaded; None if off
def uvicorn_kwargs() -> dict                  # ssl_certfile, ssl_keyfile, ssl_ca_certs,
                                              # ssl_cert_reqs=ssl.CERT_REQUIRED; {} if off
def requests_kwargs() -> dict                 # {"verify": str(ca), "cert": (str(cert), str(key))}; {} if off
def http_url(host: str, port: int, path: str = "") -> str   # "https://h:p/path" or "http://..."
def ws_url(host: str, port: int, path: str = "") -> str     # "wss://..." or "ws://..."
    # path: "" or starting with "/"; a path without leading "/" gets one added.
```

Contexts are cached per settings (functools.cache keyed on TlsSettings) so
repeated calls are cheap; reset_tls_cache() clears those caches too.

`HelaoConfig` gains `tls: Optional[TlsConfig] = None` where
`TlsConfig(BaseModel): ca: str; cert: str; key: str`.

## helao/helpers/helao_ca.py (phase 1)

CLI `python -m helao.helpers.helao_ca {init,server,client,list} ...` per spec section 1.
File layout in <dir>: `ca.pem`, `ca.key`, `<name>.pem`, `<name>.key`, `<name>.p12`.
Library function used by tests of later phases (throwaway CA in tmp_path):

```python
def init_ca(dir: pathlib.Path, *, days: int = 3650) -> None
def issue_server(dir: pathlib.Path, name: str, sans: list[str], *, days: int = 730) -> tuple[pathlib.Path, pathlib.Path]   # (cert, key)
def issue_client(dir: pathlib.Path, name: str, *, days: int = 730, p12_password: bytes | None = None) -> tuple[pathlib.Path, pathlib.Path]
```

`issue_server` always adds `localhost` and `127.0.0.1` SANs.

## Test fixture (phase 1) — helao/core/tests/tls_fixtures.py

```python
def make_pki(tmp_path) -> dict   # {"dir", "ca", "server_cert", "server_key",
                                 #  "client_cert", "client_key",
                                 #  "foreign_client_cert", "foreign_client_key"}
                                 # server SANs: localhost, 127.0.0.1; foreign_* from a 2nd CA
def tls_env(monkeypatch, pki) -> None  # sets HELAO_TLS_* to the server cert/key + ca,
                                       # calls reset_tls_cache()
```

## Launch checks (phase 1)

`helao/helpers/tls.py`: `def check_launch(cfg: dict) -> list[str]` returns error
strings (empty = ok) and logs the <30-day warning. `launch.py` calls it when
`cfg.get("tls")` and aborts on any error.

## Pooled HTTP clients (phase 2) — helao/helpers/dispatcher.py

```python
async def get_http_client(timeout: httpx.Timeout) -> httpx.AsyncClient  # per (running loop, timeout)
def get_sync_http_client(timeout: httpx.Timeout) -> httpx.Client        # per (thread, timeout)
```
Closed by existing `aclose_all_rpc_clients()` / `close_all_sync_rpc_clients()`.
Callers must NOT use `async with` on the returned client.

## Phase boundaries

1. tls.py, helao_ca.py, config field, launch checks, fixtures, `cryptography` dep (pixi.toml + conda files; test_env_parity).
2. uvicorn/Bokeh/plate-aligner servers; httpx/websockets/requests clients via tls helpers; pooled clients; AST guard test; hte sample_vis change (hte repo).
3. ZMQ CURVE: RPCDispatcher server side, `/_rpc_enroll`, `rpc_connect`, client re-enroll on timeout. Uses get_http_client/get_sync_http_client for enrollment.
4. Reflex: --backend-host 127.0.0.1, TLS frontend, HTTP+WS relay, URL env vars, bundle-stamp check, runner feed loopback.
5. goldentls config (test deployment), port probe, Playwright, sequence e2e, latency gate, docs/tls.md, CLAUDE.md section, README Params.
