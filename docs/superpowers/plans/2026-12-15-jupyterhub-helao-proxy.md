# JupyterHub helao proxy Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A JupyterHub service on hte-note-01 that holds the only client cert
and proxies hub-authenticated browsers (Reflex UIs) and notebooks
(`HelaoOperator`) to the helao servers of every TLS deployment.

**Architecture:**
- A self-contained tornado app, `helao/hub/`, runs as a JupyterHub managed
  service. It imports no other helao module, so it runs under the hub's python.
- Stations build and serve a second Reflex bundle with a path prefix, picked by
  an `X-Helao-Proxy` header.
- `HelaoOperator` gets a token mode that calls the proxy instead of the station.

**Tech Stack:** Python, tornado 6.6 (hub env), jupyterhub 5.5.5
`jupyterhub.services.auth`, pyyaml, Reflex 0.11.0, uvicorn/starlette (station
launcher), httpx (notebook client), pytest.

**Spec:** `docs/superpowers/specs/2026-12-15-jupyterhub-helao-proxy-design.md`

## Global Constraints

- Service name `helao`; URL root `/services/helao`. Public base
  `https://hte-note-01.caltech.edu/services/helao`.
- Route shape: `/services/helao/<deployment>/<SERVER>/<rest>` forwards to
  `https://<host>:<port>/<rest>`. `<deployment>` is the config file stem (e.g.
  `eche10`), the same as the launcher's `config_prefix`.
- `helao/hub/*` imports only stdlib, tornado, yaml and jupyterhub, never other
  `helao.*` modules. It runs under `/opt/tljh/hub/bin/python`.
- Header names, verbatim:
  - `X-Helao-Proxy: 1` is added by the proxy on UI routes only;
  - `Authorization: token <t>` carries notebook auth.
- Strip before forwarding: every hub cookie (`jupyterhub-*`), `Authorization`,
  and the `token` query parameter.
- Proxy cert `hte-note-01-proxy` (clientAuth, PEM) at
  `/etc/helao_pki/hte-note-01-proxy.{pem,key}`, key `0600 helao-proxy`.
- Registry `/etc/helao-proxy/deployments.yml`. Only configs with a `tls:` block
  are accepted; servers on `localhost`/`127.0.0.1` are skipped.
- Config key `tls.hub_proxy` (optional string). Unset means no change anywhere.
- Notebook env `HELAO_HUB_PROXY`; token from `JUPYTERHUB_API_TOKEN`.
- The local Reflex UI URL and bundle stay byte-identical when `tls.hub_proxy` is
  unset or the prefix is empty.
- A failed proxied-bundle build never stops the station UI. Proxied static
  requests then get 503.
- Never write a key, `.p12` or password into the repo, a log or chat. Never
  `cat` a key.
- Executors: no `git push`, and nothing on note1 or a station without the
  owner's go-ahead for that step.

## Review Focus

1. A long-lived Reflex `/_event` websocket through the proxy survives minutes
   idle and closes cleanly when either side closes. Test: Task 3
   `test_ws_relay_idle_and_close`.
2. A browser on a non-canonical host (`10.231.100.179`, short name) gets a
   redirect, not a page that connects forever. Test: Task 4
   `test_non_canonical_host_redirects`.
3. Percent-encoded traversal (`%2e%2e`, `%2F`) in `<rest>` never escapes the
   station root path. Test: Task 3 `test_encoded_traversal_rejected`.
4. A station that is down returns a clear 502 naming the deployment and server,
   not a hang. Test: Task 3 `test_upstream_down_502`.
5. An orchestrator call that takes ~60 s completes through the proxy. Test:
   Task 3 `test_slow_upstream_completes` (upstream sleeps past tornado's default
   20 s request timeout).

---

### Task 1: Spike: Reflex prefix export and hub XSRF (throwaway)

**Files:**
- Modify: `docs/superpowers/specs/2026-12-15-jupyterhub-helao-proxy-design.md`
  (append "Spike findings"). The spike code itself is not committed.

**Interfaces:**
- Produces findings that Tasks 4 and 5 depend on:
  - **F1:** where `reflex export --frontend-only` with `frontend_path` puts
    files, and whether `index.html`/assets reference `<prefix>/...`.
  - **F2:** whether `rx.redirect("/group")` and `rx.link(href="/...")` get the
    prefix automatically in 0.11.
  - **F3:** whether `/_event` and `/_upload` URLs derive from `api_url`'s path.
  - **F4:** whether JupyterHub 5.5.5 `HubOAuthenticated` rejects a
    cookie-authenticated `fetch` POST and DELETE without `_xsrf`, and which
    override (`check_xsrf_cookie`) lets same-origin requests through.

