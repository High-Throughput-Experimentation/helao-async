"""Tests for the hand-written xy Reflex binding.

xy 0.0.5 ships no `xy.reflex`, so HELAO supplies the binding. These tests cover
the Python half — buffer storage, xy-native frame encoding, the HTTP route, and
asset copying — plus the JavaScript controller, executed under Node.

Nothing here can exercise WebGL; rendering is proven by the browser check at
the end of the plan. But the controller holds the shim logic that can actually
be wrong, so it is run rather than string-matched.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from helao.ui.reflex import xy_component as xc


def _bufs():
    return [
        memoryview(np.arange(4, dtype=np.float64).tobytes()),
        memoryview(np.arange(4, dtype=np.float32).tobytes()),
    ]


def test_encode_buffers_roundtrips_through_xy_channel():
    import xy.channel

    payload = xc.encode_buffers(_bufs())
    assert isinstance(payload, (bytes, bytearray))
    assert len(payload) > 0
    # Frames carry xy's own magic, so the browser decodes them with the
    # bundle's exported decodeFrame rather than anything HELAO invented.
    assert payload[: len(xy.channel.FRAME_MAGIC)] == bytes(xy.channel.FRAME_MAGIC)


def test_encode_buffers_handles_an_empty_list():
    assert isinstance(xc.encode_buffers([]), (bytes, bytearray))


def test_store_returns_what_was_put():
    store = xc.BufferStore()
    bufs = _bufs()
    store.put("panel-a", 3, bufs)
    assert store.get("panel-a", 3) is not None


def test_store_returns_none_for_a_stale_version():
    store = xc.BufferStore()
    store.put("panel-a", 3, _bufs())
    assert store.get("panel-a", 2) is None


def test_store_returns_none_for_an_unknown_panel():
    assert xc.BufferStore().get("nope", 1) is None


def test_store_keeps_the_frame_a_fetch_is_still_asking_for():
    """The browser is told version N+1 in the same delta that replaces the
    buffers, so a fetch of N is in flight exactly while N+1 is published.
    Retaining only the newest 404'd that fetch whenever the round trip
    outlasted a tick, and the chart silently held its last frame."""
    store = xc.BufferStore()
    store.put("panel-a", 1, _bufs())
    store.put("panel-a", 2, _bufs())
    assert store.get("panel-a", 1) is not None
    assert store.get("panel-a", 2) is not None


def test_store_evicts_beyond_the_retained_window():
    store = xc.BufferStore(history=2)
    for version in (1, 2, 3):
        store.put("panel-a", version, _bufs())
    assert store.get("panel-a", 1) is None
    assert store.versions("panel-a") == [2, 3]


def test_store_retains_several_frames_by_default():
    store = xc.BufferStore()
    for version in range(1, xc.FRAME_HISTORY + 1):
        store.put("panel-a", version, _bufs())
    assert store.get("panel-a", 1) is not None


def _frame_of(nbytes: int) -> list:
    """Column buffers carrying *nbytes* of payload."""
    return [memoryview(np.zeros(nbytes // 8, dtype=np.float64).tobytes())]


def test_store_keeps_every_frame_of_a_live_sized_stream():
    """Live frames are tens of KB: 512 of them fit the budget, so the byte
    budget never shortens the window the 60 Hz panels need."""
    store = xc.BufferStore()
    bufs = _frame_of(32 * 1024)
    for version in range(1, xc.FRAME_HISTORY + 89):
        store.put("panel-a", version, bufs)
    assert store.versions("panel-a") == list(range(89, xc.FRAME_HISTORY + 89))


def test_store_keeps_only_a_budget_of_4_mib_photo_frames():
    """A photo-underlay map frame is about 4 MiB. 512 of them would be 2 GiB
    per panel; the budget keeps floor(32 MiB / frame) of the newest."""
    store = xc.BufferStore()
    bufs = _frame_of(4 * 1024 * 1024)
    frame = len(xc.encode_buffers(bufs))
    for version in range(1, 21):
        store.put("panel-a", version, bufs)
    kept = xc.FRAME_BUDGET_BYTES // frame
    assert kept == 7  # 4 MiB of columns plus the frame header tops 4 MiB
    assert store.versions("panel-a") == list(range(21 - kept, 21))
    assert store.get("panel-a", 20 - kept) is None  # evicted
    assert store.get("panel-a", 20) is not None  # newest


def test_store_keeps_the_newest_few_frames_even_over_budget():
    """The browser fetches version N while N+1 is published, so a panel whose
    every frame is over budget still serves its newest FRAME_MIN_KEEP."""
    store = xc.BufferStore(budget_bytes=1000)
    bufs = _frame_of(2000)
    for version in range(1, 11):
        store.put("panel-a", version, bufs)
    assert store.versions("panel-a") == list(range(11 - xc.FRAME_MIN_KEEP, 11))
    assert xc.FRAME_MIN_KEEP == 4


def test_store_always_serves_the_newest_version():
    store = xc.BufferStore(budget_bytes=100_000)
    sizes = [10, 200_000, 50, 90_000, 300_000, 8, 60_000]
    for version, nbytes in enumerate(sizes, start=1):
        store.put("panel-a", version, _frame_of(max(nbytes, 8)))
        assert store.get("panel-a", version) is not None


def test_store_history_is_per_panel():
    store = xc.BufferStore(history=1)
    store.put("panel-a", 1, _bufs())
    store.put("panel-b", 1, _bufs())
    assert store.get("panel-a", 1) is not None
    assert store.get("panel-b", 1) is not None


def test_store_forgets_the_least_recently_used_panel_past_the_cap():
    store = xc.BufferStore(max_panels=2)
    store.put("a", 1, _bufs())
    store.put("b", 1, _bufs())
    store.put("a", 2, _bufs())  # a is now newer than b
    store.put("c", 1, _bufs())
    assert store.versions("b") == []
    assert store.versions("a") == [1, 2]
    assert store.versions("c") == [1]


def test_store_reports_no_versions_for_an_unknown_panel():
    assert xc.BufferStore().versions("nope") == []


def test_store_drop_removes_the_panel():
    store = xc.BufferStore()
    store.put("panel-a", 1, _bufs())
    store.drop("panel-a")
    assert store.get("panel-a", 1) is None


def _client(store):
    api = FastAPI()
    api.include_router(xc.make_buffer_router(store))
    return TestClient(api)


def test_route_serves_octet_stream_for_a_live_panel():
    store = xc.BufferStore()
    store.put("panel-a", 7, _bufs())
    resp = _client(store).get("/xy/buffers/panel-a?v=7")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/octet-stream"
    assert len(resp.content) > 0


def test_route_404s_on_an_unknown_panel():
    assert _client(xc.BufferStore()).get("/xy/buffers/ghost?v=1").status_code == 404


def test_route_404s_on_a_stale_version():
    store = xc.BufferStore()
    store.put("panel-a", 7, _bufs())
    assert _client(store).get("/xy/buffers/panel-a?v=6").status_code == 404


def test_route_requires_the_version_query_param():
    store = xc.BufferStore()
    store.put("panel-a", 7, _bufs())
    assert _client(store).get("/xy/buffers/panel-a").status_code == 422


def test_copy_client_asset_places_the_esm(tmp_path):
    dest = xc.copy_client_asset(str(tmp_path))
    assert dest.endswith(xc.CLIENT_ASSET_NAME)
    written = tmp_path / xc.CLIENT_ASSET_NAME
    assert written.exists()
    # The real bundle is ~400 KB; a truncated copy is a silent disaster.
    assert written.stat().st_size > 100_000


def test_copy_client_asset_strips_bit_cast_nan(tmp_path):
    # Firefox on Linux/NVIDIA cannot compile uintBitsToFloat (GLSL < 330), so
    # every chart on that stack stayed blank.
    xc.copy_client_asset(str(tmp_path))
    written = (tmp_path / xc.CLIENT_ASSET_NAME).read_text(encoding="utf-8")
    assert "uintBitsToFloat" not in written
    assert written.count("uniform highp float xyNanZero;") == 1


def test_patch_client_nan_refuses_a_moved_anchor():
    assert xc.patch_client_nan("no nan here") == "no nan here"
    with pytest.raises(RuntimeError):
        xc.patch_client_nan("return uintBitsToFloat(0x7fc00000u);")


def test_copy_client_asset_is_idempotent(tmp_path):
    first = xc.copy_client_asset(str(tmp_path))
    second = xc.copy_client_asset(str(tmp_path))
    assert first == second


def test_xy_chart_builds_a_component():
    comp = xc.xy_chart(
        spec={}, buffer_url="/xy/buffers/x?v=0", layout="", height="320px"
    )
    assert comp is not None


def test_xy_chart_touches_the_bundle_only_on_the_client():
    """A WebGL canvas cannot be server-rendered.

    Asserts the property rather than the base class. NoSSRComponent was the
    original vehicle, but it exists to emit `import('<library>')` for an npm
    package and raises "Undefined library" without one -- which broke the
    frontend export the moment panels actually resolved and the component was
    first constructed. What guarantees client-only execution is that the shim
    imports the bundle and calls render() inside a useEffect; server rendering
    emits an empty div.
    """
    code = xc.XYChart()._get_custom_code()  # type: ignore[reportCallIssue]
    before_effect, _, after_effect = code.partition("useEffect")
    assert "import(" not in before_effect, "bundle imported outside useEffect"
    assert "import(" in after_effect and "clientUrl" in after_effect
    assert "xy-client" in after_effect
    assert "st.attach(mod" in after_effect


def test_shim_declares_the_six_model_members_the_bundle_requires():
    """The bundle's render({model, el}) drives everything through these.

    A substring check only proves the tokens are present, so it is a smoke test,
    not a guarantee -- the behavioral tests below are what actually constrain the
    controller.
    """
    code = xc.XYChart()._get_custom_code()  # type: ignore[reportCallIssue]
    for member in ("get", "send", "on", "off", "change:spec", "change:buffers"):
        assert member in code, f"shim is missing '{member}'"


def test_shim_references_the_bundles_exported_entry_points():
    code = xc.XYChart()._get_custom_code()  # type: ignore[reportCallIssue]
    assert "render" in code
    assert "decodeFrame" in code


# --- Behavioral tests for the shim controller -------------------------------
#
# The controller holds every piece of shim logic that can be wrong, with no JSX
# and no React, precisely so a JS runtime can execute it here. Substring
# assertions previously let a stale-closure bug ship: `refetch` captured the
# mount-time URL, so a chart painted once and then silently froze. These run the
# real code instead.

_JS_RUNTIME = shutil.which("node")

_HARNESS = """
%(controller)s

