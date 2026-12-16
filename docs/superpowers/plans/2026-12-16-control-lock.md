# Control Lock Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Lock the Reflex `/control` page and the Bokeh control panels while the station is busy, and let only one control session command a station at a time. Stop stays usable throughout.

**Architecture:**
- A framework-free module, `helao/ui/shared/control_lock.py`, holds four things:
  - the lock rule (pure);
  - the station probe (async, reads each server's `/get_status` and the orchestrator's state);
  - the control-session store (a JSON file on the station host, guarded by an `O_EXCL` lock file);
  - one gate, `check_command`.
- `move_axis` and `set_digital_out` call the gate before they dispatch. `stop_motion` never calls it.
- Each stack adds a "Take control" switch and a status line, and identifies the station console from the browser's client-certificate CN.

**Tech Stack:** Python 3, asyncio, Reflex, Bokeh/tornado, pytest with pytest-asyncio, and `helao.helpers.dispatcher.async_private_dispatcher`.

**Spec:** `docs/superpowers/specs/2026-12-16-control-lock-design.md` (a11f432).

## Global Constraints

- Stop (`stop_motion`, and every `stop_private` / `STOP_ROUTE` caller) is never gated, delayed or made dependent on any reachability.
- The lock fails closed. A timeout, TLS or HTTP error, or stale state locks. Only a refused connection counts as "not running".
- Orchestrator busy means `orch_state == "busy"` only. `idle`, `error` and `estopped` do not lock.
- Every active action on every running `group: action` server locks. There is no exclusion list.
- Idle release comes after 300 s with no command. Reads and page views don't count as activity.
- The station console is a TLS client cert with CN `f"{station_host}-console"`. Everything else is remote.
- Holder labels are exactly `"station console"`, `"remote (hub)"` and `f"remote ({cn})"`. No hub usernames.
- `control_lock.py` imports no Reflex or Bokeh, and its file operations must work on Windows.
- No changes to action servers, the orchestrator or `async_private_dispatcher`.
- Subagents: no `git add`/`commit`/`push`/`stash`, and `git -C /home/dan/helao-async` on every git call. Commits happen on the main thread after review.

## Review Focus

1. **An orchestrator configured but not started.** The connection is refused, so it's ignored and the page unlocks if no server is busy. Test: `test_refused_orchestrator_is_ignored` (Task 2).
2. **The commanded server is down.** It refuses the connection but must be reachable, so the command is refused with "MOTOR not reachable". Test: `test_commanded_server_refused_locks` (Task 2).
3. **A crashed process left the session lock file behind.** The store must break a lock file older than 5 s rather than wedge forever. Test: `test_stale_lockfile_is_broken` (Task 3).
4. **A remote holder's tab is closed without unmount.** The Reflex `on_unmount` doesn't fire on tab close, so idle expiry must free the session. Test: `test_idle_expiry_frees_session` (Task 3).
5. **The holder sends commands while the orchestrator starts.** The session is released and the next command is refused with "Released: orchestrator started". Test: `test_orch_busy_releases_session` (Task 4).

---

### Task 1: Client-certificate CN reachable in both stacks (gate task)

The survey found that the Reflex relay (`reflex_launcher.py:564-716`) terminates TLS and forwards plain HTTP/WS to a loopback backend. It adds no peer-cert information: the WS relay copies only `cookie`, origin and subprotocols. The spec says that if a stack can't see the cert, the builder stops for the owner.

**The owner approved the identity mechanism before execution:**
- The relay strips any incoming `x-helao-client-cn` and sets it from `scope["extensions"]["tls"]["client_cert_chain"]` or from the `ssl_object` peer cert's subject CN.
- It does this on both HTTP (`_http`) and WebSocket (`_websocket`) forwards.

The backend trusts that header only because it binds loopback. **If the owner did not approve this, skip Tasks 1, 5 and 6, and report.**

**Files:**
- Modify: `reflex_launcher.py` (`_DROP_HEADERS` ~:454, `_http` ~:607, `_websocket` ~:646).
- Create: `helao/ui/shared/peer_identity.py`.
- Test: `helao/core/tests/test_peer_identity.py`.

**Interfaces:**
- Produces:
  - `peer_cn_from_cert(cert: dict | None) -> str | None`, which reads the subject CN from an `ssl.getpeercert()` dict;
  - `CLIENT_CN_HEADER = "x-helao-client-cn"`;
  - `is_station_console(cn: str | None, station_host: str) -> bool`;
  - `holder_label(cn: str | None, station_host: str, hub_cn: str | None) -> str`.