- [ ] **Step 1:** Run F1–F3 in a helao env with node.
  `HELAO_REFLEX_API_URL=https://example/services/helao/goldentls/UI`, plus
  `frontend_path=/services/helao/goldentls/UI` in a scratch copy of
  `rxconfig.py`. Run `python build_reflex_bundle.py goldentls`, then grep the
  export for `"/xy/buffers"`, `"/group"`, `/_event` and asset paths.
- [ ] **Step 2:** Run F4 in a scratch venv with `jupyterhub==5.5.5`. Use a
  minimal service with one `HubOAuthenticated` handler accepting POST and
  DELETE, and drive it with a cookie session and no `_xsrf`. Record the status
  and the smallest override that passes only when `Sec-Fetch-Site:
  same-origin` (or Origin matches Host).
- [ ] **Step 3:** Append F1–F4 to the spec as "Spike findings" and commit.

```bash
git add docs/superpowers/specs/2026-12-15-jupyterhub-helao-proxy-design.md
git commit -m "docs(hub-proxy): spike findings on reflex frontend_path and hub xsrf"
```

### Task 2: Deployment registry

**Files:**
- Create: `helao/hub/__init__.py` (empty), `helao/hub/registry.py`
- Test: `helao/core/tests/test_hub_registry.py`

**Interfaces:**
- Produces:
  - `Target = NamedTuple("Target", [("host", str), ("port", int)])`
  - `load_registry(path: str) -> dict[str, dict[str, Target]]`, mapping
    deployment to `{SERVER: Target}`
  - Registry file format:

```yaml
checkout: /srv/scratch/repos/helao-async
deployments:
  eche10: helao/deploy/hte/configs/eche10.yml
```

- [ ] **Step 1: Write failing tests**
  - `test_loads_tls_config`: a tmp config with `tls:` and servers ORCH
    `hte-x.htejcap.caltech.edu:8001` and UI `:5110` gives
    `reg["x"]["ORCH"] == Target("hte-x.htejcap.caltech.edu", 8001)`.
  - `test_rejects_config_without_tls`: raises `ValueError` naming the file.
  - `test_skips_loopback_servers`: servers on `localhost` and `127.0.0.1` are
    absent.
  - `test_missing_config_file_names_deployment`: raises `FileNotFoundError`
    naming the deployment.
- [ ] **Step 2:** Run
  `python -m pytest helao/core/tests/test_hub_registry.py -q`. Expected: FAIL
  (module missing).
- [ ] **Step 3:** Implement `load_registry` with `yaml.safe_load`. Relative
  config paths resolve against `checkout`.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(hub): deployment registry for the helao hub proxy`.

### Task 3: Proxy forwarding core (auth injected)

**Files:**
- Create: `helao/hub/proxy.py`
- Test: `helao/core/tests/test_hub_proxy.py`. Its fixture uses
  `helao.helpers.helao_ca` (`init_ca`, `issue_server`, `issue_client`) to make
  a tmp CA, a server cert for `127.0.0.1`/`localhost`, and a proxy client cert.
  It runs a fake mTLS upstream (tornado, `CERT_REQUIRED`) that echoes method,
  path, query, headers and body, and offers an echo websocket.

**Interfaces:**
- Consumes: `load_registry`, `Target` (Task 2).
- Produces:
  - `split_route(path: str) -> tuple[str, str, str]`, returning
    `(deployment, server, rest)`. `rest` always starts with `/`. Raises
    `ValueError` on `..` segments (checked after percent-decoding) or an empty
    deployment or server.
  - `forward_headers(headers: dict, *, ui: bool, origin: str) -> dict`. It drops
    `Cookie` entries named `jupyterhub-*`, `Authorization`, `Host` and
    hop-by-hop headers. When `ui` is true it adds `X-Helao-Proxy: 1` and sets
    `Origin` to `origin`.
  - `strip_token(query: str) -> str`
  - `upstream_ssl_context(ca: str, cert: str, key: str) -> ssl.SSLContext`
  - `make_app(registry, ssl_ctx, *, prefix="/services/helao",
    get_user=None, canonical_host=None) -> tornado.web.Application`.
    `get_user(handler) -> str | None` is the auth hook: tests pass a stub, and
    Task 4 passes the hub one.

- [ ] **Step 1: Write failing tests**
  - `test_split_route`: `"/eche10/UI/_event/x"` gives
    `("eche10", "UI", "/_event/x")`; `"/eche10/ORCH"` gives
    `("eche10", "ORCH", "/")`.
  - `test_encoded_traversal_rejected`: `"/eche10/UI/%2e%2e/x"` and
    `"/eche10/UI/a/../../b"` raise `ValueError`. Via the app they return 404.
  - `test_forward_headers_strips_credentials`: hub cookie and `Authorization`
    are gone, and a non-hub cookie is kept.
  - `test_ui_route_adds_proxy_header_and_origin`: the echo upstream sees
    `X-Helao-Proxy: 1` and `Origin: https://127.0.0.1:<port>`. An `ORCH` route
    sees neither.
  - `test_post_body_and_query_forwarded`: a 10 MB POST to
    `/x/ORCH/start?token=abc&a=1` arrives with the same body and `a=1`, and
    without `token`.
  - `test_unknown_deployment_or_server_404`
  - `test_unauthenticated_403`: `get_user` returns `None` for an API request.
  - `test_client_cert_presented`: the upstream rejects a context without the
    cert. The proxy succeeds.
  - `test_upstream_down_502`: the body names deployment and server.
  - `test_slow_upstream_completes`: the upstream sleeps 25 s and the proxy
    returns 200.
  - `test_ws_relay_idle_and_close`: echo works both ways after 30 s idle. A
    close from the upstream closes the client side, and vice versa.