const calls = [];
globalThis.fetch = async (url) => {
  calls.push(url);
  if (url === "/fail") return { ok: false };
  return { ok: true, arrayBuffer: async () => new ArrayBuffer(8) };
};

// Stand-in for the xy bundle. `render` records the buffers it was handed at
// mount time, which is what the null-payload crash was about.
const renders = [];
let destroyed = 0;
const fakeModule = {
  decodeFrame: (raw) => ({ message: {}, buffers: ["colX", "colY"], byteLength: 8 }),
  render: ({ model, el }) => {
    renders.push(model.get("buffers"));
    return () => { destroyed += 1; };
  },
};

const events = [];
const st = createController({ spec: {v: 1}, onSelect: null });
st.model.on("change:spec", () => events.push("spec"));
st.model.on("change:buffers", () => events.push("buffers"));

const out = {};
(async () => {
  // Queued before the bundle lands: decodeFrame lives in it, so nothing can
  // be fetched yet.
  await st.refetch("/xy/buffers/p?v=1");
  out.queuedBeforeAttach = calls.length === 0 && st.pendingUrl === "/xy/buffers/p?v=1";
  out.notMountedBeforeAttach = renders.length === 0;

  const listeners = {};
  const fakeEl = { addEventListener: (name, cb) => { listeners[name] = cb; } };
  st.attach(fakeModule, fakeEl);
  await new Promise((r) => setTimeout(r, 0));
  out.flushedPendingUrl = calls[0];

  // render() must not have run until a payload existed: it decodes
  // model.get("buffers") synchronously and throws TypeError on null.
  out.renderCount = renders.length;
  out.mountedWithBuffers = renders[0];

  // The bug this guards: a later call must use the URL it is given.
  await st.refetch("/xy/buffers/p?v=2");
  await st.refetch("/xy/buffers/p?v=3");
  out.lastFetched = calls[calls.length - 1];
  out.allUrls = calls.slice();

  // Both change events fire per post-mount refetch (the in-place append path).
  out.events = events.slice();

  // A failed fetch keeps the previous frame rather than blanking it.
  const before = st.buffers;
  await st.refetch("/fail");
  out.keptFrameOnFailure = st.buffers === before;

  // Selection travels back to Reflex through model.send.
  let received = null;
  st.onSelect = (msg) => { received = msg; };
  st.model.send({ type: "select", rows: [1, 2] });
  out.selectPayload = received;
  received = null;
  st.model.send({ type: "hover" });
  out.nonSelectIgnored = received === null;

  // A click arrives as xy's `xy:click` DOM event on the host element.
  listeners["xy:click"]({ detail: { x: 1.5, y: -2, trace: 0, index: 3, row: {} } });
  out.clickPayload = received;
  received = null;
  listeners["xy:click"]({ detail: { x: null, y: 2 } });
  out.clickWithoutCoordsIgnored = received === null;

  // A trace added or removed cannot be applied in place; the view is rebuilt.
  st.applyLayout("0:line:a");
  out.sameLayoutKeepsView = destroyed === 0 && st.mounted === true;
  st.applyLayout("0:line:a|1:line:b");
  out.layoutChangeTearsDown = destroyed === 1 && st.mounted === false;
  await st.refetch("/xy/buffers/p?v=4");
  out.remountedAfterLayoutChange = renders.length === 2;

  // --- spec/buffers pairing, and coalescing a tick faster than the fetch ---
  //
  // Only one request is outstanding per chart: a fetch per tick outruns the
  // browser's ~6 connections per origin once the round trip exceeds the tick --
  // which it does through the frontend's proxy -- and each queued request
  // carries the version current when it was queued, so the version asked for
  // falls behind without bound and every fetch misses the retained window.
  //
  // The spec must also be the one that describes the buffers that arrived, not
  // whatever the panel has published since: mismatched, xy throws "column
  // extends past chart payload" from _columnView at mount, which has no
  // validator, or silently fails c(spec, buffers) on the append path.
  const specAt = (n) => ({ seq: n, append: { seq: n, affected: [0] } });
  let issued = 0;
  const pend = [];
  globalThis.fetch = async (url) => {
    issued += 1;
    const bytes = url === "/b?v=1" ? 8 : 16;
    return new Promise((res) => pend.push(() => res({
      ok: true, arrayBuffer: async () => new ArrayBuffer(bytes),
    })));
  };
  // Both halves of what render() reads, recorded together: the defect is not a
  // wrong spec or wrong buffers, it is a mismatched *pair*.
  const renderedPairs = [];
  const slowModule = {
    decodeFrame: (raw) => ({
      message: {},
      buffers: [raw.byteLength === 16 ? "v2" : "v1"],
      byteLength: raw.byteLength,
    }),
    render: ({ model }) => {
      renderedPairs.push({
        specSeq: (model.get("spec") || {}).seq,
        bufTag: (model.get("buffers") || [])[0],
      });
      return () => {};
    },
  };
  const st2 = createController({ spec: specAt(1), onSelect: null });
  st2.attach(slowModule, { addEventListener: () => {} });
  st2.spec = specAt(1);
  const p1 = st2.refetch("/b?v=1");   // issued
  // Nine more ticks while it is outstanding; every one must coalesce.
  for (let seq = 2; seq <= 10; seq += 1) {
    st2.spec = specAt(seq);
    st2.refetch("/b?v=" + seq);
  }
  out.issuedWhileBusy = issued;
  out.queuedUrlWhileBusy = st2.queuedUrl;

  pend[0]();                          // v=1 lands: mounts, then drains
  await p1;
  await new Promise((r) => setTimeout(r, 0));
  out.mountSpecSeq = renderedPairs.length ? renderedPairs[0].specSeq : null;
  out.mountBufTag = renderedPairs.length ? renderedPairs[0].bufTag : null;
  out.mountCount = renderedPairs.length;
  out.issuedAfterDrain = issued;
  out.drainedUrl = st2.lastUrl;

  if (pend[1]) pend[1]();             // the drained request completes
  await new Promise((r) => setTimeout(r, 0));
  out.appliedSeqAtEnd = st2.appliedSeq;

  console.log(JSON.stringify(out));
})();
"""


def _run_controller_harness():
    """Execute the shim controller under Node and return its result dict."""
    # Only called from tests gated by skipif(_JS_RUNTIME is None), but that
    # guard is invisible to pyright across the function boundary.
    assert _JS_RUNTIME is not None
    controller = xc._SHIM_CONTROLLER_JS
    script = _HARNESS % {"controller": controller}
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "harness.mjs")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(script)
        proc = subprocess.run(
            [_JS_RUNTIME, path], capture_output=True, text=True, timeout=60
        )
    assert proc.returncode == 0, f"harness failed:\n{proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_controller_refetch_uses_the_url_it_is_given_not_a_captured_one():
    """The regression guard: a captured URL freezes the chart after one paint.

    `version` changes every render tick and BufferStore keeps only the newest
    version, so a stale URL 404s, the !ok guard holds the previous frame, and
    updates stop silently.
    """
    out = _run_controller_harness()
    assert out["lastFetched"] == "/xy/buffers/p?v=3"
    assert "/xy/buffers/p?v=2" in out["allUrls"]


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_controller_renders_the_spec_that_matches_the_buffers_it_fetched():
    """The regression guard for "column extends past chart payload".

    On a station the buffer route is proxied frontend->backend, so a fetch can
    outlast the render tick. The panel has published a larger spec by the time
    the response lands, and pairing them describes more points than the buffers
    hold -- xy throws from ``_columnView`` at mount, which has no validator, or
    fails ``c(spec, buffers)`` on the append path and drops the frame silently.
    Either way the chart never draws and the server logs stay clean.

    The assertion is that the two halves *agree*: spec ``seq: 2`` must be
    rendered against the buffers tagged ``v2``. Before the fix the mount paired
    ``seq: 2`` with ``v1``.
    """
    out = _run_controller_harness()
    assert out["mountCount"] == 1
    # The invariant is that the two halves AGREE -- not which version wins.
    # Whichever response lands first is fine to mount on, because it is
    # internally consistent and the next one supersedes it. Before the fix the
    # mount paired spec seq 2 with v1's buffers, which is neither.
    pair = (out["mountSpecSeq"], out["mountBufTag"])
    assert pair in {(1, "v1"), (2, "v2")}, f"mismatched pair at mount: {pair}"
    # Nine ticks landed while v=1 was outstanding, so without the fix the mount
    # would pair spec seq 10 with v1's buffers.
    assert pair == (1, "v1")


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_controller_never_regresses_to_an_older_frame():
    """A late response must not overwrite a newer one already applied.

    The guard is monotonic on ``spec.append.seq``: an older frame is dropped
    however late it lands, while anything newer than what is drawn is applied.
    """
    out = _run_controller_harness()
    assert out["mountCount"] == 1, "a second view was built for the same chart"
    # Applied v=1 at mount, then the drained v=10 -- never back down.
    assert out["appliedSeqAtEnd"] == 10


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_controller_keeps_one_fetch_outstanding_per_chart():
    """Ticking faster than the round trip must not build a request backlog.

    A fetch per tick outruns the browser's ~6 connections per origin, and each
    queued request carries the version current when it was queued -- so the
    version asked for falls behind without bound. A station sat ~35 versions
    below the retained window whether that window held 64 frames or 512, every
    fetch missing, charts scrolling with no line.
    """
    out = _run_controller_harness()
    assert out["issuedWhileBusy"] == 1, "ten ticks issued more than one request"
    assert out["queuedUrlWhileBusy"] == "/b?v=10", "the newest URL was not held"
    # Draining issues exactly one more, for the newest URL rather than the next.
    assert out["issuedAfterDrain"] == 2
    assert out["drainedUrl"] == "/b?v=10"
    # And it converges on that newest version rather than walking the backlog.
    assert out["appliedSeqAtEnd"] == 10


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_controller_queues_a_refetch_until_the_bundle_is_ready():
    out = _run_controller_harness()
    assert out["queuedBeforeAttach"] is True
    assert out["flushedPendingUrl"] == "/xy/buffers/p?v=1"


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_controller_does_not_render_before_a_payload_exists():
    """The crash this guards, reported from a live browser:

        TypeError: chart payload must be an ArrayBuffer or ArrayBuffer view

    xy's render() decodes model.get("buffers") synchronously, so mounting it
    with a null payload throws and the panel never appears. Mounting has to
    wait for the first frame rather than fetch after the fact.
    """
    out = _run_controller_harness()
    assert out["notMountedBeforeAttach"] is True
    assert out["renderCount"] == 1


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_controller_hands_the_renderer_the_buffer_list_not_the_frame_wrapper():
    """decodeFrame returns {message, buffers, version, byteLength}.

    A split-layout spec indexes columns into a buffer LIST, so passing the
    wrapper object fails xy's split check outright.
    """
    out = _run_controller_harness()
    assert out["mountedWithBuffers"] == ["colX", "colY"]


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_controller_rebuilds_the_view_when_the_trace_set_changes():
    """xy's update path swaps columns for traces the view already has; it
    cannot add or remove one. A live stream gaining a series must therefore
    rebuild, not update."""
    out = _run_controller_harness()
    assert out["sameLayoutKeepsView"] is True
    assert out["layoutChangeTearsDown"] is True
    assert out["remountedAfterLayoutChange"] is True


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_controller_fires_both_change_events_per_successful_refetch():
    """The bundle's in-place append path listens for each event separately."""
    out = _run_controller_harness()
    # Three fetches follow the mount; the mounting fetch itself paints
    # through render() rather than through the change events.
    assert out["events"].count("spec") == 2
    assert out["events"].count("buffers") == 2


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_controller_keeps_the_last_good_frame_when_a_fetch_fails():
    out = _run_controller_harness()
    assert out["keptFrameOnFailure"] is True


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_controller_dispatches_a_select_message_to_on_select():
    """model.send is how the bundle reports selection back to Reflex."""
    out = _run_controller_harness()
    assert out["selectPayload"] == {"type": "select", "rows": [1, 2]}
    assert out["nonSelectIgnored"] is True


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_controller_forwards_a_chart_click_to_on_select():
    """Clicks never reach model.send; only the DOM event carries them."""
    out = _run_controller_harness()
    assert out["clickPayload"] == {
        "type": "click",
        "x": 1.5,
        "y": -2,
        "trace": 0,
        "index": 3,
    }
    assert out["clickWithoutCoordsIgnored"] is True


