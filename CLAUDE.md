# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

HELAO-async is Caltech HTE group's instrument control software following [HELAO](https://doi.org/10.26434/chemrxiv-2021-kr87t) design principles: a distributed system of cooperating FastAPI and Bokeh servers (action drivers, orchestrators, visualizers, operator UIs) launched together as a configurable "orchestration group". As of release 2025.07.07 the former `helao-core` package was merged in-tree under `helao/core/`, so this repo is self-contained.

Development happens on `unstable`; only stable releases land on `main`.

## Environment & common commands

The codebase runs in one environment per host (Python 3.14), and `PYTHONPATH` must point at the repo root. There are two backends.

- **conda (default):** the env is named `helao` and is defined by `helao_dev_<platform>.yml`. The pip packages are in `requirements.txt`, installed with `uv` after conda. Pins are in `helao_pinned_<platform>.yml` and `requirements_pinned_<platform>.txt`, refreshed with `repin_envs.py` (`helao env repin`). `--test` installs the new pins in a scratch conda env, and `pixi update`s a scratch copy of the pixi workspace, then sweeps both with `run_tests.py` against the current env. A file that passes now and fails on a new env blocks `--write`; only `--test --write` copies the updated `pixi.lock` back. Only the host platform is swept. `PYTHONPATH`, `HELAOLAUNCH` and `HELAO_STATION_PREFIXES` are conda env config vars.
- **pixi (opt-in, `setup_env --pixi`):** the tracked `pixi.toml` lists the base packages and `pixi.lock` pins them for `linux-64` and `win-64` (solved on Linux).
  - CUDA hosts take their pins from the lock's own `linux-64-cuda` section, which is solved separately and can differ from `linux-64`.
  - To move the base pins, run `pixi update` in the repo root, then commit. `pixi.lock` is marked `merge=binary`, so resolve a lock conflict by re-locking.
  - Each pixi host gets an untracked workspace `.helao-env/`. `helao_env.py` composes its `pixi.toml` from the base plus the server folders its station configs use (`pixi_compose.py`), seeds its lock from the tracked one, runs `pixi install`, and warns when a station package moves a base pin. The workspace files are restored if the install fails.
  - `PYTHONPATH`, `HELAOLAUNCH` and `HELAO_STATION_PREFIXES` come from the workspace's activation.
  - A checkout on a `noexec` mount needs detached environments, set per workspace in `.helao-env/.pixi/config.toml` (`detached-environments = true`).

`test_env_parity.py` fails when the two backends list different package names, so add a package to both `pixi.toml` and the conda files. Other conda envs on a host (the XAFS sidecar's Python 3.9 env, TLJH's own) are separate and stay.

```
bash setup_env.sh [--pixi] [<config prefix> ...]   # (Linux) conda by default; --pixi for a pixi workspace
setup_env.bat [--pixi] [<config prefix> ...]       # (Windows); no prefix = base env only
helao env update [<config prefix> ...]            # backend detected from the host
```

The backend rule: a host is on pixi when `.helao-env/pixi.toml` and `.helao-env/pixi.lock` both exist, otherwise on conda. `activate_helao.sh`/`.bat` and `helao env update` apply it. A plain `setup_env` on a pixi host refuses and names both ways out (`--pixi`, or delete `.helao-env`). `helao env update --pixi` is an error, because changing backend is always an explicit `setup_env` run.

`helao.sh`/`.bat` (the front door of the `helao` command, also called by the PATH launcher `setup_env` installs) activate through `activate_helao.sh`/`.bat`: `pixi shell-hook --frozen` or `conda activate helao`. `python` then runs directly, never under `pixi run` or `conda run`, so the launcher's process tree is what `helao/helpers/CLAUDE.md` assumes. On a pixi host `setup_env`/`helao env update` run `helao_env.py` through `pixi run --frozen` on purpose (the env may be detached); on conda they run it in the activated `helao` env. Only launch must avoid `pixi run`/`conda run`. Never hardcode `.helao-env/.pixi/envs/...`. The `.bat` wrappers run as-is from PowerShell; for an activated PowerShell prompt, dot-source `activate_helao.ps1` (same backend rule).