- [ ] **Step 2:** Run
  `python -m pytest helao/core/tests/test_hub_proxy.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement in `helao/hub/proxy.py`.
  - One handler serves HTTP and websocket upgrades.
  - Use `tornado.httpclient.AsyncHTTPClient` (curl-less) with
    `ssl_options=ssl_ctx`, `request_timeout=None` and
    `connect_timeout=10`. Stream the response through `streaming_callback`.
  - Use `tornado.websocket.websocket_connect` for upgrades.
  - Log one line per request on logger `helao.hub`:
    `user dep server method rest status ms`.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(hub): mTLS forwarding core for the helao hub proxy`.

### Task 4: JupyterHub auth, canonical host, service entry point

**Files:**
- Modify: `helao/hub/proxy.py` (add `hub_get_user`, `main`)
- Create: `helao/hub/__main__.py` (calls `main()`)
- Test: `helao/core/tests/test_hub_auth.py`. It starts with
  `pytest.importorskip("jupyterhub")` and is run in the hub env on note1, or in
  a scratch venv with `jupyterhub==5.5.5`.

**Interfaces:**
- Consumes: `make_app` (Task 3); F4 (Task 1).
- Produces:
  - `main(argv=None) -> int`. CLI:
    `python -m helao.hub --registry PATH --ca PATH --cert PATH --key PATH --port N --canonical-host hte-note-01.caltech.edu`.
    The OAuth callback is at `/services/helao/oauth_callback`.

- [ ] **Step 1: Write failing tests**
  - `test_token_auth_accepts_valid_token`: `HubAuth` is patched so
    `user_for_token` returns `{"name": "alice"}`. A request with
    `Authorization: token t` reaches the upstream, and the log line has `alice`.
  - `test_browser_without_session_redirects_to_login`: a GET with
    `Accept: text/html` gets 302 to the hub login.
  - `test_api_without_auth_403`
  - `test_same_origin_fetch_post_passes_xsrf`: cookie auth with
    `Sec-Fetch-Site: same-origin` passes, and a cross-site POST gets 403 (per
    F4).
  - `test_non_canonical_host_redirects`: `Host: 10.231.100.179` gets 301 to
    `https://hte-note-01.caltech.edu/services/helao/...`, path and query kept.
- [ ] **Step 2:** Run
  `python -m pytest helao/core/tests/test_hub_auth.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement `hub_get_user` (`HubOAuth` cookie, else `HubAuth`
  token), the F4 XSRF override, the canonical redirect and `main`.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(hub): hub auth and service entry point`.

### Task 5: Prefixed Reflex bundle (build side)