- `hub_cn` is the CN of the hub proxy's client cert, taken from the registry/TLS config. If `hub_cn` is unknown, a non-console CN is labelled `f"remote ({cn})"`.

- [ ] **Step 1: Verify how uvicorn exposes the peer cert.** In a scratch script, start `uvicorn` with `tls.uvicorn_kwargs()` against the eche10 test PKI. Log `scope.get("extensions")` and the transport `ssl_object` for an HTTP request and a WS connect. Expected: one path yields the client cert dict. If neither does, STOP and report.
- [ ] **Step 2: Verify the Bokeh path.** In a minimal TLS Bokeh app, run `doc.session_context.request` and try the tornado `HTTPServerRequest.connection.stream.socket.getpeercert()` via `session_context._request` or a `Server(extra_patterns=...)`-free route. Expected: the CN is readable at session creation. If not, STOP and report.
- [ ] **Step 3: Write failing tests:**
  - `test_peer_cn_from_cert` (`{"subject": ((("commonName","hte-eche-10-console"),),)}` gives `"hte-eche-10-console"`, and `None` gives `None`);
  - `test_is_station_console` (case-insensitive match on host, `"hte-eche-10-consolex"` is False);
  - `test_holder_label` (the three spec labels);
  - `test_relay_overwrites_spoofed_cn_header`: drive the relay's header builder with an incoming `x-helao-client-cn: hte-eche-10-console` and peer CN `dan`, and assert the forwarded value is `dan`.
- [ ] **Step 4: Run** `pytest helao/core/tests/test_peer_identity.py -v` and expect FAIL (import error).
- [ ] **Step 5: Implement `peer_identity.py`.** Then change the relay:
  - add the header to `_DROP_HEADERS`;
  - set it on HTTP and WS forwards from the peer cert found in Step 1;
  - if there is no cert, omit it.
- [ ] **Step 6: Run** the test file, then `python run_tests.py --filter reflex_launcher`. Expected: all pass; this is the baseline-flaky list check.

### Task 2: Lock rule and station probe

**Files:**
- Create: `helao/ui/shared/control_lock.py`.
- Test: `helao/core/tests/test_control_lock.py`.

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class ServerState: key: str; reachable: str  # "ok" | "refused" | "unknown"; reason: str = ""; active: tuple[str, ...] = ()  # action names; orch_state: str | None = None`
  - `@dataclass(frozen=True) class LockStatus: locked: bool; line: str  # status line text, "" when free; orch_busy: bool`
  - `evaluate(states: list[ServerState], commanded: str | None) -> LockStatus`. This is pure. `commanded=None` means the display path.
  - `async probe_station(world_cfg: dict, timeout: float = 3.0) -> list[ServerState]`. For each `group: action` server: `POST get_status`, with active = action names from `endpoints[*].active_dict`. For each `group: orchestrator` server: `POST get_status`, reading `orch_state`, with the builder confirming which orch private endpoint returns `orch_state` and using `build_snapshot`'s field. `ConnectionRefusedError` (also inside aiohttp `ClientConnectorError` with errno `ECONNREFUSED`, and Windows 10061) gives `"refused"`. Any other exception gives `"unknown"` with `reason=type(e).__name__`.

**Status lines** (exact copy, joined by `"; "`):
- `"Locked: orchestrator busy (ORCH)"`
- `"Locked: PSTAT running run_CA"`, one entry per active action
- `"Locked: cannot read station state (MOTOR: TimeoutError)"`
- `"Locked: MOTOR not reachable"` for the commanded server when refused

- [ ] **Step 1: Write failing tests:**
  - `test_idle_station_is_free`
  - `test_orch_busy_locks`
  - `test_orch_error_and_estopped_do_not_lock` (parametrized)
  - `test_any_active_action_locks_and_is_named` (two servers, each with one action; the line equals `"Locked: PSTAT running run_CA; MOTOR running move_axis"`)
  - `test_refused_orchestrator_is_ignored`
  - `test_refused_action_server_is_ignored`
  - `test_unknown_locks_with_reason`
  - `test_commanded_server_refused_locks`
  - `test_two_orchestrators_either_busy_locks`
  - `test_probe_classifies_refused_vs_timeout`: monkeypatch `control_lock.async_private_dispatcher` in the `dispatched` style from `test_motion_control.py:441`, raising `ConnectionRefusedError` versus `asyncio.TimeoutError`.
- [ ] **Step 2: Run** `pytest helao/core/tests/test_control_lock.py -v` and expect FAIL.
- [ ] **Step 3: Implement** `ServerState`, `LockStatus`, `evaluate` and `probe_station`. `probe_station` uses `asyncio.gather` with `return_exceptions=True` and `retries=1`.
- [ ] **Step 4: Run** the tests and expect PASS.

