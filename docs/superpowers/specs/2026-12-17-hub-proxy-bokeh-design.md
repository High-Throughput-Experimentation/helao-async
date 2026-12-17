# Bokeh servers through the JupyterHub helao proxy

Date: 2026-12-17. Status: approved design, awaiting plan.
Builds on: `2026-12-15-jupyterhub-helao-proxy-design.md` (the proxy) and
`2026-12-16-control-lock-design.md` (control lock, owner access rules).

## Goal

Hub users with no client certificate open a TLS station's Bokeh pages through
the hub proxy, as they already open the Reflex UI. This covers the operator,
the live and action visualizers, and the control apps. A page counts as working
when it renders and updates live at
`/services/helao/<config-stem>/<SERVER>/<bokeh module>`.

## Owner decisions (2026-12-17)

1. **Scope.** The proxy serves every Bokeh server (any server with a `bokeh:`
   key) in a TLS deployment. There is no per-server opt-out.
   Control apps stay under the control lock.
2. **Origin.** Bokeh pages share the hub origin, the same as the Reflex UI.
   Bokeh responses get no `Content-Security-Policy: sandbox`. This extends the
   residual risk the owner accepted for the UI: script from a compromised
   station runs as the logged-in hub user, on the same origin as that user's
   `/user/<name>/` server. A dedicated proxy subdomain is the real fix. It is
   out of scope here and would cover the UI as well.
3. **Approach.** The proxy rewrites the Bokeh page HTML. Stations do not
   change.
4. **Unchanged rules.** `fast:` servers stay station-only: action servers,
   their Swagger pages and raw API calls (2026-12-16 rule, 489974a). The
   orchestrator and the Reflex UI stay proxied as they are.

## Facts this design rests on (Bokeh 3.10.2, pinned in pixi.lock)

- **Absolute paths.** A Bokeh server page (`GET /<app>`, `text/html`, no
  `Content-Encoding`) holds exactly one kind of absolute path:
  `<script src="/static/js/bokeh*.min.js?v=…">` (five tags). Checked by
  rendering a real page.
- **Websocket URL.** The page has no `absolute_url` and no `app_path`, so
  BokehJS `_get_ws_url` builds the websocket URL from `location.pathname` plus
  `/ws`. It follows the proxy path without help.
- **Websocket subprotocols.** The Bokeh client offers the subprotocols
  `["bokeh", <session token>]`, and the server echoes `bokeh`.
  `proxy._Ws.select_subprotocol` already offers the whole list upstream and
  echoes the first entry.
- **Origin check.** The station checks the websocket `Origin` against
  `allow_websocket_origin=[f"{host}:{port}"]`, set in `bokeh_launcher.py` and
  `ui_host.py`. The hub's origin is refused unless the proxy rewrites `Origin`.
- **Lock identity.** Bokeh control pages identify the peer by its TLS cert CN
  (`helao/ui/bokeh/control_session.py`). Through the hub, that CN is `HUB_CN`.

## Design

### 1. Registry: server kinds (`helao/hub/registry.py`)

`_proxied` becomes a kind lookup. A loopback host gives `None`. Otherwise:

| condition | kind |
|---|---|
| key `UI` (the Reflex server) | `ui` |
| `group: orchestrator` | `orch` |
| has a `bokeh:` key | `bokeh` |
| anything else (`fast:` action/operator servers, etc.) | not proxied |

`Target` gains a `kind: str` field. `load_registry` keeps only entries with a
kind. Every other rule stays: a `tls:` block is required and the config must
exist.

### 2. Proxy behaviour per kind (`helao/hub/proxy.py`)

Replace each `self.server == "UI"` test with a `self.target.kind` test:

| behaviour | ui | orch | bokeh |
|---|---|---|---|
| `X-Helao-Proxy: 1` upstream | yes | no | no |
| `Origin` rewritten to `https://station:port` | yes | no | **yes** |
| response `CSP: sandbox` + `nosniff` (replaces upstream) | no | yes | **`nosniff` only** |
| keep a UUID `?token=` | yes | no | no |
| socket.io namespace rewrite on websockets | yes | no | no |
| HTML `/static/` rewrite | no | no | **yes** |

For bokeh, `forward_headers` takes the Origin flag separately from the
proxy-marker flag. Today one `ui` flag drives both, and it must be split.