_LAYOUT_RACE_HARNESS = """
%(controller)s

const pend = {};
globalThis.fetch = async (url) =>
  new Promise((res) => {
    pend[url] = () => res({ ok: true, arrayBuffer: async () => new ArrayBuffer(8) });
  });
let lastUrl = null;
const renders = [];
const fakeModule = {
  decodeFrame: () => ({ message: {}, buffers: [lastUrl], byteLength: 8 }),
  render: ({ model }) => {
    renders.push({ spec: (model.get("spec") || {}).name, buf: model.get("buffers")[0] });
    return () => {};
  },
};
const specAt = (n, name) => ({ name, append: { seq: n, affected: [0] } });
const tick = () => new Promise((r) => setTimeout(r, 0));
const land = async (url) => { lastUrl = url; pend[url](); await tick(); await tick(); };

// What the React effect does on every prop change, in this order.
const effect = (st, spec, layout, url) => {
  st.spec = spec;
  st.applyLayout(layout);
  st.refetch(url);
};

const out = {};
(async () => {
  const st = createController({ spec: specAt(4, "nmol"), onSelect: null });
  st.attach(fakeModule, { addEventListener: () => {} });
  effect(st, specAt(4, "nmol"), "nmol", "/b?v=4");
  await land("/b?v=4");                       // mounted on the nanomoles layout
  effect(st, specAt(5, "nmol"), "nmol", "/b?v=5");  // still in flight...
  effect(st, specAt(6, "frac"), "frac", "/b?v=6");  // ...when the unit changes
  await land("/b?v=5");                       // the stale frame lands first
  if (pend["/b?v=6"]) await land("/b?v=6");
  out.renders = renders;
  out.appliedSeq = st.appliedSeq;
  console.log(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_a_frame_in_flight_across_a_layout_change_is_not_mounted():
    """The rebuilt view must come from the new layout's frame, never the old.

    A layout change resets ``appliedSeq`` so the rebuild accepts any version.
    A fetch issued before the change and landing after it was therefore
    accepted and mounted the view from the *old* spec (the composition map's
    previous unit: its colorbar and trace name). The new frame then arrived on
    the in-place path, which swaps columns only, and with ``st.layout`` already
    equal to the new token every later Plot stayed in place on the stale view.
    """
    assert _JS_RUNTIME is not None
    script = _LAYOUT_RACE_HARNESS % {"controller": xc._SHIM_CONTROLLER_JS}
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "race.mjs")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(script)
        proc = subprocess.run(
            [_JS_RUNTIME, path], capture_output=True, text=True, timeout=60
        )
    assert proc.returncode == 0, f"harness failed:\n{proc.stderr}"
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["renders"] == [
        {"spec": "nmol", "buf": "/b?v=4"},
        {"spec": "frac", "buf": "/b?v=6"},
    ]
    assert out["appliedSeq"] == 6


def test_component_passes_the_current_url_into_refetch():
    """Guards the wiring the controller tests cannot reach.

    The four Node tests exercise ``createController`` only. The bug that shipped
    lived in the React wrapper, which called ``st.refetch()`` with no argument —
    and the controller's own ``if (!url) return;`` would swallow that silently
    while every controller test still passed. No JSX runtime is available here,
    so this asserts the wiring textually rather than by execution.
    """
    component = xc._SHIM_COMPONENT_JS
    assert "st.refetch(bufferUrl)" in component, "wrapper must pass the live URL"
    assert re.search(r"st\.refetch\(\s*\)", component) is None, (
        "wrapper calls refetch with no argument; the controller would no-op "
        "silently and the chart would freeze after one paint"
    )


def test_a_panel_that_is_only_read_is_not_evicted_before_one_only_written():
    store = xc.BufferStore(max_panels=2)
    store.put("static", 1, _bufs())
    store.put("live", 1, _bufs())
    assert store.get("static", 1) is not None  # on screen, read but never re-put
    store.put("other", 1, _bufs())  # forces one eviction
    assert store.versions("static") == [1]
    assert store.versions("live") == []


_HOVER_HARNESS = """
%(controller)s
const got = [];
const st = createController({ spec: {}, onSelect: null, onHover: (m) => got.push(m) });
const listeners = {};
st.attach({ decodeFrame: () => ({ buffers: [] }), render: () => () => {} },
          { addEventListener: (n, cb) => { listeners[n] = cb; } });
