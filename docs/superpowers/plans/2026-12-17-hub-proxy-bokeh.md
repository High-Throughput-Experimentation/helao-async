# Bokeh through the JupyterHub helao proxy — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Hub users open every Bokeh server of a TLS station (operator, visualizers, control apps) through `/services/helao/<config-stem>/<SERVER>/<module>`, with no client cert in the browser.

**Architecture:** The hub registry tags each proxied server with a kind (`ui`, `orch`, `bokeh`). The proxy picks header, CSP, token and websocket behaviour by kind, and rewrites the `/static/` script paths in Bokeh HTML pages to the proxy mount. The hub Reflex bundle links the Bokeh pages by proxy path. Stations do not change.

**Tech Stack:** Python 3.14, tornado 6.6 (proxy), Bokeh 3.10.2 (stations), Reflex (UI links), pytest.

**Spec:** `docs/superpowers/specs/2026-12-17-hub-proxy-bokeh-design.md`

## Global Constraints

- The proxy (`helao/hub/*`) runs under the JupyterHub env's python: stdlib, tornado, yaml and jupyterhub only. **No `helao.*` imports in `helao/hub/proxy.py` or `helao/hub/registry.py`** other than `helao.hub.*`.
- `fast:` servers are never proxied (action servers, their Swagger pages, raw APIs). Owner rule of 2026-12-16.
- Bokeh responses get **no** `Content-Security-Policy: sandbox`; they get `X-Content-Type-Options: nosniff`. `orch` keeps both. `ui` keeps the upstream values.
- HTML rewrite cap: **1 MiB** (`1 << 20` bytes). Over the cap, or HTML with a `Content-Encoding` other than `identity`: answer **502**, never a partial or unrewritten page.
- Rewrite only `src="/static/` and `href="/static/` in bokeh `text/html` GET responses, to `{prefix}/{dep}/{SERVER}/static/`.
- Default `Target.kind` is `"orch"` (the most restrictive behaviour).
- Never name a private deployment in tracked files (public repo).
- `black` on changed files right before each commit. Commit trailer:
  ```
  Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
  Claude-Session: https://claude.ai/code/session_0158ATGc7WgngtJJhuqkAkvh
  ```
- Subagents: no `git add/commit/push/stash/switch/reset/checkout`; `git -C <abs repo path>` on every git call. Commits happen on the main thread. Never touch `/mnt/wd4`, `/mnt/k`, `/mnt/st2`, `/mnt/i`, `/mnt/j`.
- Run tests in the helao env: `cd /mnt/STORAGE/repos/helao/helao-async && .helao-env/.pixi/envs/default/bin/python -m pytest <file> -q` (with `PYTHONPATH` set to the repo root if the env does not set it).

## Review Focus

1. **HEAD on a Bokeh page** — must answer like the station (200, no body), not 502 and not a buffered empty rewrite. Test in Task 3.
2. **`Content-Type: text/html; charset=utf-8` in any letter case** — Bokeh sends a charset parameter; the HTML check must be case-insensitive and ignore parameters. Test in Task 3.
3. **A Bokeh server on a loopback host in a TLS config** — no registry entry (404) and no hub link. Tests in Tasks 1 and 4.
4. **Bokeh static JS containing the text `src="/static/`** — non-HTML bodies stream unchanged. Test in Task 3.
5. **A station that drops mid-way through a buffered HTML body** — answer 502 cleanly (nothing was sent yet), not a closed connection. Test in Task 3.

---

### Task 1: Registry server kinds

**Files:**
- Modify: `helao/hub/registry.py` (the `Target` class at :14-16, `_proxied` at :19-25, the comprehension at :43-47)
- Test: `helao/core/tests/test_hub_registry.py`

**Interfaces:**
- Produces: `Target(host: str, port: int, kind: str = "orch")`, a `NamedTuple`; `kind` is one of `"ui"`, `"orch"`, `"bokeh"`. `_kind(key: str, srv: dict) -> str | None` replaces `_proxied`.

- [ ] **Step 1: Write the failing tests** — append to `test_hub_registry.py`, and change the `UI` assertion in `test_loads_tls_config` to `Target("hte-x.htejcap.caltech.edu", 5110, "ui")`:

