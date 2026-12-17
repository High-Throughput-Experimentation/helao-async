# Unified `helao` CLI design

Date: 2026-12-17
Status: approved in brainstorming, awaiting spec review

## Goal

Replace the per-platform root scripts used after setup (`update.*`, `switch.*`,
`reset_unstable.bat`, `hipy.bat`, `launch.bat`, `update_env.*`) with one
cross-platform `helao` command, and add operations that have no script today:
`list`, `status`, `stop`, `logs`.

Why: the bash and cmd copies have drifted. `update.bat` runs
`fetch --prune` / `reset --hard` / `pull` in nested deploy repos while
`update.sh` only runs `git pull`; `reset_unstable` and `hipy` exist only for
Windows; the default-branch fallback in `switch` is written twice. One Python
implementation behind thin shell launchers removes the duplication.

## Scope

In scope: every operation after the environment exists.

Out of scope, and kept as shell scripts: `setup_env.sh`/`.bat` and
`activate_helao.sh`/`.bat`/`.ps1`. They run before any Python environment
exists. `launch.py`, `run_tests.py`, `run_unit_tests.py` and `repin_envs.py`
stay and keep working as `python <script>`; the CLI calls them.

## Decisions taken during brainstorming

1. The command is `helao` with subcommands. `helao <prefix>` (the old launch
   form) still launches but prints a deprecation warning to stderr; a later
   release makes it an error that names `helao launch <prefix>`.
2. The replaced root scripts are deleted, not kept as shims.
3. Bare `helao` and `helao help` print every subcommand with a one-line
   description that names the root script it replaces. `helao help <verb>` and
   `helao <verb> -h` print that subcommand's options.
4. `setup_env` installs a launcher on the user's PATH so `helao` works from any
   directory. The launcher is bound to the checkout of the last `setup_env`
   run; `--repo <path>` (first argument only) or `HELAO_REPO` overrides it.
5. argparse, standard library only at module top level. No typer/click: they
   are only transitive dependencies today, and declaring them means touching
   `pixi.toml`, `requirements.txt` and the conda yml (`test_env_parity.py`).
6. `update` and `switch` refuse to touch a dirty repo unless `--force`.
7. `helao/deploy/test/configs/test.yml` is renamed to `sim.yml`, because
   `helao test` is now a subcommand. A guard test keeps config prefixes and
   subcommand names disjoint.

## Architecture

```
PATH launcher (written by setup_env, holds the repo path)
  Linux:   ~/.local/bin/helao                  exec <repo>/helao.sh "$@"
  Windows: %USERPROFILE%\.local\bin\helao.cmd  "<repo>\helao.bat" %*
        |   --repo <path> as first argument, or HELAO_REPO, overrides <repo>
        v
<repo>/helao.sh | helao.bat   source/call activate_helao.*, then python -m helao.cli
        |   exit code 100 from python: run setup_env.* in update mode (see env update)
        v
helao/cli/__main__.py         argparse subparsers, HELP table, deprecated-prefix path
   git_ops.py     update, switch
   env_ops.py     env update (handoff), env repin
   run_ops.py     launch, ipython, test
   group_ops.py   list, status, stop, logs
```

### Rules for the package

- Module top level imports only the standard library. Each subcommand imports
  what it needs inside its own function. A half-updated or broken environment
  can then still run `help`, `update` and `switch`, which are how it gets
  fixed.
- `git_ops.py` imports nothing after a git command has run, so a pull cannot
  mix old and new CLI code in one run.
- Paths are resolved through symlinks (`Path.resolve()`, `%~f` in cmd), so a
  symlinked checkout counts as one checkout.

### Shell launchers

`helao.sh`:

```bash
#!/usr/bin/env bash
HA_DIR=$(dirname "$(readlink -f "$0")")
source "$HA_DIR/activate_helao.sh" || exit 1
python -m helao.cli "$@"
rc=$?
if [ "$rc" -eq 100 ] && [ "$1" = env ] && [ "$2" = update ]; then
    args=(); for a in "${@:3}"; do [ "$a" = --force ] || args+=("$a"); done
    exec env HELAO_ENV_MODE=update bash "$HA_DIR/setup_env.sh" "${args[@]}"
fi
exit $rc
```

The handoff runs only when the command was `env update`, so a launch or test
run that happens to exit 100 never triggers `setup_env`. `--force` is the CLI's
own flag and is dropped before forwarding.

`helao.bat` constraint: cmd reads a running batch file from disk by byte
offset. When `helao update` makes git rewrite `helao.bat` during the run, cmd
continues reading the new bytes at the old offset. Every path after the Python
call must therefore sit on the line that runs Python, e.g.
`python -m helao.cli %* & if errorlevel 100 if not errorlevel 101 (call "%~dp0setup_env.bat" ...) & exit /b`.
The argument list after `env update` is built before that line with a shift
loop, as `setup_env.bat` already does (`%*` ignores `shift`). The exact form is
an implementation detail; the constraint is not. As in `helao.sh`, the
handoff runs only when the first two arguments were `env update`, and
`--force` is not forwarded.