const out = {};
// a chart that never asked for hover installs no tooltip observer
let observers = 0;
globalThis.MutationObserver = class { constructor() { observers += 1; } observe() {} disconnect() {} };
const plain = createController({ spec: {}, onSelect: null });
plain.attach({ decodeFrame: () => ({ buffers: [] }), render: () => () => {} },
             { nodeType: 1, addEventListener: () => {} });
out.plainObservers = observers;
const hov = createController({ spec: {}, onSelect: null, onHover: () => {} });
hov.attach({ decodeFrame: () => ({ buffers: [] }), render: () => () => {} },
           { nodeType: 1, addEventListener: () => {} });
out.hoverObservers = observers;
listeners["xy:hover"]({ detail: { points: [{ trace: "nodes:44", index: 2 }] } });
listeners["xy:hover"]({ detail: { active: true } });  // no point: ignored
out.hover = got.slice();
// moving onto empty plot: xy hides its tooltip (display:none), nothing else
const tip = { dataset: { xySlot: "tooltip" }, style: { display: "none" } };
st.onTooltipMutation([{ target: { dataset: {}, style: { display: "none" } } }]);
out.otherElementIgnored = got.length === 1;
st.onTooltipMutation([{ target: tip }]);
st.onTooltipMutation([{ target: tip }]);  // a second hide is not a second leave
out.afterLeave = got.slice();
listeners["xy:hover"]({ detail: { points: [{ trace: "nodes:44", index: 0 }] } });
listeners["xy:leave"]();
out.afterPointerLeave = got.slice(2);
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_controller_forwards_hover_and_both_kinds_of_leave():
    assert _JS_RUNTIME is not None
    script = _HOVER_HARNESS % {"controller": xc._SHIM_CONTROLLER_JS}
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "h.mjs")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(script)
        proc = subprocess.run(
            [_JS_RUNTIME, path], capture_output=True, text=True, timeout=60
        )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["plainObservers"] == 0 and out["hoverObservers"] == 1
    assert out["hover"] == [{"trace": "nodes:44", "index": 2}]
    assert out["otherElementIgnored"] is True
    assert out["afterLeave"] == [
        {"trace": "nodes:44", "index": 2},
        {"trace": "", "index": -1},
    ]
    assert out["afterPointerLeave"] == [
        {"trace": "nodes:44", "index": 0},
        {"trace": "", "index": -1},
    ]


def test_the_component_declares_and_passes_on_hover():
    assert "on_hover" in xc.XYChart.get_event_triggers()
    assert (
        "onHover" in xc._SHIM_COMPONENT_JS
        and "st.onHover = onHover" in xc._SHIM_COMPONENT_JS
    )


# ---- pulse overlay (browser-side animation) ----------------------------------


def _run_js(body: str) -> dict:
    """Run ``body`` after the controller source under Node; it prints one JSON line."""
    assert _JS_RUNTIME is not None
    script = xc._SHIM_CONTROLLER_JS + "\n" + body
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "p.mjs")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(script)
        proc = subprocess.run(
            [_JS_RUNTIME, path], capture_output=True, text=True, timeout=60
        )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