```python
def test_kinds_and_fast_servers_excluded(tmp_path):
    h = "hte-x.htejcap.caltech.edu"
    reg = _setup(
        tmp_path,
        {
            "tls": {},
            "servers": {
                "ORCH": {"host": h, "port": 8001, "group": "orchestrator", "fast": "async_orch2"},
                "UI": {"host": h, "port": 5110, "group": "visualizer", "reflex": "helao_ui"},
                "OPERATOR": {"host": h, "port": 5002, "group": "operator", "bokeh": "standalone_operator"},
                "VIS": {"host": h, "port": 5003, "group": "visualizer", "bokeh": "live_visualizer"},
                "PSTAT": {"host": h, "port": 8003, "group": "action", "fast": "gamry_server"},
                "FASTOP": {"host": h, "port": 8004, "group": "operator", "fast": "some_operator"},
                "LOOPVIS": {"host": "127.0.0.1", "port": 5004, "bokeh": "live_visualizer"},
            },
        },
    )
    assert load_registry(reg)["x"] == {
        "ORCH": Target(h, 8001, "orch"),
        "UI": Target(h, 5110, "ui"),
        "OPERATOR": Target(h, 5002, "bokeh"),
        "VIS": Target(h, 5003, "bokeh"),
    }


def test_target_kind_defaults_to_orch():
    assert Target("h", 1).kind == "orch"
```

- [ ] **Step 2: Run and see them fail**

Run: `python -m pytest helao/core/tests/test_hub_registry.py -q`
Expected: FAIL (`Target` has no `kind`; OPERATOR/VIS missing).

- [ ] **Step 3: Implement** in `helao/hub/registry.py`:

```python
class Target(NamedTuple):
    host: str
    port: int
    kind: str = "orch"  # "ui" | "orch" | "bokeh": what the proxy rewrites (default: most restrictive)


def _kind(key: str, srv: dict) -> str | None:
    """Proxy kind of one server, or None when remote users must not reach it.

    Remote users get the orchestrator (scheduled work), the Reflex UI and the Bokeh
    pages (operator, visualizers, control apps under the control lock). Action-server
    APIs and their Swagger pages skip the orchestrator's scheduling, so ``fast:``
    servers stay reachable only at the station.
    """
    if srv["host"] in _LOOPBACK:
        return None
    if key == "UI":
        return "ui"
    if srv.get("group") == "orchestrator":
        return "orch"
    if srv.get("bokeh"):
        return "bokeh"
    return None
```

and in `load_registry` (also update its docstring to "orchestrator, UI and Bokeh servers"):

```python
        out[name] = {
            key: Target(srv["host"], int(srv["port"]), kind)
            for key, srv in cfg.get("servers", {}).items()
            if (kind := _kind(key, srv))
        }
```

- [ ] **Step 4: Run tests**

Run: `python -m pytest helao/core/tests/test_hub_registry.py -q`
Expected: all pass.

- [ ] **Step 5: Commit** (main thread): `black helao/hub/registry.py helao/core/tests/test_hub_registry.py`, then commit `feat(hub): registry tags servers ui/orch/bokeh; Bokeh servers proxied`.

---

### Task 2: Proxy behaviour by kind (headers, CSP, token, websocket)

**Files:**
- Modify: `helao/hub/proxy.py` — `forward_headers` (:51-67), `_Route.prepare` (:198-206), `_Http._on_header` (:296-313), `_Ws.prepare` (:370-376)
- Test: `helao/core/tests/test_hub_proxy.py`

**Interfaces:**
- Consumes: `Target.kind` from Task 1.
- Produces: `forward_headers(headers: dict, *, kind: str, origin: str) -> dict` (replaces the `ui: bool` keyword). Later tasks rely on bokeh requests carrying `Accept-Encoding: identity`.

- [ ] **Step 1: Update the test fixture and existing callers.** In the `env` fixture registry, change `"UI": Target("127.0.0.1", e.up_port)` to `Target("127.0.0.1", e.up_port, "ui")` and add `"BK": Target("127.0.0.1", e.up_port, "bokeh")`. In `small_app` (and any other `make_app` registry in the file that has a `"UI"` key), give the `UI` target kind `"ui"`. In `test_forward_headers_strips_credentials` change `ui=False` to `kind="orch"`; in `test_forward_headers_ui` change `ui=True` to `kind="ui"`. Search the file for `ui=` to catch every call.

- [ ] **Step 2: Write the failing tests.** Add the upstream handler and route (put `(r"/wsprotolist", ProtoListWS)` before the `(r"/.*", Echo)` catch-all):

