# Opt-in TLS for helao server communications — design

Date: 2026-12-11. Branch: `unstable`.

## Goal

Encrypt and authenticate every helao network listener a LAN client can reach,
as an opt-in mode. With the mode off, helao behaves exactly as it does today.
External users on private networks need not change anything.

Threats addressed:

1. Passive sniffing on the lab LAN (parameters, data, credentials in transit).
2. An active LAN attacker who sends commands to a station: dispatching actions,
   starting or stopping the orchestrator, pressing E-STOP.
3. Operator browsers reaching Bokeh and Reflex UIs over plaintext.

Success:

- With `tls:` set in a config, a port probe of the station's LAN address finds
  no plaintext helao listener. Every reachable port refuses a client that has
  no certificate, or one issued by another CA.
- An authenticated client (browser, script, Jupyter, another helao server)
  works as it does today.
- Dispatch latency with TLS on stays within budget (see Testing): at most
  0.5 ms more at p50 and 2 ms more at p99 than with TLS off.
- With no `tls:` block, the full `run_tests.py` sweep fails exactly the same set
  of tests as the baseline.

## Decisions

| Question | Decision |
|---|---|
| Certificate issuer | A private lab CA, created and run with a helao CLI. Browsers run on station PCs the lab controls, so its root can be installed there. |
| Client authentication | Mutual TLS (client certificates) for browsers, scripts, Jupyter and servers. There are no passwords or tokens. |
| Authorization | Any authenticated client is fully trusted. There are no per-user roles. |
| Opt-in | Per config, through a top-level `tls:` block. Off-host clients opt in through env vars. |
| ZMQ RPC | CURVE encryption with ZAP authentication. The CURVE keys are ephemeral and enrolled over mTLS, so the X.509 PKI is the only key material to distribute. |
| Reflex backend | Bound to loopback. The TLS frontend proxies it, because Reflex has no TLS option for its backend. |
| HTTP clients | Pooled, one per event loop and timeout profile, so the TLS handshake is paid once per peer and not once per call. |
| Runners (MicroOrch) | In TLS mode, runner RPC binds `127.0.0.1` without CURVE, and clients skip CURVE for it. Runners are local processes and serve no HTTP, so they cannot offer `/_rpc_enroll`. |
| `HELAO_TLS_*` at launch | `launch.py` strips these vars from every process it spawns and logs that it did. Servers take TLS only from the checked config block. JupyterHub kernels on a station host keep the vars as clients. |
| Jupyter certificate | A separate `jupyter` client cert (clientAuth only), readable by the hub users' group. The host key stays readable only by the service account. |
| TLS-off changes accepted | Pooled httpx with `keepalive_expiry=2.0` s. The Reflex chart relay ignores `HTTP_PROXY`, forwards headers, and uses a 30 s timeout. Both apply in both modes, and the parity sweep still gates. |
| Failed enrollment | Cached for 60 s per peer. Within that window the client goes straight to HTTPS. |

## Current state (2026-12-11)

- No listener uses TLS or authentication. No config has a TLS key.
- Each of the 43 configs puts all of its servers on one host. 23 configs use
  loopback; 20 bind the station hostname and are reachable from the LAN.
- About 30 call sites build `http://`, `ws://` or `tcp://` URLs from
  `servers.<key>.host/port` with the scheme hardcoded.
- The ZMQ RPC ROUTER (`port + 10000`, `helao/helpers/server_api.py:115`) binds
  the config host and falls back to `0.0.0.0` when that bind fails.
- The JSONL log collector already binds `127.0.0.1`.
- The XAFS sidecar (`hte` repo, `servers/xafs/sidecar/xafs_sidecar.py:274`)
  hard-codes `127.0.0.1`, and no config sets a remote `sidecar_host`.
- External APIs and S3 already use HTTPS.
- Installed: uvicorn 0.55 (`ssl_cert_reqs`, `ssl_ca_certs`), Bokeh 3.10
  (`http_server_kwargs["ssl_options"]`), Reflex 0.11 (`reflex run --backend-host`,
  no backend TLS), pyzmq 27.3 / libzmq 4.3.5 (`zmq.has("curve")` is true),
  cryptography 51.0 (transitive only).