**Files:**
- Modify:
  - `helao/helpers/config_loader.py:246-248`: add
    `hub_proxy: Optional[str] = None` to `TlsConfig`
  - `helao/helpers/reflex_urls.py`: add `hub_api_url`
  - `helao/ui/reflex/_app/rxconfig.py:21-26`: add
    `frontend_path=os.environ.get("HELAO_REFLEX_FRONTEND_PATH", "")`
  - `reflex_bundle.py`: `bundle_dir`/`install_dir`/`stamp_path`/
    `resolve_bundle`/`build_bundle` gain `variant: str = ""`
  - `build_reflex_bundle.py`: add the `--hub` flag
  - `helao/ui/reflex/xy_component.py:59,820`: buffer fetches use the bundle's
    prefix
  - `helao/ui/reflex/app.py:350`: `server_links`
  - `runners.py:422` and the `app.py` nav links, only if F2 says they are not
    auto-prefixed
- Test: `helao/core/tests/test_reflex_bundle.py` (extend),
  `helao/core/tests/test_reflex_urls.py` (extend)

**Interfaces:**
- Consumes: F1–F3.
- Produces:
  - `hub_api_url(hub_proxy: str, config_prefix: str, server_key: str) -> str`,
    e.g. `"https://hte-note-01.caltech.edu/services/helao/eche10/UI"`, with a
    trailing `/` on `hub_proxy` tolerated.
  - `variant == "hub"` installs into `<bundle_dir>_hub` with its own stamp.
    `build_bundle(..., variant="hub")` sets `HELAO_REFLEX_API_URL` to the hub
    URL and `HELAO_REFLEX_FRONTEND_PATH` to its path.
  - The backend route stays `/xy/buffers`. Only the browser-side fetch gains
    the prefix, written into the xy client asset at build time
    (`copy_client_asset`), because one backend serves both bundles.
  - `server_links(world_cfg)` returns `([], [])` when
    `HELAO_REFLEX_FRONTEND_PATH` is non-empty.

- [ ] **Step 1: Write failing tests**
  - `test_hub_api_url`: covers the value above and a trailing slash.
  - `test_variant_paths_distinct`: `install_dir(..., variant="hub")` ends in
    `_hub`, and `stamp_path` differs.
  - `test_stale_hub_does_not_stale_local`: a hub stamp mismatch leaves the
    local `resolve_bundle` at `source == "config"`.
  - `test_local_build_env_unchanged`: `build_bundle` with `variant=""` passes
    no `HELAO_REFLEX_FRONTEND_PATH` (mock `_run`).
  - `test_xy_asset_prefix`: `copy_client_asset` with a frontend path writes a
    client that fetches `"<prefix>/xy/buffers/"`. Without one, the file is
    byte-identical to today's.
  - `test_server_links_hidden_in_hub_bundle`
  - `test_tls_config_accepts_hub_proxy`
- [ ] **Step 2:** Run
  `python -m pytest helao/core/tests/test_reflex_bundle.py helao/core/tests/test_reflex_urls.py -q`.
  Expected: new tests FAIL.
- [ ] **Step 3:** Implement the changes listed under Files and Interfaces.
- [ ] **Step 4:** Run the same command, then `python run_tests.py --filter reflex`.
  Expected: all PASS.
- [ ] **Step 5:** Run `python build_reflex_bundle.py goldentls --hub` in a node
  env. Expected: the export references only
  `/services/helao/goldentls/UI/...` paths (grep, as in Task 1).
- [ ] **Step 6:** Commit: `feat(reflex): prefixed hub bundle variant`.

### Task 6: Launcher serves the hub bundle by header

**Files:**
- Modify: `reflex_launcher.py`:
  - `705-714` `frontend_app` gains `hub_bundle_dir: str = ""`;
  - `BackendRelay` gains `hub_app`;
  - after `:919`, resolve or build the hub bundle;
  - `:1057` passes it through.
- Test: `helao/core/tests/test_reflex_launcher_hub.py`

**Interfaces:**
- Consumes: Task 5 `variant="hub"`, `hub_api_url`, `TlsConfig.hub_proxy`.
- Produces:
  - `frontend_app(bundle_dir: str, backend_url: str, tls: bool, hub_bundle_dir: str = "") -> BackendRelay`
  - `resolve_hub_bundle(repo_root, root, config_prefix, server_key, hub_proxy, conf_arg, logger) -> str`
    returns the bundle dir, or `""`. It never calls `sys.exit` and logs the
    build command on failure.