### Task 3: Control-session store

**Files:**
- Modify: `helao/ui/shared/control_lock.py`.
- Test: `helao/core/tests/test_control_session.py`.

**Interfaces:**
- Produces:
  - `@dataclass class Holder: id: str  # "reflex:<client_token>" | "bokeh:<session_id>"; side: str  # "station" | "remote"; label: str`
  - `class SessionStore(path: Path, now: Callable[[], float] = time.time, idle_s: float = 300.0)` with these methods:
    - `.current() -> dict | None`, which expires lazily;
    - `.take(h: Holder) -> tuple[bool, str]`;
    - `.release(holder_id: str, reason: str = "") -> None`;
    - `.touch(holder_id: str) -> bool`;
    - `.release_all(reason: str) -> None`;
    - `.notice(holder_id: str) -> str`, which returns and clears the last loss reason for that holder.
  - `session_path(world_cfg: dict) -> Path`, which gives `Path(os.environ.get("HELAO_CONTROL_SESSION_DIR", tempfile.gettempdir())) / "helao_control" / f"{config_stem}.json"`. `config_stem` is the config file's stem, from `world_cfg["config_file"]` if present, else `"default"`. The builder confirms the key.
- **File record:** `{holder_id, side, label, taken_at, last_command_at}` plus `{"notices": {holder_id: reason}}`.
- **Writing:** temp file in the same dir, then `os.replace`.
- **Mutual exclusion:** `os.open(path.with_suffix(".lock"), O_CREAT|O_EXCL)` with a 2 s retry. A lock file older than 5 s is broken.

**Take rules (spec):**
- Free: the caller takes it.
- Caller is `station` and the holder is `remote`: the caller takes it, and the notice reads `"Control taken by the station console"`.
- Otherwise the take is refused with `f"Controlled by {label} since {HH:MM}"`.

Idle expiry notice: `"Released: idle for 5 minutes"`.

- [ ] **Step 1: Write failing tests:**
  - `test_take_free_session`
  - `test_remote_cannot_take_held_session`
  - `test_console_cannot_take_from_console`
  - `test_station_takes_from_remote_and_notice_set`
  - `test_idle_expiry_frees_session` (fake `now`)
  - `test_touch_only_by_holder`
  - `test_release_all_sets_notice`
  - `test_stale_lockfile_is_broken`
  - `test_two_stores_same_path_agree` (two `SessionStore` instances on one `tmp_path` file)
- [ ] **Step 2: Run** `pytest helao/core/tests/test_control_session.py -v` and expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the tests and expect PASS.

### Task 4: Gate in the shared command functions

**Files:**
- Modify: `helao/ui/shared/control_lock.py`, `helao/ui/shared/motion_control.py:498` and `helao/ui/shared/io_control.py:196`.
- Test: `helao/core/tests/test_control_gate.py`, with existing fixes in `test_motion_control.py` and `test_io_control.py`.

**Interfaces:**
- Consumes: `probe_station` and `evaluate` (Task 2), and `SessionStore` and `Holder` (Task 3).
- Produces:
  - `class ControlLocked(Exception)`, whose `str` is the status line;
  - `@dataclass class ControlContext: world_cfg: dict; store: SessionStore; holder: Holder`;
  - `async check_command(ctx: ControlContext, server_key: str) -> None`.
- `check_command` checks in this order:
  1. the session is held by `ctx.holder.id`, else `ControlLocked(notice or "Take control first")`;
  2. `probe_station`, then `evaluate(..., commanded=server_key)`;
  3. if `orch_busy`, call `store.release_all("Released: orchestrator started")` and raise;
  4. if locked, raise;
  5. otherwise `store.touch`.
- `move_axis(..., *, ctx: ControlContext)` and `set_digital_out(..., *, ctx: ControlContext)` take a new required keyword-only argument. Each awaits `check_command` before dispatching, and **lets `ControlLocked` propagate**: the existing catch-all must not swallow it.
- `stop_motion` is unchanged.

- [ ] **Step 1: Write failing tests:**
  - `test_refused_command_never_dispatches` (session not held means no dispatcher call)
  - `test_busy_command_never_dispatches`
  - `test_held_idle_command_dispatches_and_touches`
  - `test_orch_busy_releases_session`
  - `test_stop_motion_ignores_lock` (no session, the probe raising, and the dispatcher still called once)
  - `test_move_axis_requires_ctx` (`TypeError` without `ctx`)

  Patch `control_lock.probe_station` with canned `ServerState` lists.
