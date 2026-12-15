# JupyterHub proxy for helao UIs and orchestrators

Status: draft for review, 2026-12-15.

## Intent

TLS-enabled helao deployments require a client certificate signed by the lab CA
(`helao/helpers/tls.py:135`, `CERT_REQUIRED`). Issuing one per person is manual:
the cert is issued on mgmt, pushed with `tools/helao_pki_push.sh`, and imported by
hand on each machine. HTENET domain users on unmanaged machines still need the
Reflex UIs, and every HTENET domain user can already sign in to the JupyterHub on
hte-note-01.

Instead of issuing a cert per person, a JupyterHub service on note1 becomes the
single client-cert holder. Users reach helao through it with their hub login:
browsers for the Reflex UIs, notebooks for orchestrator calls. The CA and its key
stay on mgmt.

It also closes an existing exposure. `/etc/helao_pki/jupyter.key` is readable by
the local group `jupyterhub-users` and, through an ACL, the domain group
`hte users`. Any member could copy it and reach every station's servers from
anywhere. Once the proxy serves notebooks, that read access is removed.

## Goals

- One hub service, `helao`, on hte-note-01. It proxies HTTP and websocket traffic
  to the helao servers of every TLS-enabled deployment and presents its own client
  certificate.
- Browsers load each deployment's Reflex UI at
  `https://hte-note-01.caltech.edu/services/helao/<deployment>/UI/`, after a
  normal hub login.
- Notebooks on note1 call any helao server of any deployment through the service
  with their hub API token. The main use is submitting runs to an orchestrator.
- Remove group and ACL read access on `/etc/helao_pki/jupyter.key`. No
  user-readable client key remains on note1.
- One log line per proxied request naming the hub user.

## Non-goals

- Bokeh UIs (OPERATOR, VIS, CONTROL, LIVE) are not served through the proxy.
- No revocation and no CRL. The owner states the jupyter key has not been copied;
  removing read access is enough.
- No per-user or per-station authorization. Every hub user may use every
  deployment, operator controls included (owner decision: keep access broad).
- No change to how station-to-station traffic, consoles or personal certs work.
- Only notebooks running inside note1's hub use the token mode. Off-note1 scripts
  still need a client cert.

## Anti-goals

- Any change to the URL or behavior of a station's own Reflex UI
  (`https://<host>:<port>/`) for local users. The proxied build is additional.
- Forwarding hub credentials to stations. The hub cookie, `Authorization` header
  and token query parameter are stripped before forwarding.
- The CA key, or any CA-signed key, readable by hub users.
- Editing TLJH's Traefik config.

## Constraints and facts

- note1: TLJH 2.0.0, JupyterHub 5.5.5, PAM authentication
  (`/opt/tljh/config/jupyterhub_config.d/001-PAM.py`), Traefik proxy, Let's
  Encrypt cert for `hte-note-01.caltech.edu`. The hub env has tornado 6.6.2 and
  aiohttp 3.14.5. note1 reaches the station LAN (10.231.100.x) and its mTLS ports.
- Reflex 0.11.0 (`pixi.lock`). With TLS on, the station's Reflex frontend port
  (`UI`, e.g. 5110) is the only mTLS origin. It serves the static bundle and relays
  the reflex endpoints (`/_event` engine.io websocket, `/_upload`, ...),
  `/xy/buffers/{panel_id}`, `/runners/{key}/frame`, `DELETE /runners/{key}` and
  `/runners_busy` to the loopback backend on port+1
  (`helao/ui/reflex/reflex_launcher.py:474-512`, websocket relay `:633-702`).
  The browser talks to nothing else.
- The backend URL (`api_url`) is baked into the bundle at export
  (`helao/ui/reflex/_app/rxconfig.py:21-26`, `reflex_bundle.py:932-976`). The
  bundle stamp records `api_url`, and a mismatch marks the bundle stale
  (`reflex_bundle.py:434-472`).
- Reflex prod rejects an `/_event` websocket whose `Origin` differs from
  `REFLEX_DEPLOY_URL`. The station relay forwards `Origin` unchanged
  (`reflex_launcher.py:645-649`).
- Absolute paths in the UI code that ignore a path prefix:
  `/xy/buffers` (`helao/ui/reflex/plots.py:254`, `xy_component.py:59,820`),
  `rx.redirect("/group")` (`runners.py:422`), nav links (`app.py:414,514,577`).
- Notebook client: `HelaoOperator` (`helao/ui/shared/operator/helao_operator.py`)
  calls `private_dispatcher` (`helao/helpers/dispatcher.py:599-680`). That tries
  ZMQ CURVE RPC on port+10000 first, then HTTP POST to `http_url(host, port, ...)`
  on an httpx client with `verify=client_context()` and `trust_env=False`.
- helao servers check no client-cert identity, CORS, or allowed hosts. Any
  CA-signed client cert is accepted.