```python
class ProtoListWS(websocket.WebSocketHandler):
    """Like Bokeh's server: echo 'bokeh', report every offered subprotocol (the token rides there)."""

    def select_subprotocol(self, subprotocols):
        self.offered = list(subprotocols)
        return subprotocols[0] if subprotocols else None

    def open(self):
        self.write_message(json.dumps(self.offered))
```

Tests:

```python
def test_forward_headers_bokeh():
    out = forward_headers(
        {"Origin": "https://hub", "X-Helao-Proxy": "1", "Accept-Encoding": "gzip, br", "Accept": "x"},
        kind="bokeh",
        origin="https://h:1",
    )
    low = {k.lower(): v for k, v in out.items()}
    assert low["origin"] == "https://h:1"
    assert low["accept-encoding"] == "identity"
    assert "x-helao-proxy" not in low
    assert low["accept"] == "x"


def test_bokeh_route_rewrites_origin_without_marker(env):
    got = echo(
        env,
        "/x/BK/live_visualizer",
        headers={"Origin": "https://evil.example", "X-Helao-Proxy": "spoof", "Accept-Encoding": "gzip"},
    )
    assert got["headers"]["origin"] == f"https://127.0.0.1:{env.up_port}"
    assert "x-helao-proxy" not in got["headers"]
    assert got["headers"]["accept-encoding"] == "identity"


def test_bokeh_route_drops_uuid_token(env):
    uuid = "123e4567-e89b-12d3-a456-426614174000"
    assert echo(env, f"/x/BK/a?token={uuid}&b=1")["query"] == "b=1"


def test_bokeh_routes_get_nosniff_but_no_sandbox(env):
    r, _ = raw(env, "/x/BK/leak")
    assert r.getheader("Content-Security-Policy") is None
    assert r.getheader("X-Content-Type-Options") == "nosniff"


def test_ws_bokeh_subprotocol_list_reaches_station(env):
    async def run():
        c = await websocket.websocket_connect(
            HTTPRequest(f"ws://127.0.0.1:{env.proxy_port}{PREFIX}/x/BK/wsprotolist", headers={"X-User": "alice"}),
            subprotocols=["bokeh", "tok-123"],
        )
        got = json.loads(await c.read_message())
        sel = c.selected_subprotocol
        c.close()
        return got, sel

    got, sel = asyncio.run(run())
    assert got == ["bokeh", "tok-123"]
    assert sel == "bokeh"
```

Also add `"BK"` to the parametrize list of `test_upstream_cookie_and_sw_headers_dropped` (`["UI", "ORCH", "BK"]`).

- [ ] **Step 3: Run and see them fail**

Run: `python -m pytest helao/core/tests/test_hub_proxy.py -q`
Expected: the new tests fail (`forward_headers` has no `kind`); existing tests may fail on the signature change until Step 4.

- [ ] **Step 4: Implement** in `helao/hub/proxy.py`:

Update the `_SET_RESP` comment to `# replaced on orch and bokeh routes`. Replace `forward_headers`:

```python
def forward_headers(headers: dict, *, kind: str, origin: str) -> dict:
    """Drop every cookie, credentials, hop-by-hop and spoofable headers.

    ``ui`` and ``bokeh`` routes get ``Origin`` rewritten to the station (both check
    their websocket Origin against their own host:port); ``ui`` adds the proxy marker
    that selects the prefixed Reflex bundle; ``bokeh`` asks for an uncompressed body,
    because its HTML pages are rewritten.
    """
    own_origin = kind in ("ui", "bokeh")
    out = {}
    for k, v in headers.items():
        low = k.lower()
        if (
            low in _HOP
            # cookie: HubOAuth's session cookie embeds the user's hub token; helao uses no cookies
            or low in ("cookie", "authorization", "host", "x-helao-proxy")
            or low.startswith("sec-websocket-")
            or (own_origin and low == "origin")
            or (kind == "bokeh" and low == "accept-encoding")
        ):
            continue
        out[k] = v
    if kind == "ui":
        out["X-Helao-Proxy"] = "1"
    if own_origin:
        out["Origin"] = origin
    if kind == "bokeh":
        out["Accept-Encoding"] = "identity"
    return out
```

In `_Route.prepare`, after `self.target` is set:

```python
        kind = self.target.kind
        self._upstream = (
            f"{self.target.host}:{self.target.port}",
            self.rest + ("?" + q if (q := strip_token(self.request.query, keep_uuid=kind == "ui")) else ""),
        )
        self._headers_out = forward_headers(
            self._flat_headers(),
            kind=kind,
            origin=f"https://{self.target.host}:{self.target.port}",
        )
```