`HELAOLAUNCH` keeps pointing at `helao.sh`/`.bat`, so tools that use it keep
working through the deprecated-prefix path until they are updated to pass
`launch`.

### PATH launcher install

`setup_env.sh`/`.bat` write the launcher on every run (the last checkout set up
wins) and add its directory to the user PATH once if it is missing: a line in
`~/.profile` on Linux, the user PATH in the registry on Windows (never the
machine PATH; see "Deviations and decisions made during execution"). The launcher handles `--repo <path>` only as its first argument and
otherwise passes every argument through unchanged.

## Subcommands

| command | replaces |
|---|---|
| `help [<verb>]` | (new) |
| `list [--all]` | (new) |
| `launch <prefix> [extraopt] [flags]` | `helao.sh`/`.bat <prefix>` (`launch.bat` has no verb: `python <repo>/launch.py <prefix>` in an env you activated yourself) |
| `ipython [args]` | `hipy.bat` |
| `update [--force]` | `update.sh`/`.bat` |
| `switch [<deploy>] <branch> [--force]` | `switch.sh`/`.bat`, `reset_unstable.bat` (`switch unstable`) |
| `env update [<prefix>...] [--force]` | `update_env.sh`/`.bat` |
| `env repin [args]` | `python repin_envs.py` |
| `test [--unit] [args]` | `python run_tests.py`, `python run_unit_tests.py` |
| `status [<prefix>] [--stale]` | (new) |
| `stop <prefix>` | (new; same teardown as `launch.py --force-relaunch`) |
| `logs [<prefix>] [filters] [-f] [--no-pager]` | (new) |

The help table is the list above, kept in one data structure in
`__main__.py`; a test checks that every subparser and every deleted script name
appears in it.

### Repositories touched by `update` and `switch`

The parent repo plus every `helao/deploy/*` directory that has its own `.git`.
`base` and `test` are tracked by the parent. A deploy directory without `.git`
prints `skipping <name>: not a git repo (run helao env update)`.

### `update [--force]`

1. Check every repo before changing any. A repo is dirty when
   `git status --porcelain --untracked-files=no` prints anything. Untracked
   files do not count: `reset --hard` leaves them alone.
2. If any repo is dirty and `--force` was not given: list each dirty repo with
   its changed files, change nothing, exit 1.
3. Otherwise, per repo: `git -C <repo> fetch --prune --all`, `reset --hard`,
   `pull --ff-only`. `--ff-only` is new: a station branch that has diverged
   fails with git's message instead of creating a merge commit.
4. A failure in one repo does not stop the others. End with a table: repo, old
   commit, new commit, ok/FAIL. Exit non-zero if any repo failed.
5. If any of these changed between the old and new commit, print
   `env files changed: run helao env update`: `pixi.toml`, `pixi.lock`,
   `requirements*.txt`, `helao_dev_*.yml`, and any server folder's
   `environment*.yml` or `requirements.txt`.

### `switch [<deploy>] <branch> [--force]`

- Same dirty check as `update`.
- Per repo, after `fetch --all`:
  - `origin/<branch>` exists: `git switch -C <branch> origin/<branch>`. This
    resets the local branch to the remote, which is what the current
    `branch -D unstable` sequence achieves (`unstable` is force-pushed), now
    applied the same way to every branch and every repo.
  - Before that, if `git rev-list origin/<branch>..<branch>` is non-empty (local
    commits not on the remote), refuse unless `--force`. Today's `-D` deletes
    them silently.
  - Only a local branch exists: `git switch <branch>`.
  - The branch exists nowhere: switch to the repo's default branch, resolved by
    the fallback chain in `switch.sh` (`origin/HEAD`, then
    `remote set-head origin -a`, then `main`, `master`, then the first remote
    branch). If nothing resolves, leave the repo as it is and say so.
- `switch <deploy> <branch>` touches only `helao/deploy/<deploy>`.
- There is no `reset` subcommand: `reset_unstable.bat` is `switch unstable`
  limited to the parent repo, and the help table says so.

### `env update [<prefix>...] [--force]`

On Windows, `conda env update -n helao` and `pixi install` cannot replace
`python.exe` and its DLLs while a Python from that environment runs, and the
CLI is such a Python. The update is therefore handed back to the shell:

1. The Python CLI checks that no group is live (the `status` scan below). With
   a live group and no `--force`, it refuses and names the groups.
2. It rejects `--pixi` as today: changing backend is an explicit `setup_env`
   run.