- Checked on note1 (2026-12-15):
  - nothing outside Jupyter reads `jupyter.key`: no systemd unit, cron job or hub
    config;
  - only 2 files in one user's home reference `HELAO_TLS_*` or the key;
  - no notebook under `/home` uses `HelaoOperator` or `private_dispatcher` yet.
- Deployment configs on note1 are all YAML, in `/srv/scratch/repos/helao-async`
  (nested `hte`, `mea`, `priv`; autopulled). With `tls:`: hte adss3, anec, ccsi2,
  clad, eche10, ecms3, hispec; mea amts; priv ecmsbatch, note1, uvis4; plus test
  goldentls.
- agde's config is in `helao-agde-deployment` (GitHub), cloned on fuyu but not
  on note1.
- The hub env has pyyaml 6.0.4.
- The Let's Encrypt cert names only `hte-note-01.caltech.edu`.

## Approaches considered

- **A. Small JupyterHub service in Python (chosen).** It uses JupyterHub's
  `HubOAuth` for browsers and `HubAuth` tokens for notebooks, and forwards HTTP
  and websockets with tornado. Per-user logging is built in. It is custom code to
  maintain, and websocket relaying needs care.
- **B. TLJH's Traefik forwards with a client cert, plus a forward-auth endpoint.**
  Less forwarding code, but TLJH owns Traefik's config and rewrites it on reload
  and upgrade. It has two moving parts and weak per-user logs.
- **C. nginx or Caddy with oauth2-proxy and a port per deployment.** This avoids
  path prefixes, but means 10+ new ports to open and three components, and
  notebook tokens fit poorly.

The owner chose A.

## Design

### 1. The `helao` hub service (note1)

- Code: `helao/hub/proxy.py` in helao-async, plus tests. Runs under the hub
  env's python (tornado and jupyterhub are importable there).
- Registered as a managed service in
  `/opt/tljh/config/jupyterhub_config.d/helao-proxy.py`: `name="helao"`, `url`
  on a loopback port, `command`, `user="helao-proxy"` (a new locked system
  account), `oauth_no_confirm=True`.
- Roles: grant the `user` role `access:services!service=helao` so every hub user
  can use it. Notebook servers' `JUPYTERHUB_API_TOKEN` must carry that scope too:
  add it to `c.Spawner.server_token_scopes`, keeping the existing defaults.
- Client cert `hte-note-01-proxy` (clientAuth, PEM): issued on mgmt with
  `helao_ca client`, pushed to `/etc/helao_pki/hte-note-01-proxy.{pem,key}`,
  key `0600 helao-proxy`. The `.key` is deleted from mgmt after the push, as
  for other certs.
- Routing: `/services/helao/<deployment>/<SERVER>/<rest>` is forwarded to
  `https://<host>:<port>/<rest>`. `<deployment>` and `<SERVER>` must exist in
  the registry; anything else returns 404. `<rest>` is normalized, and `..` is
  rejected.
- Registry: a YAML file, `/etc/helao-proxy/deployments.yml`, mapping deployment
  to config path in note1's checkout.
  - At start the service parses each config with pyyaml and takes every
    `servers.<NAME>.host/port`.
  - It does not import helao.
  - Only configs with a `tls:` block are accepted; a server with host
    `localhost`/`127.0.0.1` is skipped.
  - Clone `helao-agde-deployment` into note1's `helao/deploy/agde`, read-only
    use.
  - Reload by restarting the service.
- Auth:
  - Browser requests use `HubOAuthenticated`. Without a session they are
    redirected to hub login.
  - Requests with `Authorization: token <t>` are checked with `HubAuth`.
  - Websocket upgrades accept either.
  - Unauthenticated API requests get 403, not a redirect.
- Canonical host: a request whose `Host` is not `hte-note-01.caltech.edu` is
  redirected there. The proxied bundle bakes that origin, so the page and its
  websocket must share it.
- XSRF: JupyterHub 5's `HubOAuthenticated` enforces XSRF on cookie-authenticated
  non-navigation requests. Reflex's `fetch` calls (`/_upload`, `/xy/buffers`,
  `DELETE /runners`) cannot send the hub's XSRF token. The first plan task is a
  spike that settles this, e.g. an exemption for same-origin requests checked by
  `Origin`/`Sec-Fetch-Site`, before the handler design is fixed.
- Forwarding:
  - Strip the hub cookies, `Authorization`, and a `token` query parameter.
  - Add `X-Helao-Proxy: 1` for UI routes, so the station picks the proxied
    bundle (section 2).
  - For UI websockets, set `Origin` to the station origin `https://<host>:<port>`.
  - Stream bodies; keep HTTP timeouts generous (orchestrator calls can be slow);
    no timeout on open websockets.
- Logging: one line per request or websocket session to stdout (journald via the
  hub), with hub user, deployment, server, method, path, status and duration.