In `_Http._on_header`, replace the two `self.server != "UI"` tests:

```python
            kind = self.target.kind
            if kind != "ui":  # station-served content shares the hub origin
                if kind == "orch":  # no script runs there: neuter it (bokeh pages need script)
                    self.set_header("Content-Security-Policy", "sandbox")
                self.set_header("X-Content-Type-Options", "nosniff")
```
and
```python
            if low in _HOP or low in _DROP_RESP or (self.target.kind != "ui" and low in _SET_RESP):
                return
```

In `_Ws.prepare`, replace `if self.server == "UI":` with `if self.target is not None and self.target.kind == "ui":`.

- [ ] **Step 5: Run tests**

Run: `python -m pytest helao/core/tests/test_hub_proxy.py helao/core/tests/test_hub_auth.py helao/core/tests/test_hub_registry.py -q`
Expected: all pass (`test_hub_auth.py` may skip without jupyterhub).

- [ ] **Step 6: Commit** (main thread): black, then `feat(hub): proxy picks headers, CSP and websocket handling by server kind`.

---

### Task 3: Rewrite Bokeh HTML pages

**Files:**
- Create: `helao/core/tests/data/bokeh_3_10_server_page.html` (captured fixture)
- Modify: `helao/hub/proxy.py` — new `rewrite_bokeh_html`, `_Http.prepare`, `_on_header`, `_on_chunk`, `_forward`
- Test: `helao/core/tests/test_hub_proxy.py`

**Interfaces:**
- Consumes: kind `"bokeh"` and `Accept-Encoding: identity` from Task 2.
- Produces: `rewrite_bokeh_html(body: bytes, mount: str) -> bytes`; module constant `_HTML_CAP = 1 << 20`.

- [ ] **Step 1: Capture the fixture** from a real Bokeh 3.10 server. Write this script to a scratch dir (not the repo) and run it with the helao env python (`-I`):

```python
import pathlib, sys, threading, time, urllib.request
from bokeh.models import Div
from bokeh.server.server import Server

out = pathlib.Path(sys.argv[1])
s = Server({"/live_visualizer": lambda doc: doc.add_root(Div(text="x"))}, port=18977,
           address="127.0.0.1", allow_websocket_origin=["127.0.0.1:18977"])
s.start()

def grab():
    time.sleep(1)
    with urllib.request.urlopen("http://127.0.0.1:18977/live_visualizer") as r:
        out.write_bytes(r.read())
    s.io_loop.add_callback(s.io_loop.stop)

threading.Thread(target=grab).start()
s.io_loop.start()
```

Run: `python -I capture.py /mnt/STORAGE/repos/helao/helao-async/helao/core/tests/data/bokeh_3_10_server_page.html`
Check: `grep -c 'src="/static/' <file>` prints `5`.

- [ ] **Step 2: Write the failing tests.** Add at module level:

```python
FIXTURE = (pathlib.Path(__file__).parent / "data" / "bokeh_3_10_server_page.html").read_bytes()
MOUNT = f"{PREFIX}/x/BK"
```
(add `import pathlib`; import `rewrite_bokeh_html` from `helao.hub.proxy`). Upstream handlers (register `(r"/bkpage", BkPage)`, `(r"/bkpage_upper", BkPageUpper)`, `(r"/bkbig", BkBig)`, `(r"/bkgz", BkGz)`, `(r"/bkjs", BkJs)`, `(r"/bkcut", BkCut)` before the `(r"/.*", Echo)` catch-all):

```python
class BkPage(web.RequestHandler):
    def get(self):
        self.set_header("Content-Type", "text/html; charset=utf-8")
        self.write(FIXTURE)

    def head(self):
        self.set_header("Content-Type", "text/html; charset=utf-8")
        self.set_header("Content-Length", str(len(FIXTURE)))


class BkPageUpper(web.RequestHandler):
    def get(self):
        self.set_header("Content-Type", "Text/HTML; Charset=UTF-8")
        self.write(FIXTURE)


class BkBig(web.RequestHandler):
    def get(self):
        self.set_header("Content-Type", "text/html")
        self.write(b'<script src="/static/a.js"></script>' + b"x" * (1 << 20))


class BkGz(web.RequestHandler):
    def get(self):
        self.set_header("Content-Type", "text/html")
        self.set_header("Content-Encoding", "gzip")
        self.write(b"\x1f\x8bnot-really-gzip")


class BkJs(web.RequestHandler):
    def get(self):
        self.set_header("Content-Type", "application/javascript")
        self.write(b'const t = \'<script src="/static/x.js">\';')


class BkCut(web.RequestHandler):
    async def get(self):
        self.set_header("Content-Type", "text/html")
        self.set_header("Content-Length", "100000")
        self.write(b"<html>" + b"y" * 1000)
        await self.flush()
        self.request.connection.close()
```