_JS_GEOM = """
const dist = (p, a, b) => {  // distance from p to segment a-b
  const dx = b[0]-a[0], dy = b[1]-a[1], L2 = dx*dx+dy*dy || 1;
  const t = Math.max(0, Math.min(1, ((p[0]-a[0])*dx + (p[1]-a[1])*dy) / L2));
  return Math.hypot(p[0]-(a[0]+t*dx), p[1]-(a[1]+t*dy));
};
const onPath = (p, px) => Math.min(...px.slice(1).map((q, i) => dist(p, px[i], q)));
"""


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_pulse_lane_is_left_of_travel_so_directions_take_opposite_sides():
    out = _run_js(_JS_GEOM + """
// a vertical edge on screen: 200 px, going DOWN (y grows) for the outbound pulse
const down = [[50, 10], [50, 110], [50, 210]];
const up = down.slice().reverse();
const out = {};
const lastX = (px) => { const s = pulseSegment(px, 0.5, 22, 3.5); return s[s.length-1][0]; };
out.downX = lastX(down);            // left of a downward travel on a y-down screen is +x
out.upX = lastX(up);                // the return pulse rides the other side
out.laneZero = pulseSegment(down, 0.5, 22, 0).every((p) => p[0] === 50);
out.laneMag = Math.abs(out.downX - 50);
// the opposite lanes hold on a curved path too: offsets flip sign pointwise
const curve = [[10,10],[40,60],[90,100],[160,120]];
const f = pulseSegment(curve, 0.5, 22, 3.5), r = pulseSegment(curve.slice().reverse(), 0.5, 22, 3.5);
const gap = (s, px) => s.map((p) => onPath(p, px));
out.curveOffsets = [gap(f, curve), gap(r, curve)].map((a) => a.every((d) => Math.abs(d - 3.5) < 0.6));
console.log(JSON.stringify(out));
""")
    assert out["downX"] > 50 and out["upX"] < 50
    assert out["laneZero"] is True and out["laneMag"] == pytest.approx(3.5)
    assert out["curveOffsets"] == [True, True]


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_pulse_position_at_fraction_s_follows_the_path_and_the_view():
    out = _run_js(_JS_GEOM + """
const out = {};
// straight 300 px path, lane 0: the head sits at s*(L+seg) along it
const px = [[0, 0], [100, 0], [300, 0]];
const seg = 20;
const at = (s) => { const g = pulseSegment(px, s, seg, 0); return g[g.length-1]; };
out.mid = at(150 / 320);                 // head at 150 px
out.start = pulseSegment(px, 0, seg, 0); // nothing yet: head == tail == 0
out.end = pulseSegment(px, 1, seg, 0);   // gone: tail reached the end
out.tail = pulseSegment(px, 150 / 320, seg, 0)[0];
// every vertex of a curved pulse lies on the curve at lane 0
const curve = [[0,0],[30,40],[80,70],[150,75],[200,20]];
out.onCurve = [0.1, 0.4, 0.8].every((s) => pulseSegment(curve, s, 22, 0).every((p) => onPath(p, curve) < 1e-6));
// data -> pixels: fixed domain, fixed padding, y inverted; follows a resize
const view = { x: [-1, 1], y: [-1, 1], pad: 8 };
out.px = pulsePixelPath([[-1, 1], [0, 0], [1, -1]], view, 720, 360);
out.px2 = pulsePixelPath([[-1, 1], [1, -1]], view, 400, 200);
console.log(JSON.stringify(out));
""")
    assert out["mid"] == pytest.approx([150, 0])
    assert out["tail"] == pytest.approx([130, 0])
    assert out["start"] == [] and out["end"] == []
    assert out["onCurve"] is True
    assert out["px"] == [[8, 8], [360, 180], [712, 352]]
    assert out["px2"] == [[8, 8], [392, 192]]  # recomputed from the new size


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_pulses_start_from_receipt_expire_and_are_never_replayed():
    out = _run_js("""
const st = createController({ spec: {} });
const path = [[0, 0], [1, 1]];
const item = (id, start_in, dur) => ({ id, dir: "fwd", color: "#111", path, start_in, dur });
const view = { x: [-1, 1], y: [-1, 1], pad: 8 };
const out = {};
st.setPulses({ view, items: [item("a", 0, 1.0), item("b", 3.0, 1.0), item("late", -5, 1.0)] }, 1000);
out.queued = st.pulses.map((p) => p.id);            // "late" was over on arrival
out.startA = st.pulses[0].start;                    // receipt + start_in, no server clock
out.startB = st.pulses[1].start;
out.half = st.activePulses(1500).map((p) => [p.id, p.s]);
// the tab was hidden: it returns long after both ended -> nothing to replay
out.back = st.activePulses(60000).map((p) => p.id);
out.left = st.pulses.length;
// the same descriptor re-published is applied once
st.setPulses({ view, items: [item("c", 0, 1.0)] }, 70000);
st.setPulses({ view, items: [item("c", 0, 1.0)] }, 70100);
out.once = st.pulses.filter((p) => p.id === "c").length;
console.log(JSON.stringify(out));
""")
    assert out["queued"] == ["a", "b"]
    assert out["startA"] == 1000 and out["startB"] == 4000
    assert out["half"] == [["a", 0.5]]
    assert out["back"] == [] and out["left"] == 0
    assert out["once"] == 1


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_no_overlay_without_opt_in_and_one_loop_with_it():
    out = _run_js("""
let raf = 0, canvases = 0;
globalThis.requestAnimationFrame = (cb) => { raf += 1; return raf; };
globalThis.document = { createElement: () => { canvases += 1; return { style: {}, dataset: {} }; } };
const view = { x: [-1, 1], y: [-1, 1], pad: 8 };
const batch = { view, items: [{ id: "a", dir: "fwd", color: "#111", path: [[0,0],[1,1]], start_in: 0, dur: 1 }] };
const host = { clientWidth: 100, clientHeight: 100, appendChild() {}, addEventListener() {} };
const out = {};
// a chart that never opted in: no prop -> setPulses(undefined), nothing scheduled or created
const plain = createController({ spec: {} });
plain.attach({ decodeFrame: () => ({ buffers: [] }), render: () => () => {} }, host);
plain.setPulses(undefined, 0);
out.plain = { raf, canvases, items: plain.pulses.length, on: plain.pulsesOn };
// a batch handed to a chart that has not opted in is ignored too
plain.pulsesOn = false;
out.ignored = plain.pulses.length;
// an opted-in chart: one rAF loop however many batches arrive, none while idle
const on = createController({ spec: {} });
on.attach({ decodeFrame: () => ({ buffers: [] }), render: () => () => {} }, host);
on.setPulses({ view, items: [] }, 0);
out.idleRaf = raf;
on.setPulses(batch, 0);
on.setPulses({ view, items: [{ ...batch.items[0], id: "b" }] }, 0);
out.loopRaf = raf;
console.log(JSON.stringify(out));
""")
    assert out["plain"] == {"raf": 0, "canvases": 0, "items": 0, "on": False}
    assert out["ignored"] == 0
    assert out["idleRaf"] == 0 and out["loopRaf"] == 1


def test_the_shim_opts_the_overlay_in_only_when_pulses_is_passed():
    js = xc._SHIM_COMPONENT_JS
    assert "setPulses(pulses, performance.now())" in js
    assert "pulses !== undefined || nodes !== undefined || progress !== undefined" in js
    assert "setProgress(progress)" in js and "progress" in xc.XYChart.get_props()
    from helao.ui.reflex import plots

    plain = plots.chart(rx_var("s"), rx_var("u"), rx_var("l"))
    assert "pulses" not in str(plain)
    with_pulses = plots.chart(rx_var("s"), rx_var("u"), rx_var("l"), pulses=rx_var("p"))
    assert "pulses" in str(with_pulses)


def rx_var(name):
    import reflex as rx

    return rx.Var(name)