3. It exits with code 100.
4. `helao.sh`/`.bat` see 100 and run `setup_env.*` with `HELAO_ENV_MODE=update`
   and the arguments after `env update` (without `--force`). No environment
   Python is running by then.

Linux uses the same handoff so both platforms behave alike.

### `env repin [args]`

`runpy.run_path("repin_envs.py", run_name="__main__")` with the arguments
passed through. It only solves environments, it does not modify the active
one.

### `launch <prefix> [extraopt] [flags]`

- `runpy.run_path("launch.py", run_name="__main__")` with
  `sys.argv = ["launch.py", <prefix>, *rest]`, in the CLI process. The process
  tree is unchanged (shell, then one Python running the launcher), so
  `PR_SET_PDEATHSIG`, the Windows Job Object and `CTRL-d` behave as
  `helao/helpers/CLAUDE.md` describes.
- The removal of the leftover `helao/core/servers` directory moves here from
  `helao.sh`/`.bat`.
- If `<prefix>` is not in `helao list`, print a warning and continue. Base-only
  configs such as `sim` run on the base environment without being recorded.
- Risk to check during implementation: anything in `launch.py` that relies on
  `multiprocessing` spawn or on `sys.modules["__main__"].__file__`. If that
  breaks under `runpy`, fall back to `subprocess` with the exit code passed
  through, at the cost of one extra Python parent, and record the reason.
- `helao <prefix> ...` (first argument is not a subcommand) prints the
  deprecation warning and runs this subcommand.

### `ipython [args]`

`IPython.start_ipython(argv=args)`, imported inside the function.

### `test [--unit] [args]`

`runpy.run_path("run_tests.py")`, or `run_unit_tests.py` with `--unit`, with
the remaining arguments (`--list`, `--filter`, `--timeout`) passed through.

### `list [--all]`

- Source: the existing record. `HELAO_STATION_PREFIXES` names the
  `<root>/STATES/setup_env_prefixes.json` files; each holds a JSON list of
  absolute config paths written by `helao_env.record()`. The CLI reads them
  through `helao_env._existing_states_files(os.environ)` and the existing loader
  (made public if needed); it adds no second reader.
- One row per config: prefix, deployment, `root:`, config path. The prefix is
  printed as `<deployment>/<prefix>` when the bare name exists in more than one
  deployment. A recorded path whose file is gone is marked `missing`.
- Nothing recorded: `no station configs recorded (base env only); run
  helao env update <prefix>`.
- `--all` lists every `helao/deploy/*/configs/*` config and marks the recorded
  ones with `*`.

### `status [<prefix>] [--stale]`

- One `psutil.process_iter()` pass. A process belongs to a group when its
  command line matches `<fast|bokeh|reflex>_launcher.py <prefix> <server_key>`,
  the same test `launch.py` uses to confirm live members. Matches are grouped
  by prefix; group and port come from that prefix's config.
- This finds every running group whatever its `root:`, including unrecorded
  sim configs and groups whose pid file is gone. Parsing
  `pids_<prefix>_<extraopt>.pck` names instead would be ambiguous for prefixes
  that contain `_`.
- Monitor state: a process whose command line is `launch.py <prefix>` or
  `helao.cli launch <prefix>` (or the deprecated `helao.cli <prefix>`) means
  the monitor is attached; none means detached (resume with
  `helao launch <prefix> --reconnect`).
- Output, one block per live prefix:

  ```
  sim   (test)  monitor: attached   root: C:/INST_hlo/DATA
    ORCH   orchestrator  pid 4120  :8001  up
    SIM    action        pid 4133  :8002  up
  ```

- `status <prefix> --stale` also reads that prefix's pid files and lists dead
  or recycled PIDs. Removing stale pid files stays with `launch.py`.
- Exit 0 when at least one group is live, 1 when none is.

The process scan is one shared function. `launch.py`'s refusal check for a
group still running and `stop` both use it, so there is one matcher.

### `stop <prefix>`

- Finds the members with the `status` scan and runs the teardown used by
  `--force-relaunch`: the ordered `/shutdown` sweep, then signal and reap by
  PID. `shutdown_live_members(pidd, confDict)` in `launch.py` is refactored to
  accept the scanned members, and both callers use it.
- Works for a detached group and for a group whose monitor runs in another
  terminal; that monitor sees its children exit and ends.

### `logs [<prefix>] [--server K] [--level L] [--since T] [--grep RE] [-f] [--no-pager]`

- Reads `<root>/LOGS` of the prefix (default: the single live or recorded
  prefix; ambiguous means an error that lists the choices) with
  `helao.helpers.log_jsonl.read_logs`, which already merges live and rotated
  `.gz` files and drops replay duplicates. Applies the filters.
- One line per record: `ts level server logger message`. Level colours are
  24-bit ANSI derived from `helao/ui/shared/palette.py`, so the palette guard
  holds.