Tests:

```python
def test_rewrite_bokeh_html_fixture():
    out = rewrite_bokeh_html(FIXTURE, MOUNT)
    assert out.count(f'src="{MOUNT}/static/'.encode()) == 5
    assert b'"/static/' not in out
    assert out.replace(f"{MOUNT}/static/".encode(), b"/static/") == FIXTURE  # nothing else changed


def test_rewrite_bokeh_html_href_and_untouched_text():
    body = b'<link href="/static/a.css"><a href="/other">x</a> text /static/ src=/static/y'
    out = rewrite_bokeh_html(body, "/m")
    assert out == b'<link href="/m/static/a.css"><a href="/other">x</a> text /static/ src=/static/y'


@pytest.mark.parametrize("path", ["/x/BK/bkpage", "/x/BK/bkpage_upper"])
def test_bokeh_page_rewritten_through_proxy(env, path):
    r, body = raw(env, path)
    assert r.status == 200
    assert body.count(f'src="{MOUNT}/static/'.encode()) == 5
    assert int(r.getheader("Content-Length")) == len(body)
    assert r.getheader("Content-Security-Policy") is None


def test_bokeh_head_not_buffered(env):
    c = http.client.HTTPConnection("127.0.0.1", env.proxy_port, timeout=30)
    c.request("HEAD", f"{PREFIX}/x/BK/bkpage", headers={"X-User": "alice"})
    r = c.getresponse()
    r.read()
    assert r.status == 200


def test_bokeh_page_over_cap_is_502(env):
    r, body = raw(env, "/x/BK/bkbig")
    assert r.status == 502 and b"too large" in body
    assert b"/static/" not in body


def test_bokeh_compressed_page_is_502(env):
    r, body = raw(env, "/x/BK/bkgz")
    assert r.status == 502 and b"compressed" in body


def test_bokeh_non_html_streams_unchanged(env):
    r, body = raw(env, "/x/BK/bkjs")
    assert r.status == 200
    assert body == b'const t = \'<script src="/static/x.js">\';'


def test_bokeh_page_cut_midway_is_502(env):
    r, body = raw(env, "/x/BK/bkcut")
    assert r.status == 502


def test_orch_html_not_rewritten(env):
    r, body = raw(env, "/x/ORCH/bkpage")
    assert body == FIXTURE
    assert r.getheader("Content-Security-Policy") == "sandbox"
```

- [ ] **Step 3: Run and see them fail**

Run: `python -m pytest helao/core/tests/test_hub_proxy.py -q -k "bokeh or rewrite or orch_html"`
Expected: FAIL (`rewrite_bokeh_html` not defined).

- [ ] **Step 4: Implement** in `helao/hub/proxy.py`. Module level (near `_SET_RESP`):

```python
_HTML_CAP = 1 << 20  # a Bokeh server page is ~3 KB; anything bigger is not one
_BOKEH_STATIC = re.compile(rb'\b(src|href)="/static/')


def rewrite_bokeh_html(body: bytes, mount: str) -> bytes:
    """Point a Bokeh page's path-absolute ``/static/`` assets at the proxy mount.

    Bokeh 3.10 server pages hold no other absolute path: BokehJS derives its
    websocket URL from ``location.pathname``, so it follows the mount by itself.
    """
    prefix = mount.encode()
    return _BOKEH_STATIC.sub(lambda m: m.group(1) + b'="' + prefix + b"/static/", body)
```

`_Http.prepare`, before `await super().prepare()`:

```python
        self._html = None  # bytearray while buffering a Bokeh HTML page for rewrite
        self._html_over = False
        self._html_enc = ""
        self._html_ctype = ""
```

`_Http._on_header`: inside the `elif ":" in line:` branch, before the existing drop test, record the two headers and keep bokeh's upstream `Content-Length` out (tornado computes it for a rewritten page, or chunks a streamed one):