Launching an orchestration group (matches the prefix of a YAML in `helao/deploy/*/configs/`):

```
helao launch <config_prefix>        # activates the env, then runs launch.py
python launch.py <config_prefix> [extraopt] [--restore] [--hot-reload | --no-hot-reload]
```

The bare form `helao <config_prefix>` (and `./helao.sh <config_prefix>`, `helao.bat <config_prefix>`) still works with a deprecation warning. `extraopt` values understood by `launch.py`: `liveonly`/`gpvis` (only the live_visualizer Bokeh app), `nolive`/`actionvis` (suppress live_visualizer). Hotkeys after launch: `CTRL-r` restart a single server, `CTRL-x` terminate the group, `CTRL-t` toggle the hot-reload watcher on/off at runtime, `CTRL-d` disconnect monitor (leaves the group running; resume with `--reconnect`).

**A server dies with its launcher unless the launcher says otherwise** — `PR_SET_PDEATHSIG` on Linux, a Job Object on Windows, and `CTRL-d` the one case where children must *survive*. Before editing `launch.py`'s spawn path, `helao/helpers/win_job.py`, or `helao/helpers/parent_death.py`, read `helao/helpers/CLAUDE.md`; every mechanism there fails in a way that still reads as a clean launch.

CLI flags (position-independent; parsed separately from `extraopt`):
- `--restore` — launched orchestrators import their previously exported queues (`STATES/queues.pck`) on startup. Per-instrument persistent equivalent: `restore_queues_on_startup: true` on the orchestrator's server config. A restored `queues.pck` is archived (`queues_imported_<ts>.pck`) so it is not replayed again.
- `--reconnect` / `--force-relaunch` — what to do when servers from an earlier launch are **still running**. The launcher refuses to start in that case and lists them (key, PID, port): they hold the ports, so a new group would fail to bind them, log "already running" at INFO for each, and silently keep serving the *old* processes' code. `--reconnect` attaches this monitor to the running group (how a `CTRL-d` disconnect is resumed); `--force-relaunch` tears it down first (ordered `/shutdown` sweep, then signal+reap) and then launches. A pid file whose PIDs are all dead is just stale and is cleared silently. Live members are confirmed by matching the process cmdline against `<fast|bokeh|reflex>_launcher.py <configPrefix> <server_key>`, not by `pid_exists` alone, so a recycled PID is never reported as a live server.
- `--hot-reload` / `--no-hot-reload` — the hot-reload watcher (watches the parent repo and each nested `helao/deploy/*` git repo; on a pulled commit, restarts idle servers whose loaded code changed) runs **on by default**. Disable with `--no-hot-reload` or `hot_reload.enabled: false` in the config; `hot_reload.poll_seconds` (default 30) tunes the poll interval. Precedence: `--no-hot-reload` > `--hot-reload` > config. Affected servers are mapped via each server's `/loaded_modules` endpoint (bokeh servers use a `STATES/loaded_modules_<key>.json` startup snapshot); orchestrators are only reloaded when idle and restart with `--restore`.