## Non-goals

- Device links: robot TCP, Modbus, OPC-UA, vendor SDKs, PDU and camera HTTP.
  They run on a separate instrument network.
- Per-user authorization, login pages, tokens.
- CRL or OCSP. Revocation is done by rotating the CA (see PKI).
- Publicly trusted certificates (InCommon, Let's Encrypt).
- Groups split across hosts. This design does not prevent them, and the planned
  station-to-station link would use the same certificates, but no test
  exercises them.
- Encrypting loopback-only listeners: the log collector, the XAFS sidecar and,
  in TLS mode, the Reflex backend and runner RPC. Local users on a station host are trusted.

## 1. Configuration and PKI

### `tls:` config block

An optional top-level block on `HelaoConfig` (`helao/helpers/config_loader.py`):

```yaml
tls:
  ca: C:\helao_pki\ca.pem          # CA certificate (trust anchor)
  cert: C:\helao_pki\STATION1.pem   # this host's certificate: server AND client
  key: C:\helao_pki\STATION1.key
```

- The block holds paths only, never key material. A relative path resolves
  against the config's `root`.
- If the block is absent, TLS is off and every code path matches today's.
- One certificate per **host**, shared by all servers in the group. Its SANs
  cover every `host` value in the config plus `localhost` and `127.0.0.1`, so
  calls inside the group verify.
- Clients always verify hostnames.

### Off-host clients

A script or Jupyter kernel has no station config with local paths. These env
vars turn TLS on for a client process. `launch.py` removes them before it
spawns servers, so a server never reads them. Within a client process they take
precedence over any config block:
`HELAO_TLS_CA`, `HELAO_TLS_CERT`, `HELAO_TLS_KEY`. Either all three are set, or
none is. A partial set is an error that names the missing variable.

### `helao_ca` CLI

`python -m helao.helpers.helao_ca`, built on `cryptography`:

| Command | Effect |
|---|---|
| `init <dir>` | CA key and self-signed CA cert (ECDSA P-256, 10 years). The key is written with mode 0600. Prints a reminder to keep the CA directory offline. |
| `server <dir> <name> --san <h> [--san <h> ...]` | Host certificate: 2 years, EKU serverAuth + clientAuth. `localhost` and `127.0.0.1` are always added. |
| `client <dir> <name> [--p12]` | Client certificate (2 years, EKU clientAuth) for a person or Jupyter user. `--p12` also writes a password-protected PKCS#12 bundle for browser import; the password is prompted, never passed as an argument. |
| `list <dir>` | Names, SANs, EKU and expiry dates of the issued certificates. |

The CLI refuses to overwrite an existing key. Revocation means `init` of a new
CA, then reissuing and redistributing every certificate. That is acceptable for
a few stations and users. Add a CRL if the number of users grows.

### Launch checks

`launch.py` runs these before any server starts, when `tls:` is set:

- `ca`, `cert` and `key` exist and parse, and the key matches the cert.
- The cert chains to the CA and has serverAuth and clientAuth.
- The cert has not expired. It logs a warning when it expires within 30 days.
- The SANs cover every server `host` in the config.

Any failure aborts the launch with a message that names the file and the
problem. The launcher banner shows a TLS tag. Each server logs once at startup:
`TLS: mTLS required (CA <subject>, cert expires <date>)`.

## 2. Servers

New module `helao/helpers/tls.py`, the only place that reads TLS settings:

- `tls_settings() -> TlsSettings | None`: the resolved CA, cert and key paths
  from env vars, else from the loaded config. `None` means TLS is off.
- `server_context() -> ssl.SSLContext`: minimum TLS 1.2, `CERT_REQUIRED`, CA
  loaded, cert chain loaded.
- `client_context() -> ssl.SSLContext | None`: `ssl.create_default_context`
  with the CA as the only trust anchor, hostname check on, client cert chain
  loaded.
- `uvicorn_kwargs() -> dict`: `ssl_certfile`, `ssl_keyfile`, `ssl_ca_certs`,
  `ssl_cert_reqs=ssl.CERT_REQUIRED`, or `{}` when TLS is off.
- `http_url(host, port, path)`, `ws_url(host, port, path)`: `https`/`wss`
  when TLS is on, `http`/`ws` otherwise.
- `requests_kwargs() -> dict`: `verify=<ca>, cert=(<cert>, <key>)`, or `{}`.

Each listener in TLS mode:

| Listener | Change |
|---|---|
| FastAPI action, orchestrator and operator servers (`fast_launcher.py:139`) | `uvicorn.Config(..., **uvicorn_kwargs())`. HTTP, `/ws_*` and `/docs` share the port, so all three require mTLS. |
| Bokeh visualizers (`bokeh_launcher.py:145`) and the plate aligner (`helao/hexagon/app/ui_host.py:64`) | `Server(..., http_server_kwargs={"ssl_options": server_context()})`. `allow_websocket_origin` is unchanged, because the origin check does not depend on the scheme. |
| ZMQ RPC ROUTER (`helao/helpers/server_api.py:115`) | CURVE server; see section 3. Binds the config host as today. The `0.0.0.0` fallback stays, with its warning, because the socket rejects peers that are not enrolled. |
| Reflex frontend and backend | Section 4. |
| Log collector | No change (already `127.0.0.1`). |

A client with no certificate, or a certificate from another CA, fails during
the TLS handshake, before any helao code runs. Browsers show their own
"certificate required" error.

## 3. Clients

### HTTP and WebSocket

| Client | Change |
|---|---|
| httpx in `helao/helpers/dispatcher.py` and `helao/helpers/yml_tools.py` | `_ssl_context()` returns `client_context()` when TLS is on. URLs come from `http_url`. The per-call clients become pooled clients (see below). |
| `websockets` in `helao/helpers/ws_utils.py` (`WsSyncClient`, `WsSubscriber`) | `ssl=client_context()` with `ws_url`. |
| Direct `websockets.connect` in `hte`'s `servers/sample/bokeh/sample_vis.py:333` | Moves to `WsSubscriber`, or gets the same `ssl=` kwarg. The change is committed in the `hte` repo. |
| `requests` in `launch.py` (shutdown, status, attach, hot-reload) | `**requests_kwargs()` and `http_url`. These are rare control calls, so they stay per-call. |
| `ActionModel.url` (`helao/core/models/action.py:184`), Bokeh `/docs` links (15 sites) | `http_url`. |
| Runner feed (`helao/core/runners/micro_orch.py`, `runner_feed.py`) | Posts to `http://127.0.0.1:<port+1>`, because the Reflex backend is loopback in TLS mode and runners are local processes. With TLS off the target is unchanged. |
| Private-deployment call sites | Converted in their own repos to the same helpers. |

### Pooled httpx clients

Today the dispatcher opens a new httpx client for each call
(`dispatcher.py:263`, `:398`, `:533`, `:569`). With TLS on, each call would pay
a TCP and TLS handshake. Instead:

- Keep one `httpx.AsyncClient` per (running event loop, timeout profile),
  cached the same way `_get_rpc_client` caches RPC clients
  (`dispatcher.py:142`). Use one sync `httpx.Client` per (thread, timeout
  profile).
- `aclose_all_rpc_clients` and `close_all_sync_rpc_clients` also close these
  clients.
- Pooling applies in both modes, so there is a single code path. The TLS-off
  parity sweep covers it.
- After a peer restarts, a pooled keep-alive connection may be stale. The
  dispatcher's existing retry loop handles it, and a test restarts the peer
  between two calls.

### ZMQ RPC with CURVE

Server side (`helao/core/rpc/zmq_rpc.py` `RPCDispatcher`, wired from
`server_api.py`):

- At startup, each server generates a CURVE keypair in memory with
  `zmq.curve_keypair()`. The keypair is never written to disk.
- The ROUTER sets `curve_server=True` and `curve_secretkey`.
- A `zmq.auth.asyncio.AsyncioAuthenticator` with
  `configure_curve_callback` admits only public keys in the enrolled
  allow-set. The allow-set lives in memory, is capped at 1024 keys and evicts
  the least recently used key.
- New FastAPI route `POST /_rpc_enroll`, registered only when TLS is on.
  - Request: `{"client_pub": "<z85>"}`.
  - Effect: adds the key to the allow-set.
  - Response: `{"server_pub": "<z85>"}`.
  - The route is reachable only over mTLS, and is excluded from the
    POST-route auto-registration that exposes routes over RPC
    (`server_api.py:61`).

Client side. The six `tcp://` builders (`zmq_rpc.py`, `server_api.py`,
`helao/ui/reflex/runner_registry.py`, `micro_orch.py`) go through one
`rpc_connect(sock, host, port)`. When TLS is on, it does this:

1. Uses one process-wide ephemeral keypair.
2. Looks up `server_pub` for `(host, port)` in a per-process cache. On a miss,
   it enrolls with `POST https://host:port/_rpc_enroll` using the pooled
   client.
3. Sets `curve_serverkey`, `curve_publickey` and `curve_secretkey`, then
   connects.
4. On an RPC timeout, drops the cache entry. The dispatcher's existing HTTPS
   fallback serves that call, and the next call enrolls again. This covers a
   server restart, which changes the server key. The sync REQ client already
   resets its socket on timeout (`_reset_socket`).

RPC clients are cached per peer with persistent sockets, so the CURVE
handshake and the enrollment each happen once per process and peer. After
that, each message costs only symmetric crypto.

### Regression guard

A test sweeps the AST in the style of `helao/core/tests/test_palette.py`. It
fails on any f-string or string literal that starts with `http://`, `ws://` or
`tcp://` outside `tls.py`, the log collector and an explicit allow-list. The
allow-list holds device drivers, external APIs and loopback-only targets, each
with a reason. Without the guard, new call sites would stay plaintext without
anyone noticing.

## 4. Reflex

In TLS mode:

1. **Backend on loopback.** The backend spawn (`reflex_launcher.py:683`) adds
   `--backend-host 127.0.0.1`. `port + 1` is never on the LAN.
2. **The frontend is the only TLS origin.** `_serve_frontend` passes
   `**uvicorn_kwargs()` to `uvicorn.run`.
3. **The frontend relays the backend.** `_buffer_proxy` (`reflex_launcher.py:408`)
   grows into a general relay to `http://127.0.0.1:<port+1>`:
   - HTTP: Reflex backend prefixes (`/_event` polling, `/_upload`, `/ping`,
     `/_health`) and helao's backend routes (chart buffer, runners). The relay
     forwards method, query, body and headers through the pooled client.
   - WebSocket `/_event`: a bidirectional frame relay between the browser
     socket and a `websockets` client socket to the backend.
   - A route-coverage test fails if any route registered on the backend is
     missing from the relay's prefix list.
   - `StaticFiles` stays mounted last.
4. **Same-origin URLs.** `HELAO_REFLEX_API_URL` and `REFLEX_DEPLOY_URL`
   (`reflex_launcher.py:301-306`) both become `https://host:port`.
5. **Bundle stamp.** First check whether the exported bundle bakes `api_url`
   at build time. If it does, the TLS mode becomes part of the bundle stamp,
   so a station never serves a plain-mode bundle in TLS mode. Follow
   `helao/ui/reflex/CLAUDE.md`.

With TLS off, the backend keeps its current bind and the browser talks to
`port + 1` directly, as today. The relay keeps only the chart-buffer route.

## 5. Error handling

- A config or env TLS error (missing file, bad key, partial env set, SAN
  mismatch, expired cert) aborts the launch, or the client process at first
  use, with a message that names the file and the problem.
- A client that hits `ssl.SSLCertVerificationError` or a handshake failure
  re-raises with a hint: which CA it trusted, which host it called, and whether
  a client cert was loaded.
- Failed enrollment (HTTP error over mTLS): the call falls back to HTTPS, and
  the error is logged once per peer, not once per call.
- Handshake failures on the server side keep uvicorn's and Tornado's default
  logging. helao adds no per-connection log line, so a port scan cannot flood
  the JSONL log.

## 6. Testing

Every test is a pytest file that `run_tests.py` runs in its own process, binds
`127.0.0.1` on ephemeral ports, and builds a throwaway CA in `tmp_path`.

**Unit**

- `tls.py`: context flags (`CERT_REQUIRED`, minimum TLS 1.2, hostname check);
  env vars over config; partial env set is an error; TLS off yields `{}`,
  `None` and `http`/`ws`.
- `helao_ca`: init, server and client issue, `.p12`. Assert the chain
  verifies, SANs are present, EKUs are correct (a client cert is rejected as a
  server cert), the CA key has mode 0600 on POSIX, and overwrite is refused.
- Launch checks: expired cert, missing key, key-cert mismatch, SAN gap, foreign
  CA. Each aborts with its message.

**Integration.** Each listener faces three clients. A client with no cert and a
client whose cert comes from a foreign CA must both fail the handshake. A
client with a good cert must succeed.

- FastAPI action host: HTTP POST, `/ws_status`, `/docs`.
- Bokeh `Server` with `ssl_options`.
- ZMQ RPC:
  - A client that has not enrolled gets no reply, and the dispatcher falls
    back to HTTPS.
  - An enrolled client gets replies.
  - After a server restart, the client enrolls again.
  - `/_rpc_enroll` is not reachable over RPC.
- Pooled httpx: the peer restarts between two calls, and both calls succeed.
- Reflex relay: HTTP and `/_event` WS through the TLS frontend to a stub
  backend; the route-coverage test.

**Guards**

- The AST sweep from section 3.
- TLS-off parity: run the full `run_tests.py` sweep before and after, keeping
  the baseline in the job dir. The failing set must be identical.
- `test_env_parity.py` passes with `cryptography` declared in `pixi.toml` and
  the conda files.

**End to end.** Uses a new `goldentls` config in the `test` deployment, with
sim action servers, orchestrator, Bokeh visualizer and Reflex. The CA is
generated at test start.

- Port probe: every port the config implies (`port`, `port + 1`,
  `port + 1000`, `port + 10000`, `log_port`), probed on the LAN address. Each
  port must refuse plaintext and refuse a TLS client with no cert, or not be
  bound on the LAN address.
- Headless Playwright with `clientCertificates`: a Bokeh page and the Reflex
  `/group` page load and show live updates.
- One sequence runs through the orchestrator to completion.

**Latency gate.** Uses `goldentls`, run with TLS off and with TLS on: 1000
calls of SIM's private `get_status` route, measured at p50 and p99. The route
is mirrored over RPC and writes nothing, so the gate measures transport only.

- Pass: TLS-on p50 is at most 0.5 ms above TLS-off, and TLS-on p99 is at most
  2 ms above TLS-off.
- The ZMQ path must carry every dispatch, so the HTTPS-fallback count must be
  0.
- A failure blocks rollout.

## 7. Docs and rollout

- New `docs/tls.md`, an operator guide covering:
  - `helao_ca` usage.
  - Where to keep the CA directory.
  - Key-file ACLs on Windows, where mode 0600 does not apply.
  - Importing the root and the `.p12`: OS store for Chrome and Edge, its own
    store for Firefox.
  - Jupyter env vars.
  - Expiry and CA rotation.
- A short "TLS (opt-in)" section in `CLAUDE.md` that points to `docs/tls.md`.
- The server READMEs' `## Params` sections document the `tls:` block.
- `cryptography` is declared in `pixi.toml` and the conda files.

Rollout order:

1. `goldentls` on the dev workstation.
2. One low-risk station, together with its operator browsers and the Jupyter
   users that reach it.
3. Other stations, one at a time.

A station with `tls:` rejects every plaintext caller, so each station's
off-host clients must be ready before its config changes.

## 8. Implementation phases

Each phase can ship on its own. TLS-off parity holds after every phase.

1. `tls.py`, the `helao_ca` CLI, the `tls:` config block, launch checks, and
   the `cryptography` dependency.
2. HTTP and WebSocket servers and clients, pooled httpx clients, and the AST
   guard.
3. ZMQ CURVE, `/_rpc_enroll` and `rpc_connect`.
4. Reflex: loopback backend, TLS frontend, relay.
5. `goldentls` end to end, the latency gate, docs.