```python
            if self.target.kind == "bokeh":
                if low == "content-type":
                    self._html_ctype = v.split(";", 1)[0].strip().lower()
                elif low == "content-encoding":
                    self._html_enc = v.lower()
                elif low == "content-length" and self.request.method == "GET":
                    return
```

and add a final branch for the blank line that ends the headers:

```python
        elif not line.strip():  # end of headers: buffer a Bokeh page instead of streaming it
            if (
                self.target.kind == "bokeh"
                and self.request.method == "GET"
                and self._html_ctype == "text/html"
            ):
                self._html = bytearray()
```

Note: for a HEAD request the upstream `Content-Length` is kept (the `method == "GET"` guard), so HEAD stays a plain stream.

`_Http._on_chunk`:

```python
    def _on_chunk(self, chunk):
        if self._html is not None:
            if len(self._html) + len(chunk) > _HTML_CAP:
                self._html_over = True
                self._html.clear()
            elif not self._html_over:
                self._html += chunk
            return
        self.write(chunk)
        self.flush()
```

`_Http._forward`, replace the tail after the fetch:

```python
        if self._closed:
            return
        if err is None and self._html is not None:
            return self._finish_html()
        if err is None:
            return self.finish()
        log.warning("upstream %s/%s failed: %r", self.dep, self.server, err)
        if self._got_headers and self._html is None:  # response already partly sent
            return self.request.connection.close()
        self.clear()
        self.set_status(502)
        self.finish(f"upstream unavailable: deployment {self.dep!r} server {self.server!r}")

    def _finish_html(self):
        if self._html_over or self._html_enc not in ("", "identity"):
            why = "too large to rewrite" if self._html_over else "compressed; cannot rewrite"
            self.clear()
            self.set_status(502)
            return self.finish(f"Bokeh page {why}: deployment {self.dep!r} server {self.server!r}")
        mount = f"{self.settings['prefix']}/{self.dep}/{self.server}"
        self.finish(rewrite_bokeh_html(bytes(self._html), mount))
```

- [ ] **Step 5: Run tests**

Run: `python -m pytest helao/core/tests/test_hub_proxy.py -q`
Expected: all pass. If `test_bokeh_page_cut_midway_is_502` shows tornado reporting the cut as success with a short body, make `_finish_html` also 502 when the upstream sent a `Content-Length`: record it in `_on_header` (`self._html_len = int(v)` before the `return`) and 502 when `len(self._html) != self._html_len`. Keep the test as written.

- [ ] **Step 6: Commit** (main thread): black, then `feat(hub): rewrite Bokeh page /static/ paths to the proxy mount`. Include the fixture file.

---

### Task 4: Bokeh links in the hub Reflex bundle

**Files:**
- Modify: `helao/ui/reflex/app.py` — `server_links` (:373-393)
- Test: `helao/core/tests/test_reflex_config.py`

**Interfaces:**
- Consumes: the proxy path layout `/services/helao/<config-stem>/<SERVER>/...` and the build-time env var `HELAO_REFLEX_FRONTEND_PATH` (`/services/helao/<config-stem>/UI` in a hub bundle, set by `reflex_bundle.py:967`).
- Produces: `server_links(world_cfg) -> (bokeh, swagger)`; in a hub bundle `bokeh` holds `(key, "/services/helao/<stem>/<KEY>/<module>")` for non-loopback Bokeh servers and `swagger` is empty.

- [ ] **Step 1: Write the failing test** in `test_reflex_config.py` (next to `test_server_links_lists_bokeh_apps_and_swagger_docs`):

```python
def test_server_links_in_hub_bundle_use_proxy_paths(monkeypatch, no_tls):
    from helao.ui.reflex.app import server_links

    monkeypatch.setenv("HELAO_REFLEX_FRONTEND_PATH", "/services/helao/golden/UI")
    cfg = {
        "servers": {
            **_LINK_CFG["servers"],
            "LOOPVIS": {"host": "127.0.0.1", "port": 5009, "bokeh": "live_visualizer"},
        }
    }
    bokeh, swagger = server_links(cfg)
    assert bokeh == [("VIS", "/services/helao/golden/VIS/live_visualizer")]
    assert swagger == []
```

- [ ] **Step 2: Run and see it fail**

Run: `python -m pytest helao/core/tests/test_reflex_config.py -q -k server_links`
Expected: FAIL (hub bundle returns `[]`).