With no prefix, `setup_env` installs only the base env (conda: root `helao_dev_<platform>.yml` + `requirements.txt`; pixi: `pixi.toml`). Station packages: `setup_env <config prefix> ...` (and `helao env update`) also install the server packages those configs use, via `helao_env.py`, and record the resolved config paths in `<root>/STATES/setup_env_prefixes.json` (one file per config root); the env var `HELAO_STATION_PREFIXES` (a conda env config var, or set by the pixi workspace's activation) points at those file(s). `helao env update` with no args replays the recorded list; with none recorded it updates the base env only. If a prefix exists in more than one deployment you are prompted on a terminal and get an error otherwise; `<deployment>/<prefix>` skips the prompt. A server folder may also hold `environment_<platform>.yml` (`win-64`, `linux-64`, ...; merged after `environment.yml`) and `pip_env_<platform>.yml` (a `VAR: value` map; `{prefix}` is the env prefix, `{PATH}` the current PATH; needs a `requirements.txt` beside it. conda applies it only to that folder's `uv pip install`, where `""` unsets the variable; pixi adds it to the workspace's activation env, so it reaches every build and the running env, and `""` sets it empty). Only those root file names are read; a yml elsewhere in a server folder (e.g. `servers/xafs/sidecar/environment-sim.yml`) is never merged.

Other utilities:
- `python run_unit_tests.py` — runs the `unit_test_*` gate registered in its `TESTS` list (core plus deployment modules). `launch.py` runs it before launching only when the config sets `run_unit_tests: true`, and aborts on failure.
- `python run_tests.py` — the full pytest sweep across this repo and every deployment (`--list` to preview, `--filter <substr>` to narrow, `--timeout` to raise the per-file cap, `--jobs N` to run N files at once (default: one per logical CPU, at most 60; `--jobs 1` is sequential), `--json <path>` to write `{file: verdict}`). With `--jobs`, each concurrent file gets its own `PYTEST_XDIST_WORKER=gwN`, so `live_group.py` port bands keep them apart. After a parallel run, each FAIL/TIMEOUT file is rerun alone; one that passes then reports `FLAKY` and does not count as a failure. **Runs one file per pytest process**, because collecting the tree as a single session hangs indefinitely and ignores SIGINT while the same files pass individually — the tests start event loops, bind sockets, and spawn Bokeh servers, so cross-file interference is expected. Deliberately separate from `run_unit_tests.py`, the offline unit gate that `launch.py` runs only when a config sets `run_unit_tests: true`. Deployments opt in by having a `tests/` directory; the whole deployment is then swept for `test_*.py`, so a test filed beside its subject is not missed. Third-party import failures report as `ENV` rather than `FAIL` (a Windows-only vendor SDK cannot be collected on Linux), while a missing `helao*` module stays a failure.
- `helao help` lists every command; the CLI lives in `helao/cli/` (spec `docs/superpowers/specs/2026-12-17-helao-cli-design.md`). `helao env update` exits 100 so the shell runs `setup_env` after Python exits; never call `setup_env` from inside an env Python on Windows.
- Standalone report and repair utilities under `helao/core/tests/` — `check_queue_pcks`, `check_long_paths`, `scan_prg_ghosts`, `set_run_use`. Invocation and the reasoning behind each: `helao/core/tests/CLAUDE.md`.

There is no project-wide build step for the Python side. Tests are a mix of pytest modules (most of `helao/hexagon/tests/`, `harness/tests/`, and each deployment's `tests/`) and standalone `__main__` scripts under `helao/core/tests/` that `run_tests.py` reports as `NOTESTS` and which must be invoked directly.

### The `helao` CLI

`setup_env` puts a `helao` launcher on the user PATH; `helao.sh`/`.bat` in the repo root are the same entry point. Verbs:
- `launch <prefix>`, `ipython`, `test` — run a group, an ipython in the env, or the test sweeps.
- `update` — pull the parent and nested deployment repos with `--ff-only`; refuses a dirty repo, and `--force` resets it first.
- `switch [<deploy>] <branch>` — resets the branch to `origin/<branch>`; refuses to drop unpushed commits or dirty changes without `--force`, which discards them.
- `env update`, `env repin` — refresh the env (hands off to `setup_env` after Python exits), regenerate the pins.
- `list`, `status`, `stop`, `logs` — configs, running groups (plus the checkout's repos against origin: `--fetch` to fetch first, `--no-repos` to omit), stop a group, follow the JSONL logs.

`launch.bat` has no verb: for another env, run `python <repo>/launch.py <prefix>` in an env you activated yourself.

### Reflex UI stack (coexists with Bokeh)

An optional second UI stack, opt-in per config via a `reflex:` server key alongside `fast:`/`bokeh:`. The Bokeh path is untouched; a station runs either, or both in the same group. A Reflex server occupies **two consecutive ports**: `port` serves the prebuilt static frontend, `port + 1` is the backend. Try it with `python launch.py goldenreflex`. Every Reflex server also serves `/logs`, a live tail of `<root>/LOGS` (always on, no config key).

`/group` shows the group's orchestrator as a live graph with experiment/action timelines and Start/Stop/E-stop, fed by the orchestrator's `/ws_orch` stream; a config with no orchestrator renders a note there.

`/runners` lists and launches runner scripts from `helao/deploy/<deployment>/runners/`, where the deployment is the one holding the config; the contract, launcher and Stop semantics are in `helao/core/runners/runner.md`.

`/versions` (Admin) shows which code each server loaded: the launch record `launch.py` writes to `STATES/launch_<prefix>.json` (launch time, parent `hlo_version`, each repo's HEAD), then per server its `hlo_version`, start time, and commit/date/modified for its module, drivers and (orchestrators) experiment/sequence library files. FastAPI servers answer `POST /versions`; Bokeh and Reflex servers write `STATES/versions_<key>.json`, read only while its PID is the process that wrote it. It fetches on mount and Refresh only. A server whose `hlo_version` differs from the launch record's is flagged `drift`. The repos table also shows each launch-host repo's branch against its upstream (`ahead`/`behind`/`rewritten upstream`), as of the repo's last fetch; the launcher fetches (never pulls) every `version_check.fetch_minutes` (default 10, 0 = off), and a remote host's repos come from its servers' `/versions`. Spec: `docs/superpowers/specs/2026-12-17-repo-origin-check-design.md`. On a host without git, `hlo_version` falls back to `{hostname}_{YYMMDD}`, so a server restarted on a later day than the launch reads `drift`. Spec: `docs/superpowers/specs/2026-12-17-versions-page-design.md`.

Read `helao/ui/reflex/CLAUDE.md` before editing anything under `helao/ui/reflex/`. The bundle stamp, the mixin rule for panel state, the lazy-`add_page` trap, the WebGL context cap, and the paged-queue index rules live there, and each one fails silently.

### TLS (opt-in)

A top-level `tls:` block (`ca`, `cert`, `key` paths; relative paths resolve against `root:`) turns on mutual TLS for every LAN listener in the group:
- FastAPI and Bokeh serve `https`/`wss` and require a client certificate.
- ZMQ RPC uses CURVE, with keys enrolled over mTLS (`/_rpc_enroll`).
- The Reflex frontend (`port`) serves https and relays the backend, which binds `127.0.0.1:port+1`. A TLS Reflex server's `host` cannot be `localhost`, `0.0.0.0` or `::`: it must be a name in the station cert's SANs (hostname or FQDN), and `tls.check_launch` refuses the others. `127.0.0.1` is accepted but reachable only from the station host.

No block means no change. Off-host clients (scripts, Jupyter) opt in with `HELAO_TLS_CA`, `HELAO_TLS_CERT` and `HELAO_TLS_KEY` (all three or none). `helao/helpers/tls.py` is the only reader of these settings. Build URLs with its `http_url`/`ws_url`, never with a hardcoded scheme; `helao/core/tests/test_plaintext_url_guard.py` (an AST guard) enforces this. Certificates come from `python -m helao.helpers.helao_ca`. Operator guide, including browser import, Windows key ACLs, expiry, CA rotation and the rollout gates: `docs/tls.md`. The end-to-end proof is the `goldentls` config (`test` deployment), with `test_goldentls_e2e.py` (opt-in, `HELAO_TLS_E2E=1`; never under `run_tests.py`), `tls_latency_gate.py` and `browser_check_tls.py` under `helao/deploy/test/tests/`.
- `launch.py` strips `HELAO_TLS_*` from every child it spawns. Servers take TLS only from `tls:`, so the env vars are safe in an environment that also launches helao (e.g. a JupyterHub kernel env on a station host).
- The log collector binds `tcp://127.0.0.1` in both modes. Under TLS, runners serve plaintext RPC on `127.0.0.1` only (no CURVE); they are local processes, never reachable from the LAN. `MicroOrch` feeds only Reflex servers on its own host and warns for each remote one it drops. The runner feed (httpx `trust_env=False`) and the hot-reload `/runners_busy` probe (`requests`, empty proxy map) ignore env proxies.
- `dispatcher.HTTP_FALLBACKS` counts RPC-to-HTTP fallbacks; the latency gate requires zero.
- These also apply with TLS off: pooled httpx clients with `keepalive_expiry=2.0` s, a Reflex chart relay that ignores `HTTP_PROXY`, forwards headers and times out after 30 s, the runner feed and busy probe ignoring env proxies (httpx `trust_env=False`; `requests` with an empty proxy map), and `HEAD` on `/xy/buffers/<panel_id>` now answering (200/404; it was 405).

### Colours

**`helao/ui/shared/palette.py` is the single source of every colour in both UI stacks. Never hardcode a colour anywhere else** — `helao/core/tests/test_palette.py` enforces this with an AST sweep and will fail. Contrast floors, the two theme seams (Bokeh's shadow-DOM reach, Tailwind v4's OKLCH divergence) and the sweeper's frozen calibration fixtures: `helao/ui/shared/CLAUDE.md`.

### Formatting

`black` (default settings, line length 88) is the project code formatter.

**Rule: always run `black` on the changed files as the final step before every commit** — after all edits are complete and verification has passed, immediately prior to `git add`/`git commit`. This applies to the parent repo and each nested deployment repo independently (format and commit within the repo that owns the files).

```
black <changed_files>          # run inside the `helao` env, right before committing
```

There is no separate linter config; `ty` (Astral type checker) may be used as a stricter secondary pass over the pyright default (`ty.toml` pins Python 3.14), but `pyright` (`pyrightconfig.json`, basic mode) remains the authoritative type checker — do not remove `# type: ignore` directives that pyright needs.

## Architecture

### Three-layer layout
- `helao/core/` — framework that doesn't depend on a specific instrument deployment: pydantic models for `Action`/`Experiment`/`Sequence`/`Sample`/etc. (`models/`), the abstract driver contract (`drivers/helao_driver.py` — `HelaoDriver`, `DriverPoller`, `DriverResponse`, `DriverStatus`), the ZeroMQ RPC layer (`rpc/`), the error codes (`error.py`), the finish-hook extension point (`hooks/`), and the in-process "micro-orchestrator" runners (`runners/`, see `runners/runner.md`). The server hosts are not here: they live in `helao/hexagon/app/` (`action_host.py`, `orch_host.py`). The data syncer is there too: `helao/hexagon/adapters/native/native_syncer.py` (`NativeSyncer`, wired as `SyncPort`) over the `SyncDriver` in `sync_driver.py` beside it.
- `helao/deploy/<deployment>/` — one directory per deployment. Instrument and lab deployments (`hte`, `test`, private ones) share one shape: `configs/` (YAMLs that define a server group), `servers/<instrument>/` folders, one per instrument or role, each holding its FastAPI apps (`makeApp(server_key)`) or Bokeh apps (`makeBokehApp(...)`) with optional `bokeh/` and `reflex/` subfolders for that instrument's visualizer and panel modules, plus (in `base` only) the shared `servers/visualizer/` and `servers/reflex/`; a folder may carry its own `requirements.txt`/`environment.yml`, `drivers/` (hardware backends — many vendor-specific), `experiments/` and `sequences/` (the action/experiment/sequence library code referenced by configs), plus `specifications/`, `processors/`, `tests/`, `layouts/` as needed. `base` is not an instrument family: it holds the framework services every group launches and has no `configs/`, only `servers/`, `tests/`, `README.md` and `__init__.py`. Known deployments: `base` (framework services every group launches: orchestrator, operator, visualizers, data syncer, shared Reflex helpers), `hte` (production HTE stations) and `test` (sims and demos). Only `base` and `test` are tracked in this repo. `hte` is its own public repository (`helao-hte-deployment`), cloned in place at `helao/deploy/hte` by `setup_env`; `.gitignore` excludes every other `helao/deploy/*` directory, which are **separate git repositories** nested in-tree. To commit changes under those, `cd` into the deployment directory (`helao/deploy/<deployment>`) and use its own git — they have their own branches/remotes and are invisible to the parent repo's `git status`. Never name those deployments in tracked parent-repo files: this repo is a public remote, so refer to them as "private deployments".
- `helao/helpers/` — cross-cutting utilities: `config_loader.py` (resolves a prefix to a YAML/Py config and exposes the global `CONFIG`), `helao_logging.py` (logger factory used by every server), `dispatcher.py` (async HTTP RPC between servers), `premodels.py` (`Action`, `Experiment`, `Sequence`), plus YAML/HLO/parquet/zip/zeromq helpers.

### Launch flow
1. `launch.py` parses `<config_prefix>`, calls `read_config()` to find `helao/deploy/*/configs/<prefix>.yml`, validates the `servers:` block (unique keys, unique `host:port`, one of `fast`/`bokeh` per entry), then iterates `LAUNCH_ORDER = ["action", "orchestrator", "operator", "visualizer"]`.
2. For each server it shells out to either `fast_launcher.py` (uvicorn) or `bokeh_launcher.py` (Bokeh `Server`), passing the same config prefix and the server key.
3. The launcher dynamically resolves the `fast:`/`bokeh:` module with `helao/helpers/server_modules.py` (it globs `servers/*/<module>.py` for both `fast:` and `bokeh:`; the `bokeh/` and `reflex/` subfolders hold the per-instrument visualizer and panel modules named by `action_vis`/`live_vis`/`control_vis`, not `fast:`/`bokeh:` app modules) and imports it as `helao.deploy.<deployment>.servers.<instrument>.<module>` and calls `makeApp(server_key)` or `makeBokehApp(...)`. **Deployment is normally auto-detected** from where the config file lives (`helao/deploy/<deployment>/configs/...`), but a per-server `deployment:` key in the config overrides this, and when the same module exists in multiple deployments the launcher takes the config's own deployment first, then the one other deployment holding it; if several others hold it the launcher logs a WARNING and takes the first in sorted order (an explicit `deployment:` key disambiguates), while visualizer/panel lookups (`action_vis`/`live_vis`/`control_vis`) raise `ModuleNotFoundError` naming them. For the launcher, no holder is a `FileNotFoundError`; a panel/visualizer lookup with no holder raises `ModuleNotFoundError` naming "no deployment".
4. PIDs of spawned processes are pickled to `<root>/STATES/pids_<prefix>_<extraopt>.pck`. The launcher tracks them with `psutil` and uses POST `/shutdown` (FastAPI) plus `psutil` termination on exit.

### Server roles inside a group
- **action servers** (`group: action`, code under the per-instrument folders `servers/<instrument>/`; the older `servers/action/` is still accepted) — wrap a specific driver and expose `/<server_key>/<action>` POST endpoints. Each module's `makeApp` returns an `ActionHost` (`helao/hexagon/app/action_host.py`), which is the FastAPI app itself (status WS, action lifecycle, hlo file output, NTP-synced clock, etc.).
- **orchestrator servers** (`group: orchestrator`, usually `async_orch2.py`) — build an `OrchHost` (`helao/hexagon/app/orch_host.py`), a subclass of `ActionHost`. They own the sequence/experiment/action deques, dispatch actions to action servers over HTTP, and react to status updates. The operator UI runs as a separate `group: operator` server (`enable_op` is deprecated and ignored).
- **visualizer servers** (`group: visualizer`, `bokeh: ...`) — Bokeh apps that subscribe to action server status/data WebSockets and render plots.
- **operator servers** (`group: operator`) — separately launched UIs (e.g. `standalone_operator.py`) or post-run processors.

Four traps live in the dispatch loop — `start_condition` being honoured only because the history poll releases on *acknowledgement*, `orch.last_action_uuid` being a `str` against a `UUID`-keyed dict, `loop_state == stopped` not meaning parked, and the head action being popped *before* its start condition is waited on. All four are in `helao/hexagon/app/CLAUDE.md`; read it before editing `orch_host.py`, `orch_effects.py` or `orch_dispatch.py`.

Action servers, experiments, and sequences are written as importable Python; the `experiment_libraries:` / `sequence_libraries:` lists in the config name modules under `helao/deploy/<deployment>/{experiments,sequences}/` that the orchestrator dynamically imports.

### Data and state on disk
Server output is rooted at the YAML's `root:` key (e.g. `C:\INST_hlo`):
- `LOGS/` — JSONL logs. Under `launch.py` every process sends records to the launcher's collector, which writes `helao_<prefix>.jsonl`; without a launcher each process writes `<server_key>.jsonl`. Files rotate every 300,000 records (gzipped in the background); rotated logs are deleted after 90 days; `artifacts_*.jsonl` (artefact SHA-256 ledger) is never deleted. Read with `helao_logging.read_logs`; duplicates from replay are dropped on `(server, logger, pid, seq, ts)`; `server` is the process's server key (`launch` for the launcher) and `logger` the module logger name. Spec: `docs/superpowers/specs/2026-10-26-jsonl-unified-logging-design.md`.
  - The collector listens on the config's `log_port` (default: one above the highest server port, never an RPC or plate-aligner port). `--reconnect` re-binds the same port. After `CTRL-d` the collector stops and children fall back to their own `<key>.jsonl`; they re-attach on their own once a `--reconnect` launcher binds the port again.
  - A visualizer-only launcher (`extraopt` `liveonly`/`gpvis`) shares the config, and so the port, with the full launcher of its group: it starts no collector and sets no `HELAO_LOG_ENDPOINT`, so its children write their own `<key>.jsonl`.
  - Logging traps: `helao/helpers/CLAUDE.md`.
- `STATES/` — pickled PID files and other runtime state.
- `RUNS` — the single per-run output tree consumed by `NativeSyncer`. Manual/diagnostic runs go to `DIAG` instead, which is **never synced**: `move_dir` skips the syncer handoff for a manual record, so a DIAG run has no `.prg` and no upload. Records are written there once and never move; lifecycle state lives in the per-server journals. `RUNS_*` (e.g. `RUNS_SYNCED`) is legacy read-only vocabulary for existing archives; see `helao/core/models/run_dir.py`.
- Record format (spec `docs/superpowers/specs/2026-10-23-json-storage-format-design.md`): records are `-act/-exp/-seq/-prc.json` (pretty) and data is `X.meta.json` + `X.jsonl`; an existing `.yml` record stays YAML; `.prg` stays YAML; S3 still gets `X.hlo.json`. Never glob `-act.yml`/`.hlo` directly — use `meta_glob`/`meta_kind`/`resolve_data_file`/`read_hlo`.
- Sequence and experiment records do not carry `planned_*` or `dispatched_*_abbr` (spec `docs/superpowers/specs/2026-11-24-record-schema-slimming-design.md`): every writer goes through `HelaoDict.record_dict()`. They carry `experiment_list` / `action_list` (dispatched uuids) instead, and a write-once `<ts>-seq.plan.json` / `<ts>-exp.plan.json` beside the record (named in `aux_files`, shipped to `<kind>/{uuid}.plan.json`) holds the stripped plan.

**What the syncer uploads to `raw_data/` is the record's own `files` list (`HelaoYml.upload_files`, minus nosync entries), not a directory glob.** The consequences that have bitten in production — transient staging files getting shipped, the `staging_path` length rule, and the once-unbounded push loop — are in `helao/hexagon/adapters/native/CLAUDE.md`.

### Two execution models: Orchestrator vs Runners
The orchestrator is the long-lived queue-and-dispatch service used in production. `helao/core/runners/` provides an alternative "micro-orchestrator" pattern (`micro_orch.py`) for callers that want a short-lived runner with no backend service. See `helao/core/runners/runner.md`.

## Conventions worth knowing
- `action_params` holds inputs only; produced values go through `ActionSession.set_output` (`ActionModel.set_output` for a session-less `Action`), the only writer of `action_output` (enforced by `helao/core/tests/test_action_output_single_writer.py`). The finalizer warns on params written after executor start. `to_global_params` and `process_params` read `action_output` first, then `action_params`.
- Drivers must implement the `HelaoDriver` ABC (`connect`/`get_status`/`stop`/`reset`/`disconnect`) and return `DriverResponse` objects; pollers extend `DriverPoller` with `get_data`. No device I/O in `__init__`; set `connect_on_startup = True` to have the host connect at startup (after `_base_hook`, before the poller).
- Action server modules expose a `makeApp(server_key) -> HelaoFastAPI` factory; Bokeh modules expose `makeBokehApp(...)`. The launchers find these by import path, so module/file names under `servers/*/` must match the `fast:` / `bokeh:` value in the config.
- Configs may be `.yml` (loaded via `yml_load`) or `.py` (which must define a top-level `config` dict). `read_config` accepts either a full path or a bare prefix and globs `helao/deploy/*/configs/<prefix>.*`.
- The `dummy: true` / `simulation: true` keys at the top of a config govern banner color and whether simulated drivers are used.
- Logging: do not instantiate loggers directly; use `helao.helpers.helao_logging.make_logger(__file__)` (or the already-initialized `logging.LOGGER`) so per-server log routing and email alerts work.
- Vendor-SDK drivers: Gamry (`comtypes`) here and Ocean Insight (`oceandirect`) in a private deployment are Windows-only. Galil (`gclib`) runs on Windows and Linux; its servers take `gclib_api` (`"1"` default: wrapper 1.0 `gclib.py()`; `"2"`: wrapper 2.x `gclib.Controller`), which must match the wrapper installed in the env. Most other code, and the `test` deployment's simulators, run on Linux. All three import their vendor package inside `connect()` (Galil: inside the channel's `open()`, which `connect()` calls), not at module scope, so the modules and their tests still import on Linux; `run_tests.py` then reports a missing package as `ENV` rather than `FAIL`.
- Output catalog: a folder under `helao/deploy/*/servers/`, `scripts/` or `processors/` that writes or publishes data documents every field in its `README.md` under `## Outputs` (type, structure, unit, meaning, `file:line`). Changing a written field means updating that table. `helao/helpers/readme_outputs.py` plus each deployment's `tests/test_readme_outputs.py` check the section exists.

### BioLogic potentiostats: three backends

`helao/deploy/hte/servers/biologic/biologic_server.py` (in the `hte` repo) serves the same technique endpoints from any of three drivers (`run_plan` excludes `olecom`) (the `BACKENDS` dict), chosen by the server's `pstat_backend` param — `eclib` (default), `olecom` (piloting EC-Lab over OLE COM) or `eclib2`. An absent key yields `eclib`; an *unrecognized* value raises. All three satisfy the `BiologicBackend` Protocol.

The OLE path is not a variation on the EClib one. What to know before editing it: `helao/deploy/hte/servers/biologic/CLAUDE.md` (in the `hte` repo).

### Andor Zyla + spectrograph (two driver variants)

`helao/deploy/hte/servers/andor/` (in the `hte` repo) holds one camera base and two variants, selected by the action server's `wl_source` param (`spectrograph` | `calibration`). An absent value yields the spectrograph driver; an unrecognized one raises. Vendor-import isolation, the calibration lifecycle, and one known-inert endpoint: `helao/deploy/hte/servers/andor/CLAUDE.md` (in the `hte` repo).
