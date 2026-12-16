# Control lock and single control session — design

Date: 2026-12-16. Status: draft for owner approval.
Follows: `2026-12-15-jupyterhub-helao-proxy-design.md`. Precedes a separate design for
serving Bokeh apps through the hub proxy.

## Intent

The engineering control pages drive instruments directly: the Reflex `/control` page and the
Bokeh control apps (servers that declare `control_vis`, plus `bokeh: control_visualizer`).
Their commands are private endpoints (`move_axis`, `set_digital_out`, `stop_motion`), not
actions, so they bypass the orchestrator's scheduling by design (`helao/ui/shared/motion_control.py`
module docstring). The owner allows these pages both at the station and through the JupyterHub
helao proxy, on two conditions:

1. Hands off while the station is working: controls lock whenever the orchestrator is busy or
   any server in the station config has an active action.
2. One driver at a time: only one control session may command a station; it is taken with an
   explicit switch, released by hand or after 5 minutes idle, and a station-side page can take
   it from a remote page at once.

Stop must always work, for everyone, whatever the lock or session state.

## Goals

- One shared lock module used by both control stacks (Reflex and Bokeh); one rule, one place.
- Same behaviour on native pages (opened directly on the station) and proxied pages (opened
  through `/services/helao/...` on the hub).
- The lock is enforced where commands are sent (the Reflex backend and the Bokeh server
  process), not only by disabling buttons: a stale tab or crafted event cannot pass it.
- Every locked page says why, in one line.

## Non-goals

- No change to action servers, the orchestrator or the dispatch path (approach A).
- Swagger pages and raw action-server API calls are not governed by this lock. They are
  station-only (not proxied; helao-async 489974a) and used by someone physically present.
- No locking of read-only controls (reading positions, reading digital outputs).
- Bokeh through the hub proxy is the next design, not this one.

## Anti-goals (failure even if it "works")

- Stop is ever disabled, delayed behind a lock check, or made to depend on the orchestrator
  being reachable (control.py already states stopping must not depend on the orchestrator).
- A remote user can drive a station while the orchestrator runs, or while someone at the
  station holds control.
- The lock fails open: unknown state must lock, never unlock.

## Decisions (owner)

| Topic | Decision |
|---|---|
| Approach | A: shared lock module in both control stacks; no orchestrator/action-server changes |
| Busy lock | Locked if the orchestrator is busy or any server in the station config has an active action |
| Scope | Native and proxied pages alike |
| Stop | Always usable by everyone (there is no Abort or E-stop control on these pages today) |
| Control session | One at a time, taken with a "Take control" switch on both Reflex and Bokeh control pages |
| Idle release | Released automatically after 5 minutes with no command sent |
| Station vs remote | A station-side page takes control immediately; the remote holder's page locks with a notice |
| Orchestrator starts | Locks local and remote control pages |
| Servers not running | Ignored. Only the commanded server, and the orchestrator if it is running, must be reachable; every *running* server in the config must have no active action |
| Which actions lock | Every active action, including long-running background ones and ones started through Swagger; no exclusion list |
| Blocking status | Control pages show a status line naming each blocking server and its action |
| "At the station" | Only the station's own console (its `<station-host>-console` client certificate). Every other page, including direct LAN access with a personal lab certificate and every proxied page, is remote |

## Behaviour

**States a control page can be in** (shown as one status line plus enabled/disabled controls):

```
Free           – nobody holds control; switch "Take control" available; commands disabled
Holding        – this tab holds control; commands enabled (unless busy); "Release" available
Held elsewhere – another tab holds control: "Controlled by <who/where> since <time>"; commands disabled
Busy           – orchestrator busy or an active action. The status line names every blocker:
                 "Locked: orchestrator busy (ORCH)" / "Locked: PSTAT running run_CA; MOTOR running
                 move_axis"; commands disabled for everyone, holder included
Unknown        – busy state unreadable: "Locked: cannot read station state (<reason>)"; commands disabled
```

Stop is enabled in every state.

**Taking and releasing control**

- Turning the switch on takes the session if it is free, or if this page is the station console
  and the current holder is remote. A remote page cannot take a session held by anyone else. A
  second console tab cannot take a session held by another console tab; it waits for release or
  idle expiry *(my call)*.
- Turning it off, closing the tab, or 5 minutes without a command releases it. Only commands
  count as activity; reads and page views do not.
- When the orchestrator becomes busy, the session is released as well *(my call: otherwise a
  remote holder would silently get control back when the run ends; the owner said orchestrator
  start locks all pages)*. The holder's page shows "Released: orchestrator started".
- A page that loses control (taken by the station, idle expiry, orchestrator start) shows the
  reason until the user acknowledges or retakes.

**Command path (both stacks)**

Before sending any non-Stop command, the backend checks, in order: this session holds control;
the station is not busy (fresh read, see below); then sends. A refused command does not reach the
server and the page shows why. Stop skips every check and is sent directly, as today.

## Where things come from

- **Which orchestrators:** every `group: orchestrator` server in the config (mea `amts.yml`
  declares two). Any one busy locks; any one starting releases the session *(my call)*.