- [ ] **Step 3: Implement** — replace `server_links`:

```python
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}  # same set as helao.hub.registry


def server_links(world_cfg: dict) -> tuple[list, list]:
    """Links for the route index: the group's Bokeh apps and Swagger UIs.

    Each is a list of ``(server_key, url)`` in config order. A Bokeh server is
    served at ``/<bokeh module>``; a FastAPI server's Swagger UI at ``/docs``.
    URLs come from :func:`http_url`, so they are https under ``tls:``. An entry
    without ``host``/``port`` is skipped. A hub bundle (served under a frontend
    path) links each non-loopback Bokeh server by its hub proxy path and has no
    Swagger links: the proxy never serves ``fast:`` servers.
    """
    bokeh, swagger = [], []
    hub = os.environ.get("HELAO_REFLEX_FRONTEND_PATH")
    for key, cfg in (world_cfg.get("servers") or {}).items():
        if not isinstance(cfg, dict) or not cfg.get("host") or not cfg.get("port"):
            continue
        host, port = str(cfg["host"]), int(cfg["port"])
        if hub:
            if cfg.get("bokeh") and host not in _LOOPBACK_HOSTS:
                bokeh.append((key, f"{hub.rsplit('/', 1)[0]}/{key}/{cfg['bokeh']}"))
            continue
        if cfg.get("bokeh"):
            bokeh.append((key, http_url(host, port, f"/{cfg['bokeh']}")))
        if cfg.get("fast"):
            swagger.append((key, http_url(host, port, "/docs")))
    return bokeh, swagger
```

- [ ] **Step 4: Run tests**

Run: `python -m pytest helao/core/tests/test_reflex_config.py helao/core/tests/test_plaintext_url_guard.py -q`
Expected: all pass (the guard must not flag the path-only hub link; it builds no scheme).

- [ ] **Step 5: Commit** (main thread): black, then `feat(reflex): hub bundle links Bokeh servers by proxy path`.

---

### Task 5: End-to-end check with a real Bokeh server, then a browser check

**Files:**
- Create: `helao/deploy/test/tests/test_hub_bokeh_e2e.py`
- Modify: `helao/hub/proxy.py` module docstring only if it says only UI/orchestrator are served (check with `grep -n -i "orchestrator" helao/hub/proxy.py`).

**Interfaces:**
- Consumes: `make_app`, `upstream_ssl_context` (`helao.hub.proxy`), `Target` (Tasks 1-3); `helao_ca.init_ca/issue_server/issue_client`; `HUB_CN`, `holder_label`, `peer_cn_from_cert` (`helao.ui.shared.peer_identity`).

- [ ] **Step 1: Write the test** (opt-in like `test_goldentls_e2e.py`; never collected by `run_tests.py` because it skips without the env var):