- [ ] **Step 1: Write failing tests** (starlette `TestClient` over
  `frontend_app` with two tmp bundle dirs holding distinct `index.html`):
  - `test_header_selects_hub_bundle`: `X-Helao-Proxy: 1` serves the hub
    `index.html`, and no header serves the local one.
  - `test_no_hub_bundle_503`: with `hub_bundle_dir=""`, a header request for
    a static path gets 503, while relayed routes still go to the backend.
  - `test_relays_shared`: `/runners_busy` with the header still relays.
  - `test_hub_build_failure_does_not_exit`: `build_bundle` raises, and
    `resolve_hub_bundle` returns `""` and logs `build_reflex_bundle.py ... --hub`.
  - `test_unset_hub_proxy_no_change`: `hub_proxy=None` returns `""` without
    calling `build_bundle`.
- [ ] **Step 2:** Run
  `python -m pytest helao/core/tests/test_reflex_launcher_hub.py -q`.
  Expected: FAIL.
- [ ] **Step 3:** Implement. The hub bundle follows the local rules (fresh,
  stale-and-buildable, absent), except that every failure path logs and
  returns `""`.
- [ ] **Step 4:** Run the new tests, then `python run_tests.py --filter reflex`.
  Expected: PASS.
- [ ] **Step 5:** Commit: `feat(reflex): serve hub bundle to X-Helao-Proxy requests`.

### Task 7: HelaoOperator token mode

**Files:**
- Create: `helao/helpers/hub_client.py`
- Modify: `helao/ui/shared/operator/helao_operator.py:25-85`
- Test: `helao/core/tests/test_hub_client.py`

**Interfaces:**
- Produces:
  - `hub_settings() -> tuple[str, str] | None` returns
    `(base_url, token)` from `HELAO_HUB_PROXY` and `JUPYTERHUB_API_TOKEN`, or
    `None` when `HELAO_HUB_PROXY` is unset. It raises `RuntimeError` when the
    proxy is set and the token is missing.
  - `hub_dispatcher(base_url: str, token: str, deployment: str, server_key: str, action: str, params_dict: dict = {}, json_dict: dict = {}) -> tuple[dict, ErrorCodes]`
    POSTs `<base>/<deployment>/<server_key>/<action>`. It mirrors
    `private_dispatcher`'s HTTP fallback (`dispatcher.py:653-680`) for params,
    body, response decoding and `ErrorCodes` mapping. It uses
    `trust_env=False`, `verify=True` (system CAs, so the Let's Encrypt cert
    verifies) and no client cert.
  - `HelaoOperator.__init__` stores
    `self.deployment = Path(self.helao_config["loaded_config_path"]).stem` and
    `self.hub = hub_settings()`. `request` calls `hub_dispatcher` when
    `self.hub` is set, otherwise `private_dispatcher` unchanged.

- [ ] **Step 1: Write failing tests** (`httpx.MockTransport` or monkeypatched
  client):
  - `test_hub_dispatcher_url_and_header`: the request goes to
    `https://h/services/helao/eche10/ORCH/start` with
    `Authorization: token t`.
  - `test_hub_settings_unset_returns_none`
  - `test_hub_settings_missing_token_raises`
  - `test_operator_uses_hub_when_set` / `test_operator_unchanged_when_unset`:
    `private_dispatcher` is never or always called, respectively.
- [ ] **Step 2:** Run
  `python -m pytest helao/core/tests/test_hub_client.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the new tests, then
  `python run_tests.py --filter operator`. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(operator): hub proxy token mode for notebooks`.

### Task 8: Deploy the service on note1 and verify with eche10 (ops, owner go-ahead per step)

**Files:**
- Create on note1:
  - `/opt/tljh/config/jupyterhub_config.d/helao-proxy.py`
  - `/etc/helao-proxy/deployments.yml`
  - `/etc/helao_pki/hte-note-01-proxy.{pem,key}`
- Modify: `RUNBOOK.md` in the sysadmin repo on mgmt.

**Interfaces:**
- Consumes: `python -m helao.hub` (Task 4). It needs Tasks 2–7 merged to the
  branch note1's `/srv/scratch/repos/helao-async` tracks.

- [ ] **Step 1:** On note1, create the locked system account `helao-proxy`
  (`useradd --system --no-create-home --shell /usr/sbin/nologin`). Check it can
  read the checkout:
  `sudo -u helao-proxy test -r /srv/scratch/repos/helao-async/helao/hub/proxy.py`.