- **Orchestrator busy:** `orch_state` from the orchestrator's `/ws_orch` feed
  (`helao/hexagon/app/orch_host.py:1406`; frame built in `helao/core/models/group_snapshot.py`).
  Busy = `orch_state == busy` only. `idle`, `error` and `estopped` do not lock *(owner
  decision 2026-12-16)*; active actions on the servers still lock in every orchestrator state.
  Subscribe with the existing reconnecting `helao.helpers.ws_utils.WsSubscriber` (already used
  by Bokeh's `VisSubscriber` and Reflex's `WsIngest`).
- **Active actions on any server:** `/ws_orch`'s per-server `busy` only counts actions this
  orchestrator dispatched (`GlobalStatusModel._sort_status`, `helao/core/models/server.py`), so
  it misses runner and direct actions. The lock reads each action server's own status instead:
  `POST /get_status` (`helao/hexagon/app/action_host.py:1200`, returns `ActionServerModel` with
  every client's active actions) or its `/ws_status` stream. Servers in scope: every server in
  the station config with `group: action`. Every active action counts (owner: background and
  Swagger-started actions must lock too).
- **Fresh read at command time:** the continuous feed drives the display; the command path does a
  direct `/get_status` of the target server and checks the orchestrator's latest state not older
  than a few seconds, so a stale feed cannot let a command through.
- **Not running vs unknown (owner chose: servers not running are ignored):** a server or
  orchestrator that refuses the connection is *not running* and is ignored, except the commanded
  server, which must be reachable for its command to be sent. A timeout, a TLS or HTTP error, or a
  stale feed from a server that was running is *unknown* and locks, with the reason
  *(my call on how to tell the two apart)*.
- **Station console vs remote (owner: only the console counts as at the station):** a page is the
  station console when the browser's TLS client certificate is that station's console certificate
  (CN `<station-host>-console`, issued per station; see `docs/tls.md` section 5 "Scripted
  setup"). Everything else is remote: proxied pages arrive with the hub proxy's certificate, and
  direct LAN access uses a personal certificate. The builder must verify the peer certificate is
  readable where the decision is made: Reflex (the TLS frontend/relay in `reflex_launcher.py`
  terminates the browser's TLS; the backend sees only the relay) and Bokeh (tornado
  `request.connection.stream.socket.getpeercert()`). If either stack cannot see it, stop and
  report; do not fall back to IP or header checks without the owner.
- **Holder label:** "station console" or "remote (hub)" / "remote (<cert CN>)" for direct LAN
  pages. Hub usernames are not shown: the proxy forwards no user identity, and adding one is out
  of scope *(my call)*.
- **Control session store:** one small file per station config on the station host, written
  atomically (temp file + rename) with holder id, side (station/remote), label, taken-at and
  last-command time. Both the Reflex backend and the Bokeh control apps for a config run on the
  station host *(builder verifies for every station config; if any config splits UI and Bokeh
  control servers across hosts, stop and report)*. Holder id = Reflex `client_token` or Bokeh
  session id, prefixed by stack.

## Constraints

- Reflex and Bokeh run in different processes; the session store and lock rule must agree across
  them without a new service.
- Commands today are fire-and-forget private calls with retries (`async_private_dispatcher`);
  the lock adds checks before them, never after (no half-sent commands).
- `helao/ui/shared/{motion_control,io_control}.py` are framework-free (no Bokeh or Reflex
  imports); the lock module follows the same rule so both stacks import it.
- Station hosts are mostly Windows: file locking and atomic rename must work there.

## Approaches considered

- **A. Shared lock module in the control stacks (chosen).** One module answers "locked, and
  why?" and owns the control session; both stacks render it and check it before sending. Small
  blast radius; no core changes. Does not govern Swagger/raw API calls, which stay station-only.
- **B. Enforce in each action server.** Authoritative, covers any manual client including
  Swagger, but changes the dispatch path of every action server and makes servers track
  orchestrator state and session ownership. Too much risk for a rule about two pages.
- **C. Route manual commands through the orchestrator.** Single arbiter with natural ownership,
  but a large orchestrator change, and contradicts "stopping must not depend on the orchestrator
  being responsive".

## Left to the builder

- Module name and location (suggested `helao/ui/shared/control_lock.py`), class shape, polling vs
  `/ws_status` for per-server state, refresh rates, exact wording of status lines.
- How the switch looks in each stack (Reflex switch component; Bokeh `Toggle`).
- How "closing the tab" is detected (Reflex disconnect / Bokeh session destroyed); idle expiry
  covers the case where it is not.
- Where the gate sits: every non-Stop command passes through `set_digital_out` /
  `move_axis` in `helao/ui/shared/{io_control,motion_control}.py`, including the deploy-specific
  `control_vis` panels, so gate once there *(my call; builder confirms no other non-Stop private
  endpoint exists)*.
- Tests: the lock rule and session store as pure functions with fake status inputs; one test per
  stack that a refused command never calls the dispatcher and that Stop always does.