```python
"""Bokeh through the hub proxy, end to end: a real Bokeh 3.10 server with mTLS
behind the proxy app (hub auth stubbed). Opt-in:

    HELAO_TLS_E2E=1 python -m pytest helao/deploy/test/tests/test_hub_bokeh_e2e.py -q
"""

import asyncio
import os
import re
import socket
import ssl

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("HELAO_TLS_E2E") != "1", reason="set HELAO_TLS_E2E=1 to run the hub Bokeh e2e"
)

from bokeh.models import Div  # noqa: E402
from bokeh.server.server import Server  # noqa: E402
from tornado import httpserver, websocket  # noqa: E402
from tornado.httpclient import AsyncHTTPClient, HTTPRequest  # noqa: E402

from helao.helpers import helao_ca  # noqa: E402
from helao.hub.proxy import make_app, upstream_ssl_context  # noqa: E402
from helao.hub.registry import Target  # noqa: E402
from helao.ui.shared.peer_identity import HUB_CN, holder_label, peer_cn_from_cert  # noqa: E402

PREFIX = "/services/helao"
SEEN: list = []


def _port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _app(doc):
    sock = doc.session_context.request.connection.stream.socket
    SEEN.append(peer_cn_from_cert(sock.getpeercert()))
    doc.add_root(Div(text="hub-e2e"))


def test_bokeh_page_static_and_ws_through_proxy(tmp_path):
    helao_ca.init_ca(tmp_path)
    ca = str(tmp_path / helao_ca.CA_CERT)
    srv_cert, srv_key = helao_ca.issue_server(tmp_path, "station", ["127.0.0.1"])
    cli_cert, cli_key = helao_ca.issue_client(tmp_path, HUB_CN)
    st_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    st_ctx.load_cert_chain(str(srv_cert), str(srv_key))
    st_ctx.load_verify_locations(ca)
    st_ctx.verify_mode = ssl.CERT_REQUIRED
    bk_port, px_port = _port(), _port()
    base = f"http://127.0.0.1:{px_port}{PREFIX}/e2e/VIS"

    async def run():
        bk = Server(
            {"/live_visualizer": _app}, port=bk_port, address="127.0.0.1",
            allow_websocket_origin=[f"127.0.0.1:{bk_port}"],
            http_server_kwargs={"ssl_options": st_ctx},
        )
        bk.start()
        proxy = make_app(
            {"e2e": {"VIS": Target("127.0.0.1", bk_port, "bokeh")}},
            upstream_ssl_context(ca, str(cli_cert), str(cli_key)),
            prefix=PREFIX,
            get_user=lambda h: "e2e",
        )
        hs = httpserver.HTTPServer(proxy)
        hs.listen(px_port, "127.0.0.1")
        client = AsyncHTTPClient(force_instance=True)
        try:
            page = await client.fetch(f"{base}/live_visualizer")
            html = page.body.decode()
            srcs = re.findall(r'src="([^"]+)"', html)
            assert len(srcs) == 5 and all(s.startswith(f"{PREFIX}/e2e/VIS/static/") for s in srcs)
            for s in srcs:
                assert (await client.fetch(f"http://127.0.0.1:{px_port}{s}")).code == 200
            token = re.search(r'"token":\s*"([^"]+)"', html).group(1)
            ws = await websocket.websocket_connect(
                HTTPRequest(f"ws://127.0.0.1:{px_port}{PREFIX}/e2e/VIS/live_visualizer/ws"),
                subprotocols=["bokeh", token],
            )
            first = await asyncio.wait_for(ws.read_message(), 10)
            ws.close()
            return first
        finally:
            client.close()
            hs.stop()
            bk.stop()

    first = asyncio.run(run())
    assert '"msgtype":"ACK"' in first.replace(" ", "")
    assert SEEN and SEEN[0] == HUB_CN
    assert holder_label(SEEN[0], "station", HUB_CN) == "remote (hub)"
```

If the page holds no `"token"` key, read the token location from the captured fixture (`helao/core/tests/data/bokeh_3_10_server_page.html`) and adjust the regex only; do not weaken the websocket assertion. If `bk.stop()` hangs, replace it with `bk.unlisten()`.

- [ ] **Step 2: Run it**

Run: `HELAO_TLS_E2E=1 python -m pytest helao/deploy/test/tests/test_hub_bokeh_e2e.py -q`
Expected: 1 passed. Then without the env var: 1 skipped.

- [ ] **Step 3: Headless browser check** (main thread; scratch Playwright venv `$CLAUDE_JOB_DIR/tmp/pw-venv`, never the helao env). Start the same station + proxy pair as a background script that prints the proxy URL and writes a marker file, then load `{base}/live_visualizer` in Chromium and assert: no console errors, no failed requests, the text `hub-e2e` visible within 10 s. Stop the background script by PID.

- [ ] **Step 4: Docstrings.** If the `helao/hub/proxy.py` module docstring or `make_app` docstring says only the UI and orchestrator are proxied, change it to "the Reflex UI, the orchestrator and the Bokeh servers". No other doc changes (the 2026-12-15 spec stays as history; the 2026-12-17 spec supersedes its Bokeh line).

- [ ] **Step 5: Full hub sweep**

Run: `python -m pytest helao/core/tests/test_hub_proxy.py helao/core/tests/test_hub_registry.py helao/core/tests/test_hub_auth.py helao/core/tests/test_hub_client.py helao/core/tests/test_reflex_launcher_hub.py helao/core/tests/test_reflex_config.py helao/core/tests/test_plaintext_url_guard.py -q`
Expected: all pass (or skip where jupyterhub is absent).

- [ ] **Step 6: Commit** (main thread): black, then `test(hub): Bokeh through the proxy end to end`.

---

## After the plan (owner go-ahead needed for each)

1. Push `unstable` (note1 autopull deploys the code).
2. Restart the hub service `helao` on note1. This logs every hub user out.
3. Live check on eche10 through the hub: live visualizer, operator, a control page labelled "remote (hub)", and the station console still overriding it. Station Reflex servers show the Bokeh links after their next relaunch.
