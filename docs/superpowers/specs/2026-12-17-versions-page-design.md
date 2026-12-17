# Versions page design

Date: 2026-12-17
Status: approved design, awaiting implementation plan

## Goal

Give an operator one Reflex page that shows which code every server in the running
group actually loaded, so drift after a hot-reload or a pull is visible at a glance.

## Scope

In scope:

- A launch record written by `launch.py`: launch time, parent-repo `hlo_version`, and
  the HEAD of every git repo in the checkout (parent plus each nested `helao/deploy/*`
  repo).
- Per-server version info for action, orchestrator, visualizer, operator and Reflex
  servers: `hlo_version`, process start time, server module commit hash and date, and
  (action servers) driver module commit hash and date.
- Per-orchestrator version info for each loaded experiment and sequence library module
  file (commit hash and date of the module, not the integer `version=` tags on the
  decorated functions).
- A Reflex page at `/versions`, under the Admin dropdown.

Out of scope:

- Comparing running branches against their origins ("version check"). Planned as a
  later feature, after this page and the parallel CLI overhaul land.
- Periodic polling. The page fetches on mount and on a Refresh button only.
- Any change to the integer version decorators (`@experiment(version=N)`,
  `@sequence(version=N)`, `@action_version(N)`).

## Rulings

These were settled during brainstorming and are binding for the plan.

1. "Config hlo_version" means the parent-repo commit at launch time, recorded by
   `launch.py`. It is fixed for the group run. `hlo_version` is not a config key.
2. The launcher records the wall-clock time of the `launch.py` call. Every server reports
   its own process start time, which changes when the server restarts on hot-reload or
   `CTRL-r`.
3. All times are stored as ISO 8601 with a UTC offset and shown in the browser's local
   timezone.
4. The launch record includes the HEAD of each nested deployment repo, and the page
   shows them.
5. FastAPI servers (action and orchestrator) report through a new `POST /versions`
   route. This works for remote servers, which write their `STATES/` on another host.
6. Bokeh and Reflex servers report through a snapshot file in `<root>/STATES/`. Every
   Bokeh or Reflex server is spawned locally by the launcher (a remote config entry has
   no code key), so the Reflex server can read these files.
7. No polling. The page fetches on mount and when the Refresh button is clicked.
8. "Date" is the commit date (`%cI`) of the last commit that touched the file. A file
   whose working copy differs from that commit, or is untracked, carries a `modified`
   marker.

## Data sources

### `get_file_commit` helper

Add to `helao/core/version.py`, beside `get_filehash`:

```python
def get_file_commit(path: str) -> dict:
    """Return {"hash", "date", "modified"} for the last commit touching `path`."""
```

- Runs `git log -1 --format=%h|%cI -- <file>` with cwd set to the file's folder, so a
  file in a nested deployment repo resolves against that repo.
- `modified` is true when `git status --porcelain -- <file>` prints anything (uncommitted
  or untracked).
- Outside git, or on any git failure, every field is `None`. The function never raises.
- Cached per path for the life of the process, and computed at startup, so the values
  describe the code the process loaded. A restart recomputes them.

### Launch record

`launch.py` writes `<root>/STATES/launch_<prefix>.json` (UTF-8):

```json
{
  "config_prefix": "<prefix>",
  "launched_at": "2026-12-17T09:15:02-08:00",
  "hlo_version": "<short hash>",
  "repos": {
    "helao-async": {"head": "<short hash>", "date": "<ISO>", "dirty": false},
    "hte": {"head": "<short hash>", "date": "<ISO>", "dirty": true}
  }
}
```

- `repos` covers every repo returned by `discover_git_repos` (`launch.py`), the parent
  included. Keys are the repo directory names.
- Written on a fresh launch and on `--force-relaunch`. Not written on `--reconnect` or
  on a `CTRL-r` restart, because the group run is unchanged.

### `POST /versions` on `ActionHost`

Registered in `ActionHost`'s utility routes, so every FastAPI action server has it, and
`OrchHost` inherits it. Response:

```json
{
  "server_key": "...",
  "group": "action",
  "hlo_version": "...",
  "started_at": "<ISO with offset>",
  "pid": 1234,
  "repos": {"<repo name>": {"head": "...", "date": "...", "dirty": false}},
  "server_module": {"path": "<repo-relative>", "hash": "...", "date": "...", "modified": false},
  "drivers": [
    {"class": "...", "path": "<repo-relative>", "hash": "...", "date": "...", "modified": false}
  ]
}
```

- `repos` describes the checkout on the server's own host. For a remote server these
  are that host's HEADs.
- `drivers` comes from the module files of `_driver_classes`. It is empty for a server
  with no drivers.
- `OrchHost` overrides the route to add:

```json
"libraries": {
  "experiment": [{"path": "...", "hash": "...", "date": "...", "modified": false}],
  "sequence": [{"path": "...", "hash": "...", "date": "...", "modified": false}]
}
```

  One entry per module file the orchestrator itself imported through `import_autolibs`.
  The Reflex operator's own copy of the libraries is not used, because it can differ
  from the orchestrator's after a hot-reload.
- Paths are relative to their repo root. The response carries no config values and no
  environment.

### Snapshot for Bokeh and Reflex servers

`write_loaded_modules_snapshot` (`helao/helpers/loaded_modules.py`) also writes
`<root>/STATES/versions_<key>.json`, with the `/versions` shape minus `drivers` and
`libraries`. It already runs at Bokeh and Reflex startup and after lazy visualizer
imports, so no new hook is needed.

## Page

### Shared layer: `helao/ui/shared/versions.py`

No Reflex imports. `collect(world_cfg, root) -> VersionsView`, a frozen dataclass built
from tuples.

- Launch header: read from `STATES/launch_<prefix>.json`. If missing, the view carries a
  note: "launch record not found (group started before this feature)".
- FastAPI servers: `POST /versions` to all of them concurrently with `asyncio.gather`,
  through `async_private_dispatcher` (timeout 5 s, retries 1). One failure marks that row
  "unreachable" and does not block the others.
- Bokeh and Reflex servers: read `STATES/versions_<key>.json`. The row is "online" only
  when the PID exists and `psutil.Process(pid).create_time()` matches `started_at` within
  2 s. A recycled PID or a stale file from an earlier launch reads "offline".
- A config entry with no code key (`fast`/`bokeh`/`reflex`) is tagged `external`.
- Drift: a row drifts when its `hlo_version` differs from the launch record's. Drift is
  not computed for `external` rows, whose commits come from another checkout.

### Reflex page: `helao/ui/reflex/versions.py`

- Route `/versions`, Admin item "Versions", no credentials gate.
- Registration follows the existing six places in `helao/ui/reflex/app.py`:
  `SHELL_ROUTES`, the Admin items tuple, `NAV_ICONS`, `REFLEX_PAGE_TINTS` in
  `helao/ui/shared/palette.py`, `add_page`, and the `build_app` state assert plus a
  `configure_versions(world_cfg, server_key)` call.
- `VersionsState.refresh` is a background event, run from `on_mount` and from the
  Refresh button (`on_click=VersionsState.refresh("")`). State vars are tuples. A
  "fetched at" stamp shows the data's age.
- Header card: config prefix, launch time, launch `hlo_version`, and one row per repo
  (name, HEAD, date, dirty marker).
- Server table, grouped orchestrator, action, visualizer, operator. Columns: key,
  host:port, status, `hlo_version` (highlighted on drift), started at, server module
  (hash, date, modified marker), drivers (one line each: class, hash, date, modified
  marker).
- Orchestrator rows expand to experiment and sequence library lists, one line per module
  file: path, hash, date, modified marker.
- Times are formatted in the browser's local timezone. The exact `rx.moment` usage is
  checked against current Reflex docs during planning.
- Colours come only from `helao/ui/shared/palette.py`.

## Errors and compatibility

- A server on older code has no `/versions` and answers 404. Its row reads
  "no /versions (older code)". This is not an error.
- With git missing, or a file outside a repo, fields are `None` and render "n/a". Server
  startup never fails on version collection.
- Startup cost is one or two `git` calls per hashed file (server module, driver modules,
  orchestrator library files). The plan measures it on `goldenreflex`.
- The route is private and served under mTLS when the config has a `tls:` block.
- The plan checks whether the `hte` deployment's frozen-route gate counts an
  `ActionHost`-wide route as a change needing a `_param_additions.json` entry, and adds
  whatever the gate requires.

## Tests

- `get_file_commit` against a temporary git repo: committed, modified, untracked, and a
  non-git directory.
- Launch record: written on a fresh launch and on `--force-relaunch`; untouched on
  `--reconnect`.
- `/versions` on a test `ActionHost` with a sim driver via FastAPI `TestClient`: drivers
  present, paths repo-relative.
- `OrchHost` `/versions`: lists library module files, not functions.
- `collect()` with a fake dispatcher: unreachable server, 404 from older code, stale
  snapshot with a dead PID, recycled PID (`create_time` mismatch), missing launch record,
  `external` entry, drift detection.
- Existing nav and palette tests (`test_reflex_credentials_gate.py`, the route relay
  tests, `test_palette.py`) cover registration.
- Manual check on `python launch.py goldenreflex`: open `/versions` (headless
  Playwright), then commit a change to a sim server file, let hot-reload restart it,
  click Refresh, and confirm the new hash, start time and drift flag.

## Follow-up (not in this spec)

Version check of the running parent and deployment repo branches against their
origins (ahead/behind). Wanted on this page and in the CLI overhaul's group "status"
output. Scheduled after this page and the CLI overhaul are complete.