- [ ] **Step 2: Run** `pytest helao/core/tests/test_control_gate.py -v` and expect FAIL.
- [ ] **Step 3: Implement.** Update the existing `move_axis`/`set_digital_out` tests to pass a `ctx` with an always-pass probe.
- [ ] **Step 4: Run** `python run_tests.py --filter control` and expect PASS, compared against the baseline from before Task 1.

### Task 5: Reflex `/control` page

**Files:**
- Modify: `helao/ui/reflex/control.py`, including `ControlState` :391, `toggle` :588, `move` :692, `follow_up` :877 and the page layout near :1249.
- Test: `helao/core/tests/test_reflex_control.py`.

**Interfaces:**
- Consumes: `ControlContext`, `ControlLocked`, `SessionStore`, `session_path`, `probe_station` and `evaluate` (Tasks 2–4); `peer_identity.*` and `CLIENT_CN_HEADER` (Task 1).
- New `ControlState` vars: `holding: bool`, `lock_line: str`, `session_line: str`.
- New events:
  - `take_control(on: bool)`, a background event;
  - `release_on_unmount()`, wired to `on_unmount`.
- The holder id is `"reflex:" + self.router.session.client_token`.
- The CN comes from the WS/HTTP headers set in Task 1. The builder reads it via `self.router.headers.raw_headers` and verifies that against the installed Reflex version with context7.
- `station_host` is the UI server's `host` in `world_cfg`.

**Behaviour:**
- `follow_up` refreshes `lock_line`, `session_line` and `holding` every tick, from `evaluate(probe_station(...), None)` and `store.current()`, plus `store.notice`.
- `toggle` and `move` catch `ControlLocked` and show its text.
- Command buttons are disabled unless `holding and not lock_line`.
- The Stop button has no new condition.
- The switch is labelled "Take control".

- [ ] **Step 1: Write failing tests:**
  - `test_toggle_refused_when_not_holding` (the dispatcher is not called, and `lock_line` or the error is shown)
  - `test_stop_enabled_without_session` (the `stop` event dispatches)
  - `test_take_control_sets_holding`
  - `test_console_header_marks_station_side`

  Follow the existing patching style at `test_reflex_control.py:112-115`.
- [ ] **Step 2: Run** `pytest helao/core/tests/test_reflex_control.py -v` and expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `python run_tests.py --filter reflex` and expect PASS against the baseline.

### Task 6: Bokeh control panels

**Files:**
- Modify: `helao/ui/bokeh/motion_control_vis.py` (`MotionPanel` :93, move :442, stop :492) and `helao/ui/bokeh/io_control_vis.py` (`DigitalOutPanel` :49, toggle :250).
- Possibly create: `helao/ui/bokeh/control_session.py`, a shared mixin or helper both panels use.
- Test: `helao/core/tests/test_motion_control_vis.py` and `test_io_control_vis.py`.

**Interfaces:**
- Consumes: the same as Task 5. The CN comes from the path verified in Task 1 Step 2.
- The holder id is `"bokeh:" + doc.session_context.id`.
- Both panels on one document share one holder, so one `Toggle("Take control")` and one status `Div` go per document, not per panel.
- The release runs on `doc.on_session_destroyed`.
- The status refresh reuses the panels' existing `add_periodic_callback`.
- Deploy subclasses (`helao/deploy/base/servers/visualizer/motion_control_*_scale.py`, `digital_out_control.py`, `helao/deploy/hte/servers/nidaqmx/bokeh/nidaqmx_control.py`) must need no edits. Confirm this by running their tests or importing them.

- [ ] **Step 1: Write failing tests:**
  - `test_motion_move_refused_without_session`
  - `test_motion_stop_without_session_dispatches`
  - `test_io_toggle_refused_when_busy`
  - `test_session_destroyed_releases`
- [ ] **Step 2: Run** the two test files and expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `python run_tests.py --filter vis` and expect PASS against the baseline.

### Task 7: Station check on eche10 (owner-confirmed)

The station runs instruments, so this whole task needs the owner's go-ahead.

- [ ] **Step 1:** With the owner's go, deploy to eche10 while it is idle. In the station console browser:
  1. Take control: Holding.
  2. Move: works.
  3. Open the proxied `/control` from the hub: "Controlled by station console since …".
- [ ] **Step 2:** From the hub page, while the console holds control, try to take it: refused. Release on the console, then take it from the hub: Holding. Then take it back from the console: the hub page shows "Control taken by the station console".
- [ ] **Step 3:** Start a short sequence on the orchestrator. Both pages show "Locked: orchestrator busy (ORCH)", and the session is released. Stop still works on both pages.
- [ ] **Step 4:** Report the results to the owner. Commits and push stay on the main thread, after approval.