**HTML rewrite (bokeh only).**
- The proxy sends `Accept-Encoding: identity` upstream for bokeh requests.
- If the response is `Content-Type: text/html`, the proxy buffers the body
  instead of streaming it, up to 1 MiB.
- It replaces `src="/static/` and `href="/static/` with
  `src="{prefix}/{dep}/{SERVER}/static/` (and the same for `href`).
- It then sets `Content-Length` to the new length and writes the body.
- Every other bokeh response streams unchanged. That covers the `/static/...`
  JS, which reaches the station through the normal route.

**Rewrite errors.**
- If an HTML body goes over 1 MiB, the proxy discards the buffer and answers
  `502 Bokeh page too large to rewrite`. It never sends an unrewritten page.
- If the upstream sends `Content-Encoding` on HTML despite `identity`, the
  answer is also 502: compressed bytes cannot be rewritten.

Location rewriting, `Set-Cookie` dropping, the hub auth check and XSRF stay
as they are for every kind. Bokeh sets no cookies.

### 3. Links in the hub Reflex bundle (`helao/ui/reflex/app.py`)

`server_links` in a hub bundle (`HELAO_REFLEX_FRONTEND_PATH` set) returns:
- Bokeh links of the form `hub_frontend_path(config_prefix, SERVER) + "/" +
  module`, a path-absolute link on the hub origin, from
  `helao/helpers/reflex_urls.py`;
- no Swagger links.

A native bundle is unchanged (direct `http_url` links). The Routes page
already renders whatever `server_links` returns.

### 4. Control lock

No change. Through the hub, Bokeh control sessions carry `HUB_CN`, so the
lock shows them as "remote (hub)". The station console (`<host>-console`)
still overrides them. The end-to-end test checks this label.

## Error handling

| case | answer |
|---|---|
| unknown deployment or server, or a `fast:`/loopback server | 404 (as today) |
| station down, or the mTLS handshake refused | 502 (as today); websocket closes with 1011 |
| bokeh HTML over 1 MiB, or HTML with `Content-Encoding` | 502, nothing partial sent |
| unauthenticated | hub login redirect (HTML GET) or 403 (as today) |

## Testing

Unit tests (`helao/core/tests/`):
- `test_hub_registry.py`:
  - kinds `ui`, `orch` and `bokeh` from a config;
  - `fast:` servers, including `group: operator`, excluded;
  - loopback excluded.
- `test_hub_proxy.py`:
  - **Rewrite against a fixture:** the HTML of a real Bokeh 3.10 server page,
    captured into the test as a string. All five script tags are rewritten,
    nothing else changes, and Content-Length is correct.
  - A body over 1 MiB gives 502; HTML with `Content-Encoding` gives 502.
  - Bokeh responses carry no sandbox CSP and do carry nosniff. orch keeps
    the sandbox.
  - Bokeh requests have `Origin` rewritten and no `X-Helao-Proxy`.
  - The websocket subprotocol list `["bokeh", "<token>"]` arrives upstream
    intact, and `bokeh` is echoed back.
  - Non-HTML bokeh responses (JS) stream unchanged.
- `test_reflex_config.py`: in a hub bundle, `server_links` gives proxy-path
  Bokeh links and no Swagger links. The native bundle is unchanged.

End-to-end (opt-in like `test_goldentls_e2e.py`, never under `run_tests.py`):
- A real Bokeh server with mTLS, using the `goldentls` test PKI, sits behind
  the proxy app with hub auth stubbed.
- Through the proxy:
  - the page loads (200) and holds the rewritten script tags;
  - each `/static/js/bokeh.min.js` returns 200;
  - the websocket to `<page path>/ws` upgrades (101) and receives Bokeh's
    first `ACK` message.
- A headless browser check, in the Playwright scratch venv, renders a
  visualizer page through the proxy with no console errors.

## Rollout

1. Merge to `unstable`. note1 autopull deploys the code.
2. Restart the hub service `helao`. Restarting logs users out, so do it only
   with the owner's go-ahead.
3. Station Reflex servers rebuild their hub bundle at their next relaunch,
   which picks up the Bokeh links. Until then, users can type the proxy URL.
   Stations need no other change.
4. Live check on one station (eche10, the first TLS station):
   - live visualizer and operator through the hub;
   - a control page shows "remote (hub)";
   - the station console still overrides it.

## Out of scope

- A dedicated proxy subdomain (a separate design, covering the UI too).
- Rewriting links inside Bokeh apps that point at other station ports.
- Bokeh `autoload.js` embedding, which helao does not use.