### 2. Station side: a second, prefixed Reflex bundle (helao-async)

- `rxconfig.py` reads `frontend_path` from env (default empty). For the proxied
  bundle, `api_url` and `frontend_path` are
  `https://hte-note-01.caltech.edu/services/helao/<deployment>/UI` and
  `/services/helao/<deployment>/UI`.
- `reflex_bundle.py` builds and stamps two bundles per (config, UI server):
  - local: unchanged;
  - proxied: a separate directory with its own stamp.
  A stale proxied bundle does not mark the local one stale.
- The proxied bundle is built when the config has `tls:` and a new config key
  (e.g. `tls.hub_proxy: https://hte-note-01.caltech.edu/services/helao`) is set.
  Without the key nothing changes.
- `reflex_launcher.py` serves the proxied bundle's static files when the request
  carries `X-Helao-Proxy: 1`, and the local bundle otherwise. Dynamic relays are
  shared.
- Make the absolute paths prefix-aware (`/xy/buffers`, `/group` redirect, nav
  links). With an empty prefix they must produce exactly today's paths.
- Leave `REFLEX_DEPLOY_URL` and the station relay unchanged; the proxy rewrites
  `Origin`.
- If the proxied bundle cannot be built (e.g. no warm `.web/node_modules`,
  `reflex_launcher.py:908-920`), the station still serves the local UI. Proxied
  static requests get 503, and the launcher logs the build command. Never exit
  because of the proxied bundle.
- In the proxied bundle, hide the route index's direct station links (Bokeh and
  Swagger, `app.py:350-368` `server_links`). Users without a cert cannot open
  them.

### 3. Notebook token mode (helao-async)

- New settings, read from env: `HELAO_HUB_PROXY` (base URL,
  `http://127.0.0.1:<hub port>/services/helao` from inside note1) and the token
  from `JUPYTERHUB_API_TOKEN`.
- `HelaoOperator` and `private_dispatcher` in that mode:
  - skip the ZMQ RPC path;
  - send HTTP to `<base>/<deployment>/<SERVER>/<action>` with
    `Authorization: token ...`;
  - do not present a client cert.
  The deployment name comes from the config name or an explicit argument.
- Scope is `HelaoOperator` and the dispatcher calls under it, sync and async.
  No notebook uses the other clients today, so `ws_utils`, `OpenAPIClient` and
  direct `private_dispatcher(host, port)` calls are out of scope.
- No change when `HELAO_HUB_PROXY` is unset.

### 4. Rollout on note1

1. Deploy service code, config, account and cert. Verify a browser UI load and a
   notebook orchestrator call through the proxy for one deployment (eche10).
2. Set `tls.hub_proxy` in each TLS deployment config. Relaunch stations at the
   owner's convenience; each then serves the proxied bundle.
3. Point notebooks at `HELAO_HUB_PROXY`. Update notebook docs and remove
   `HELAO_TLS_*` from them.
4. Remove the group and ACL read access on `/etc/helao_pki/jupyter.key`
   (`chmod 0600`, `setfacl -b`). Keep the file until notebooks are confirmed on
   the proxy, then delete it.
5. Record the service in the sysadmin RUNBOOK.

## Tests

- Proxy unit tests (tornado test client against a fake mTLS upstream):
  - 403 or redirect without auth;
  - token and cookie auth;
  - 404 on unknown deployment or server;
  - `..` rejected;
  - credentials stripped;
  - `X-Helao-Proxy` and `Origin` rewrite on UI routes;
  - websocket relay both ways;
  - client cert presented.
- Reflex: the local bundle export and the served page are byte-identical with an
  empty prefix; the proxied bundle references only prefixed paths.
- Dispatcher: token mode builds the expected URL and header, and skips RPC.
  Behavior is unchanged without the env var.
- Live check on note1: an eche10 UI loads and runs through the proxy; a notebook
  `HelaoOperator` call reaches eche10's ORCH; a certless direct request is still
  refused; `jupyter.key` is unreadable to a hub user.

## Calls made in design (not owner decisions)

- Proxied bundle chosen by an `X-Helao-Proxy` header, built and served by the
  station.
- Registry parsed from YAML configs without importing helao.
- Canonical-host redirect instead of one bundle per hostname.
- On a failed proxied build, the local UI stays up and proxied requests get 503.
- Direct Bokeh and Swagger links hidden in the proxied UI.
- Token mode limited to `HelaoOperator`.
- `jupyter.key` read access removed, then the key deleted once the proxy serves
  notebooks.

## Left to the builder

- Library choice for websocket relaying (tornado `websocket_connect` or aiohttp)
  and the exact timeouts.
- The registry file format details and how the deployment name maps to configs.
- Name and shape of the `tls.hub_proxy` config key.
- How the launcher discovers the proxied bundle directory.