_JS_ENV = """
let T = 0;
Object.defineProperty(globalThis, "performance", { value: { now: () => T }, configurable: true });
const calls = { raf: 0, cancelled: [], removed: 0, strokes: 0, clears: 0, listeners: [], unlistened: [] };
let queue = new Map(), nextId = 1;
globalThis.requestAnimationFrame = (cb) => { calls.raf += 1; queue.set(nextId, cb); return nextId++; };
globalThis.cancelAnimationFrame = (id) => { calls.cancelled.push(id); queue.delete(id); };
const ctx = { setTransform() {}, beginPath() {}, moveTo() {}, lineTo() {},
  clearRect() { calls.clears += 1; }, stroke() { calls.strokes += 1; } };
globalThis.document = {
  visibilityState: "visible",
  addEventListener: (n, cb) => calls.listeners.push(n),
  removeEventListener: (n, cb) => calls.unlistened.push(n),
  createElement: () => ({ style: {}, dataset: {}, width: 0, height: 0, isConnected: false,
    getContext: () => ctx, remove() { calls.removed += 1; } }),
};
const host = { clientWidth: 100, clientHeight: 100, addEventListener() {},
  appendChild(c) { c.isConnected = true; } };
const view = { x: [-1, 1], y: [-1, 1], pad: 8 };
const item = (id, start_in = 0, dur = 1) =>
  ({ id, dir: "fwd", color: "#111", path: [[0, 0], [1, 1]], start_in, dur });
const make = () => {
  const st = createController({ spec: {} });
  st.attach({ decodeFrame: () => ({ buffers: [] }), render: () => () => {} }, host);
  return st;
};
// run the pending animation frame callbacks once, at time t
const runFrames = (t) => { const cbs = [...queue.values()]; queue = new Map(); T = t; cbs.forEach((cb) => cb(t)); };
"""


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_a_hidden_tab_does_not_accumulate_pulses():
    """rAF never fires while hidden, so setPulses itself must drop ended pulses."""
    out = _run_js(_JS_ENV + """
document.visibilityState = "hidden";
const st = make();
let worst = 0;
for (let i = 0; i < 60; i++) {
  T = i * 1000;                          // a batch every second, each pulse lasts 1 s
  st.setPulses({ view, items: [item("p" + i)] }, T);
  worst = Math.max(worst, st.pulses.length);
}
console.log(JSON.stringify({ worst, final: st.pulses.length, drawn: calls.strokes }));
""")
    assert out["worst"] <= 2 and out["final"] <= 2
    assert out["drawn"] == 0  # nothing ran, nothing was drawn


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_dispose_cancels_the_frame_removes_the_canvas_and_the_listener():
    out = _run_js(_JS_ENV + """
const st = make();
st.setPulses({ view, items: [item("a", 0, 5)] }, 0);
runFrames(100);                           // draws: creates + attaches the canvas, re-arms rAF
const armed = st.raf;
st.dispose();
console.log(JSON.stringify({ armed, cancelled: calls.cancelled, removed: calls.removed,
  listened: calls.listeners, unlistened: calls.unlistened, rafAfter: st.raf,
  pending: queue.size }));
""")
    assert out["armed"] is not None
    assert out["cancelled"] == [out["armed"]] and out["pending"] == 0
    assert out["rafAfter"] is None
    assert out["removed"] == 1
    assert out["listened"] == ["visibilitychange"]
    assert out["unlistened"] == ["visibilitychange"]


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_returning_to_a_visible_tab_drops_ended_pulses_and_a_hidden_one_does_not():
    out = _run_js(_JS_ENV + """
const st = make();
st.setPulses({ view, items: [item("a", 0, 1), item("b", 0, 1)] }, 0);
T = 60000;                                // a minute passed in the background
document.visibilityState = "hidden";
st.onVisible();                           // still hidden: nothing happens
const whileHidden = st.pulses.length;
document.visibilityState = "visible";
st.onVisible();
console.log(JSON.stringify({ whileHidden, after: st.pulses.length, strokes: calls.strokes }));
""")
    assert out["whileHidden"] == 2
    assert out["after"] == 0 and out["strokes"] == 0  # nothing replayed


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_the_frame_loop_stops_after_the_last_pulse_and_the_last_frame_clears():
    out = _run_js(_JS_ENV + """
const st = make();
st.setPulses({ view, items: [item("a", 0, 1)] }, 0);
const log = [];
for (const t of [100, 500, 900]) { runFrames(t); log.push([t, calls.strokes, calls.clears, queue.size]); }
const before = { strokes: calls.strokes, clears: calls.clears, raf: calls.raf };
runFrames(1500);                          // the pulse ended: this frame clears and stops
const after = { strokes: calls.strokes, clears: calls.clears, raf: calls.raf, queued: queue.size, id: st.raf };
runFrames(1600);                          // nothing is pending any more
console.log(JSON.stringify({ log, before, after, rafLater: calls.raf }));
""")
    assert [row[3] for row in out["log"]] == [1, 1, 1]  # exactly one loop while moving
    assert out["after"]["queued"] == 0 and out["after"]["id"] is None
    assert (
        out["after"]["strokes"] == out["before"]["strokes"]
    )  # final frame draws nothing
    assert (
        out["after"]["clears"] == out["before"]["clears"] + 1
    )  # but wipes the last one
    assert out["rafLater"] == out["after"]["raf"]  # and never re-arms


# ---- node hover overlay: hit-tested and drawn in the browser -----------------