- Pager: `$PAGER`, else `less` on PATH, else Git for Windows'
  `usr\bin\less.exe` (found from `git --exec-path`), else `pydoc.pager`. `less`
  runs as `less -R`, or `less -R +F` with `-f`, reading the text on stdin.
  Navigation is less's own: `j`/`k`, `Ctrl-d`/`Ctrl-u`, `g`/`G`, `/` and `?`
  search, `n`/`N`, `&pattern` filter, `F` follow, `q` quit.
- `--no-pager`, or stdout not a terminal, prints to stdout.
- `-f` without `less` falls back to polling the JSONL file and printing new
  records.

## Deviations and decisions made during execution

Where an earlier section of this document says otherwise, this section wins.

1. `launch.bat` is not replaced by `helao launch`. Its purpose is launching from
   an already active other env, without activation. `helao help` lists it under
   "removed without a command" with `python <repo>/launch.py <prefix>`.
2. The Windows user PATH is edited through the registry, not `setx`: `setx`
   truncates at 1024 characters and would copy the machine PATH into the user
   PATH. `setup_env.bat` writes the value as `REG_EXPAND_SZ`, so existing
   `%VAR%` entries stay unexpanded.
3. `helao.sh`/`.bat` prepend their own repo to `PYTHONPATH`, so
   `--repo <other checkout>` cannot import the CLI from whatever checkout the
   env's `PYTHONPATH` names. They run `python -P -m helao.cli`: `-P` keeps the
   current directory off `sys.path`.
4. `helao.bat` gains `setlocal`: activation does not leak into the calling cmd.
   `activate_helao.bat` is the way to get an activated cmd. Its python line ends
   with `goto :eof`, so cmd never reads on past the line when git has rewritten
   the file.
5. `status` prints no deployment column (the scan knows the config token, not
   its deployment).
6. The verb/config guard lives once in `helao/cli/tests/` and globs every
   `helao/deploy/*/configs`, so it covers every deployment present on the host
   that runs the sweep.
7. `update` resets (`reset --hard`) only with `--force`. Without it, `update`
   refuses a dirty repo and pulls `--ff-only`.
8. `switch --force` discards local changes and unpushed commits.
9. `stop` goes through the launcher (the monitor) first on Linux. On Windows it
   runs the pid-file shutdown sweep (`launch.shutdown_live_members`, unchanged
   for each `pids_<prefix>_*.pck`) first, then signals by PID whatever the scan
   still finds. On Linux it waits on the launcher for up to `STOP_WAIT_SECONDS` = 180 s; on Windows the wait is `shutdown_live_members`' own timeouts. `shutdown_live_members` is not
   refactored.
10. `logs -f` keys its read offsets by file identity, not by path, so it follows
    a file across rotation.

## Other changes

- Rename `helao/deploy/test/configs/test.yml` to `sim.yml`. Update
  `helao/deploy/test/runners/README.md` and the docstrings of
  `simulatews_runner.py` and `test_runner.py`. Older plans and specs under
  `docs/superpowers/` keep the old name as a historical record.
- Delete `update.sh`, `update.bat`, `switch.sh`, `switch.bat`,
  `reset_unstable.bat`, `hipy.bat`, `launch.bat`, `update_env.sh`,
  `update_env.bat`.
- Update `CLAUDE.md` (environment and launch sections) and any README that
  names the deleted scripts.

## Error handling

- Missing or broken environment: `activate_helao.*` already prints the
  `setup_env` command and fails; the launcher exits with its code.
- Unknown subcommand that is also not a config prefix: argparse usage error
  plus the help table.
- git failures: git's own message per repo, the summary table, non-zero exit.
- `stop` or `logs` with an unknown prefix: error naming `helao list --all`.

## Testing

Unit tests in `helao/cli/tests/`, collected by `run_tests.py`:

- argument parsing, the deprecated `helao <prefix>` path and its warning;
- help table completeness (every subparser, every deleted script name);
- git operations on throwaway repos in a tmp directory: dirty refusal,
  `--force`, `--ff-only` failure, `switch` default-branch fallback, refusal to
  drop local commits, nested-repo discovery;
- `list` from a fake states file and `HELAO_STATION_PREFIXES`;
- `status` matching on synthetic command lines (the matcher is a pure function
  of the command line);
- `logs` line formatting from a fixture JSONL;
- `env update` exit code 100 and refusal with a live group;
- guard: no config prefix in any deployment equals a subcommand name. Each
  deployment's sweep runs it, so private deployments are covered.

Shell launchers: a Linux smoke test runs `helao.sh help`. The Windows
properties (one-line self-update safety of `helao.bat`, exit code 100 handoff,
`helao.cmd` on PATH, PowerShell invocation) need a check on a Windows station;
they cannot be exercised on Linux.