- [ ] **Step 2:** On mgmt, issue the PEM client cert and push it. Use
  `helao_ca client ~/helao_ca hte-note-01-proxy` (PEM form, as for `jupyter`),
  then push to `/etc/helao_pki/` with owner `helao-proxy` and mode `0600` on the
  key. Delete the `.key` from mgmt afterwards. Verify with `stat -c '%U %a'`.
- [ ] **Step 3:** Clone `helao-agde-deployment` to
  `/srv/scratch/repos/helao-async/helao/deploy/agde`. Write `deployments.yml`
  with the 11 TLS configs from the spec (adss3, anec, ccsi2, clad, eche10,
  ecms3, hispec, amts, ecmsbatch, note1, uvis4) plus agde's.
- [ ] **Step 4:** Write `helao-proxy.py` hub config:
  - service `{"name": "helao", "url": "http://127.0.0.1:10101", "user": "helao-proxy", "oauth_no_confirm": True, "command": [...]}`.
    The command is `/opt/tljh/hub/bin/python -m helao.hub` with the registry,
    cert, `--port 10101` and `--canonical-host` arguments, and the environment
    has `PYTHONPATH=/srv/scratch/repos/helao-async`.
  - `load_roles` gives role `user` the scopes
    `["self", "access:services!service=helao"]`.
  - `c.Spawner.server_token_scopes` is the default (print it first) plus
    `"access:services!service=helao"`.
- [ ] **Step 5:** Run `sudo tljh-config reload hub`. Check
  `journalctl -u jupyterhub` shows `helao` started with no traceback.
- [ ] **Step 6:** Set `tls.hub_proxy: https://hte-note-01.caltech.edu/services/helao`
  in `eche10.yml` and push the hte repo. The owner pulls and relaunches eche10.
  Check that the eche10 log shows the hub bundle built or loaded.
- [ ] **Step 7:** Live checks. Expected: all pass.
  - A browser on an unmanaged machine (no client cert) opens
    `https://hte-note-01.caltech.edu/services/helao/eche10/UI/`: hub login,
    then the UI loads, the websocket connects and charts render.
  - The local `https://hte-eche-10.htejcap.caltech.edu:5110/` is unchanged.
  - A notebook with `HELAO_HUB_PROXY` set runs `HelaoOperator("eche10").orch_state()`.
  - The proxy journal shows the user name.
- [ ] **Step 8:** Add a RUNBOOK entry: account, cert, registry, hub config,
  checks. Commit in sysadmin.
- [ ] **Step 9:** Confirm these deployment constraints hold (final review):
  - The proxy assumes each deployment's Reflex server key is `UI`.
  - `--canonical-host` must equal the host in every station's `tls.hub_proxy`,
    or websockets fail `check_origin`.
  - The notebook environment must see `helao/deploy/*/configs` for `HelaoOperator`.
  - `cookie_secret` is per process, so a proxy restart logs users out.
  - A malformed `tls.hub_proxy` blocks station launch; a hub bundle build delays
    startup.

### Task 9: Roll out to all deployments and lock down jupyter.key (ops, owner go-ahead per step)

**Files:**
- Modify: every TLS config's `tls:` block (hte, mea, priv, agde repos);
  `/opt/tljh/config/jupyterhub_config.d/environment.py` on note1;
  `/etc/helao_pki/jupyter.key`; `RUNBOOK.md`; vault memory
  `helao-lab-ca-location.md`.

- [ ] **Step 1:** Add `tls.hub_proxy` to the remaining TLS configs and push.
  The owner relaunches each station at convenience. Per station, check the
  proxied UI loads (curl through the proxy with a hub token returns 200 for
  `/<dep>/UI/`).
- [ ] **Step 2:** Add
  `c.Spawner.environment["HELAO_HUB_PROXY"] = "https://hte-note-01.caltech.edu/services/helao"`
  to `environment.py`. Remove any `HELAO_TLS_*` from hub-wide env. Run
  `tljh-config reload hub`.
- [ ] **Step 3:** Run `chmod 0600 /etc/helao_pki/jupyter.key` and
  `setfacl -b /etc/helao_pki/jupyter.key`. Verify that a hub user (not admin)
  gets `Permission denied` reading it, and that a notebook `HelaoOperator` call
  still works.
- [ ] **Step 4:** After the owner confirms notebooks work, delete
  `/etc/helao_pki/jupyter.{key,pem}`.
- [ ] **Step 5:** Update the RUNBOOK and the vault memory (jupyter cert retired;
  proxy cert location; registry). Commit in sysadmin.