_JS_HOVER_ENV = """
let T = 0;
Object.defineProperty(globalThis, "performance", { value: { now: () => T }, configurable: true });
const arcs = [], fills = [], listeners = {}, removed = [];
let queue = new Map(), nextId = 1, canvases = 0;
globalThis.requestAnimationFrame = (cb) => { queue.set(nextId, cb); return nextId++; };
globalThis.cancelAnimationFrame = (id) => queue.delete(id);
const ctx = { setTransform() {}, beginPath() {}, moveTo() {}, lineTo() {}, stroke() {},
  clearRect() {}, arc(x, y, r) { arcs.push([x, y, r]); },
  fill() { fills.push(ctx.fillStyle); } };
globalThis.document = { visibilityState: "visible", addEventListener() {}, removeEventListener() {},
  createElement: () => { canvases += 1; return { style: {}, dataset: {}, width: 0, height: 0,
    isConnected: false, getContext: () => ctx, remove() {} }; } };
const host = { clientWidth: 100, clientHeight: 100, getBoundingClientRect: () => ({ left: 10, top: 20 }),
  appendChild(c) { c.isConnected = true; },
  addEventListener(n, cb) { (listeners[n] = listeners[n] || []).push(cb); },
  removeEventListener(n, cb) { removed.push(n); listeners[n] = (listeners[n] || []).filter((f) => f !== cb); } };
// pad 8, plot 84 px: data (0,0) -> px (50, 50); one data unit = 42 px
const view = { x: [-1, 1], y: [-1, 1], pad: 8 };
const batch = (items) => ({ view, hover_r: 18, items });
const node = (key, x, y, color, r = 10) => ({ key, x, y, color, r });
const make = () => {
  const st = createController({ spec: {} });
  st.attach({ decodeFrame: () => ({ buffers: [] }), render: () => () => {} }, host);
  return st;
};
// pointer given in host px; the listener reads client coords (host is at 10,20)
const move = (x, y) => (listeners.pointermove || []).forEach((cb) => cb({ clientX: x + 10, clientY: y + 20 }));
const frame = (t = 1) => { const cbs = [...queue.values()]; queue = new Map(); T = t; cbs.forEach((cb) => cb(t)); };
"""


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_hit_test_returns_the_node_inside_its_radius_and_none_outside():
    out = _run_js("""
const view = { x: [-1, 1], y: [-1, 1], pad: 8 };
const items = [{ key: "A", x: 0, y: 0, color: "#a", r: 10 }, { key: "B", x: 0.5, y: 0.5, color: "#b", r: 10 }];
const h = (x, y) => { const r = hitNode(items, view, 100, 100, x, y); return r && r.key; };
console.log(JSON.stringify({
  inside: h(55, 50), edge: h(60, 50), outside: h(61, 50), far: h(5, 5),
  // B: data (0.5, 0.5) -> px (71, 29): y is flipped
  b: h(71, 29), flipped: h(71, 71),
  empty: hitNode([], view, 100, 100, 50, 50),
}));
""")
    assert out["inside"] == "A" and out["edge"] == "A"  # distance <= radius
    assert out["outside"] is None and out["far"] is None
    assert out["b"] == "B" and out["flipped"] is None
    assert out["empty"] is None


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_overlapping_nodes_hit_the_nearest_centre():
    out = _run_js("""
const view = { x: [-1, 1], y: [-1, 1], pad: 8 };
// centres at px (50,50) and (62,50), both radius 10: x=58 is inside both
const items = [{ key: "A", x: 0, y: 0, color: "#a", r: 10 }, { key: "B", x: 12 / 42, y: 0, color: "#b", r: 10 }];
const h = (x) => hitNode(items, view, 100, 100, x, 50).key;
console.log(JSON.stringify({ nearA: h(55), nearB: h(58), reversed: hitNode([...items].reverse(), view, 100, 100, 55, 50).key }));
""")
    assert out == {"nearA": "A", "nearB": "B", "reversed": "A"}


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_hover_draws_the_enlarged_circle_in_the_nodes_colour_and_leave_clears():
    out = _run_js(_JS_HOVER_ENV + """
const st = make();
st.setNodes(batch([node("A", 0, 0, "#112233"), node("B", 0.5, 0.5, "#445566")]));
move(50, 50);
const beforeFrame = { arcs: arcs.length, canvases };
frame();
const on = { arcs: arcs.slice(), fills: fills.slice() };
move(52, 50);                             // same node: no new frame is wanted
const queuedSame = queue.size;
move(71, 29);                             // onto B
frame();
const onB = { arcs: arcs.slice(), fills: fills.slice() };
move(5, 5);                               // off every node
frame();
const off = { arcs: arcs.length, fills: fills.length };
move(50, 50); frame();
(listeners.pointerleave || []).forEach((cb) => cb());
const rafOnLeave = queue.size;
frame();
console.log(JSON.stringify({ beforeFrame, on, queuedSame, onB, off, rafOnLeave, afterLeave: arcs.length, hover: st.hoverNode }));
""")
    assert out["beforeFrame"] == {
        "arcs": 0,
        "canvases": 0,
    }  # drawn in a frame, not inline
    assert out["on"] == {
        "arcs": [[50, 50, 18]],
        "fills": ["#112233"],
    }  # hover_r, exact colour
    assert out["queuedSame"] == 0
    assert (
        out["onB"]["arcs"][-1] == [71, 29, 18] and out["onB"]["fills"][-1] == "#445566"
    )
    assert out["off"] == {"arcs": 2, "fills": 2}  # leaving every node draws nothing
    assert out["rafOnLeave"] == 1  # a frame is queued to clear
    assert out["afterLeave"] == 3  # the move back onto A drew one more, the leave none
    assert out["hover"] is None


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_a_new_fill_under_a_still_pointer_redraws_and_pulses_keep_animating():
    out = _run_js(_JS_HOVER_ENV + """
const st = make();
st.setNodes(batch([node("A", 0, 0, "#111111")]));
st.setPulses({ view, items: [{ id: "p", dir: "fwd", color: "#222222", path: [[-1, -1], [1, 1]], start_in: 0, dur: 5 }] }, 0);
move(50, 50);
frame(100); frame(200);
const hoverWhilePulsing = fills.slice();
st.setNodes(batch([node("A", 0, 0, "#333333")]));   // status colour changed, pointer did not move
frame(300);
const loops = queue.size;                           // exactly one loop, still running
frame(400);
console.log(JSON.stringify({ hoverWhilePulsing, fills, loops, pulsesLeft: st.pulses.length, canvases }));
""")
    assert out["hoverWhilePulsing"] == [
        "#111111",
        "#111111",
    ]  # redrawn with every pulse frame
    assert out["fills"][-1] == "#333333"
    assert out["loops"] == 1 and out["pulsesLeft"] == 1 and out["canvases"] == 1


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_no_listener_without_the_prop_and_dispose_removes_it():
    out = _run_js(_JS_HOVER_ENV + """
const plain = make();
plain.setNodes(undefined);
const none = Object.keys(listeners).filter((n) => n.startsWith("pointer"));
move(50, 50);
const drawnPlain = { raf: queue.size, canvases, hover: plain.hoverNode };
const st = make();
st.setNodes(batch([node("A", 0, 0, "#111111")]));
const moveL = (listeners.pointermove || []).length, leaveL = (listeners.pointerleave || []).length;
st.dispose();
console.log(JSON.stringify({ none, drawnPlain, moveL, leaveL, removed,
  left: (listeners.pointermove || []).length + (listeners.pointerleave || []).length }));
""")
    assert out["none"] == []
    assert out["drawnPlain"] == {"raf": 0, "canvases": 0, "hover": None}
    assert out["moveL"] == 1 and out["leaveL"] == 1
    assert (
        sorted(out["removed"]) == ["click", "pointerleave", "pointermove"]
        and out["left"] == 0
    )


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_a_host_click_on_a_node_selects_its_key():
    out = _run_js(_JS_HOVER_ENV + """
const got = [];
const st = make();
st.onSelect = (m) => got.push(m);
st.setNodes(batch([node("A", 0, 0, "#112233"), node("B", 0.5, 0.5, "#445566")]));
const click = (x, y) => (listeners.click || []).forEach((cb) => cb({ clientX: x + 10, clientY: y + 20 }));
click(71, 29);   // B
click(5, 5);     // empty
console.log(JSON.stringify({ got }));
""")
    assert out["got"] == [{"type": "node", "key": "B"}]


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_a_click_on_the_enlarged_hover_circle_selects_the_node():
    out = _run_js(_JS_HOVER_ENV + """
const got = [];
const st = make();
st.onSelect = (m) => got.push(m);
st.setNodes(batch([node("A", 0, 0, "#112233")]));       // r 10, hover_r 18
const click = (x, y) => (listeners.click || []).forEach((cb) => cb({ clientX: x + 10, clientY: y + 20 }));
click(65, 50);                                          // 15 px out, not hovered: a miss
move(55, 50); frame();                                  // hover A
click(65, 50);                                          // 15 px out, on the drawn circle
console.log(JSON.stringify({ got }));
""")
    assert out["got"] == [{"type": "node", "key": "A"}]


def test_the_shim_opts_hover_in_only_when_nodes_is_passed():
    js = xc._SHIM_COMPONENT_JS
    assert "setNodes(nodes)" in js
    assert "pulses !== undefined || nodes !== undefined" in js
    assert "nodes" in xc.XYChart.get_props()
    from helao.ui.reflex import plots

    assert "nodes" not in str(plots.chart(rx_var("s"), rx_var("u"), rx_var("l")))
    assert "nodes" in str(
        plots.chart(rx_var("s"), rx_var("u"), rx_var("l"), nodes=rx_var("n"))
    )


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_hover_sends_no_server_event_and_the_canvas_sits_under_xys_label_layer():
    out = _run_js(_JS_HOVER_ENV + """
const sent = [], placed = [];
const labels = { parentElement: { insertBefore(c, l) { placed.push([c.dataset.helaoSlot, l === labels]); c.isConnected = true; c.nextSibling = l; c.parentElement = labels.parentElement; } } };
host.querySelector = (sel) => (sel === '[data-xy-slot="labels"]' ? labels : null);
const st = createController({ spec: {}, onHover: (m) => sent.push(m) });
st.attach({ decodeFrame: () => ({ buffers: [] }), render: () => () => {} }, host);
st.setNodes(batch([node("A", 0, 0, "#112233")]));
for (const x of [50, 51, 52, 5, 50]) { move(x, 50); frame(); }
(listeners.pointerleave || []).forEach((cb) => cb());
frame();
console.log(JSON.stringify({ sent, placed, drew: arcs.length }));
""")
    assert out["sent"] == []  # hover never reaches the server
    assert out["placed"] == [["pulses", True]]  # inserted before xy's label layer
    assert out["drew"] >= 1


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_nodes_set_before_the_host_attaches_still_listen_and_hover():
    """React runs the `nodes` effect before the xy import resolves: no host yet."""
    out = _run_js(_JS_HOVER_ENV + """
const st = createController({ spec: {} });
st.setNodes(batch([node("A", 0, 0, "#112233")]));       // el is still null
const before = Object.keys(listeners).filter((n) => n.startsWith("pointer"));
st.attach({ decodeFrame: () => ({ buffers: [] }), render: () => () => {} }, host);
const after = Object.keys(listeners).filter((n) => n.startsWith("pointer")).sort();
move(50, 50);
frame();
console.log(JSON.stringify({ before, after, arcs: arcs.length, fill: fills[0] }));
""")
    assert out["before"] == []
    assert out["after"] == ["pointerleave", "pointermove"]
    assert out["arcs"] == 1 and out["fill"] == "#112233"


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_the_hovered_node_holds_out_to_the_drawn_radius_but_a_new_one_does_not():
    out = _run_js(_JS_HOVER_ENV + """
const view2 = { x: [-1, 1], y: [-1, 1], pad: 8 };
const items = [{ key: "A", x: 0, y: 0, color: "#a", r: 10 }];
const h = (x, k) => { const r = hitNode(items, view2, 100, 100, x, 50, k, 18); return r && r.key; };
const st = make();
st.setNodes(batch([node("A", 0, 0, "#112233")]));       // r 10, hover_r 18
move(55, 50); frame();                                  // on the node: hovered
move(65, 50); frame();                                  // 15 px out: on the drawn circle, still hovered
const held = st.hoverNode && st.hoverNode.key;
move(75, 50); frame();                                  // 25 px out: past the circle
const gone = st.hoverNode;
move(65, 50); frame();                                  // 15 px again, not hovered now: no new hover
console.log(JSON.stringify({ sticky: h(65, "A"), plain: h(65, undefined), far: h(75, "A"), held, gone, again: st.hoverNode }));
""")
    assert out["sticky"] == "A" and out["plain"] is None and out["far"] is None
    assert out["held"] == "A" and out["gone"] is None and out["again"] is None


# ---- progress bars: swept in the browser from the animation-frame clock --------

_JS_PROG_ENV = """
let T = 0;
Object.defineProperty(globalThis, "performance", { value: { now: () => T }, configurable: true });
const rec = { raf: 0, canvases: 0, removed: 0, listeners: 0, lines: [], clears: 0, caps: [] };
let queue = new Map(), nextId = 1, cur = null;
globalThis.requestAnimationFrame = (cb) => { rec.raf += 1; queue.set(nextId, cb); return nextId++; };
globalThis.cancelAnimationFrame = (id) => queue.delete(id);
const ctx = { setTransform() {}, beginPath() {}, clearRect() { rec.clears += 1; },
  moveTo(x, y) { cur = [[x, y]]; }, lineTo(x, y) { cur.push([x, y]); },
  stroke() { rec.lines.push({ pts: cur, w: ctx.lineWidth, c: ctx.strokeStyle, cap: ctx.lineCap }); } };
globalThis.document = { visibilityState: "visible", addEventListener() { rec.listeners += 1; },
  removeEventListener() {},
  createElement: () => { rec.canvases += 1; return { style: {}, dataset: {}, width: 0, height: 0,
    isConnected: false, getContext: () => ctx, remove() { rec.removed += 1; } }; } };
const host = { clientWidth: 100, clientHeight: 100, appendChild(c) { c.isConnected = true; },
  addEventListener() { rec.listeners += 1; }, removeEventListener() {} };
// pad 8, plot 84 px: data x -1..1 -> 8..92, data y 0 -> 50
const view = { x: [-1, 1], y: [-1, 1], pad: 8 };
const bar = (x0 = -1, x1 = 1) => ({ x0, x1, y: 0, color: "#abcdef", width: 4, hz: 2 });
const make = () => {
  const st = createController({ spec: {} });
  st.attach({ decodeFrame: () => ({ buffers: [] }), render: () => () => {} }, host);
  return st;
};
const frame = (t) => { const cbs = [...queue.values()]; queue = new Map(); T = t; cbs.forEach((cb) => cb(t)); };
"""


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_the_progress_bar_length_follows_the_sweep_fraction():
    out = _run_js(_JS_PROG_ENV + """
const st = make();
st.setProgress({ view, items: [bar()] });
const got = [];
for (const t of [125, 375, 500, 625]) { rec.lines = []; frame(t); got.push(rec.lines.slice()); }
console.log(JSON.stringify(got));
""")
    # frac = (t/1000 * 2 Hz) % 1: .25, .75, 0 (wraps), .25 of an 84 px plot from x 8
    ends = [(g[0]["pts"][1][0] if g else None) for g in out]
    assert ends == [29, 71, 8, 29]
    first = out[0][0]
    assert first["pts"][0] == [8, 50] and first["pts"][1] == [29, 50]
    assert first["w"] == 4 and first["c"] == "#abcdef" and first["cap"] == "butt"


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_each_progress_item_is_drawn_inside_its_own_slot():
    out = _run_js(_JS_PROG_ENV + """
const st = make();
st.setProgress({ view, items: [bar(-1, 0), bar(0, 1)] });
frame(250);                                // frac .5
console.log(JSON.stringify(rec.lines.map((l) => l.pts)));
""")
    assert out == [[[8, 50], [29, 50]], [[50, 50], [71, 50]]]


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_nothing_is_drawn_or_listened_for_without_the_progress_prop():
    out = _run_js(_JS_PROG_ENV + """
const st = make();
const base = rec.listeners;                 // xy:click / xy:hover / xy:leave
frame(100); frame(200);
st.setProgress(undefined);
frame(300);
console.log(JSON.stringify({ rec: { ...rec, lines: rec.lines.length, base }, queued: queue.size }));
""")
    assert out["rec"]["canvases"] == 0 and out["rec"]["lines"] == 0
    assert out["rec"]["listeners"] == out["rec"]["base"]  # none added
    assert out["queued"] == 0


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_the_frame_loop_runs_while_a_bar_exists_and_stops_when_it_is_cleared():
    out = _run_js(_JS_PROG_ENV + """
const st = make();
st.setProgress({ view, items: [bar()] });
const sizes = [];
for (const t of [16, 33, 50, 66]) { frame(t); sizes.push(queue.size); }  // re-arms every frame
const strokes = rec.lines.length;
st.setProgress({ view, items: [] });       // the active slot went away
frame(83);                                  // one frame clears the last bar and stops
const afterClear = { queued: queue.size, strokes: rec.lines.length, clears: rec.clears };
frame(100);
st.setProgress({ view, items: [bar()] });
frame(116);
st.setProgress(null);                       // the prop was removed
frame(133);
console.log(JSON.stringify({ sizes, strokes, afterClear, end: queue.size, raf: rec.raf }));
""")
    assert out["sizes"] == [1, 1, 1, 1]  # exactly one loop, alive while a bar exists
    assert out["afterClear"]["queued"] == 0
    assert (
        out["afterClear"]["strokes"] == out["strokes"]
    )  # the clearing frame draws nothing
    assert out["afterClear"]["clears"] >= 5 and out["end"] == 0


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_progress_bars_and_pulses_share_the_canvas_and_the_loop():
    out = _run_js(_JS_PROG_ENV + """
const st = make();
st.setPulses({ view, items: [{ id: "a", dir: "fwd", color: "#111", path: [[0, 0], [1, 1]], start_in: 0, dur: 1 }] }, 0);
st.setProgress({ view, items: [bar()] });
frame(100);
const during = rec.lines.map((l) => l.c);
st.setProgress({ view, items: [] });
rec.lines = [];
frame(200);                                 // the pulse keeps going without bars
console.log(JSON.stringify({ during, after: rec.lines.map((l) => l.c), canvases: rec.canvases }));
""")
    assert sorted(out["during"]) == ["#111", "#abcdef"] and out["after"] == ["#111"]
    assert out["canvases"] == 1


@pytest.mark.skipif(_JS_RUNTIME is None, reason="no node runtime available")
def test_dispose_cancels_the_progress_loop_and_removes_the_canvas():
    out = _run_js(_JS_PROG_ENV + """
const st = make();
st.setProgress({ view, items: [bar()] });
frame(16);
const queuedBefore = queue.size;
st.dispose();
console.log(JSON.stringify({ queuedBefore, queued: queue.size, removed: rec.removed, raf: st.raf }));
""")
    assert out == {"queuedBefore": 1, "queued": 0, "removed": 1, "raf": None}


def test_plots_chart_opts_progress_in_only_when_passed():
    from helao.ui.reflex import plots

    assert "progress" not in str(plots.chart(rx_var("s"), rx_var("u"), rx_var("l")))
    assert "progress" in str(
        plots.chart(rx_var("s"), rx_var("u"), rx_var("l"), progress=rx_var("p"))
    )


def test_shim_js_prefix_refuses_a_moved_anchor(monkeypatch):
    from helao.ui.reflex import xy_component

    monkeypatch.setattr(xy_component, "_SHIM_JS", "const other = 1;")
    with pytest.raises(RuntimeError, match="shim"):
        xy_component.shim_js("/services/helao/x/UI")
