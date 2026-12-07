# Conda default, pixi optional — design

Date: 2026-12-07. Branch: `feat/pixi-env` (PR #235). Amends
`2026-11-11-pixi-env-design.md`, which replaced conda outright.

## Goal

Keep both environment backends. Conda stays the default on every host; pixi is
opt-in per host. A host that opted in stays on pixi without repeating the flag.

Success:

- A conda host behaves exactly as on `unstable` today: `setup_env`,
  `update_env`, `helao.sh`/`.bat` and the other wrappers.
- A pixi host behaves exactly as on `feat/pixi-env` today: pixi-host-1, pixi-host-2 and the dev workstation
  need no action.
- The test suites of both paths pass.

## Backend detection rule

One rule, used by the activation scripts and by `update_env`:

> A host is on **pixi** when `<repo>/.helao-env/pixi.toml` and
> `<repo>/.helao-env/pixi.lock` both exist. Otherwise it is on **conda** (the
> env named `helao`).

`activate_helao.sh`/`.bat` already apply this rule. The only change there is to
drop the "WARNING: helao is still on conda; run setup_env.sh to move to pixi"
message: conda is a supported backend again, not a transition state.

## Entry points

### `setup_env.sh` / `setup_env.bat [--pixi] [prefix ...]`

`--pixi` is accepted at any position and removed before the prefixes go to
`helao_env.py`.

| `--pixi` | workspace exists | action |
|---|---|---|
| yes | either | Pixi body: the current `feat/pixi-env` script, unchanged. It installs pixi if missing, seeds `.helao-env/`, then runs `helao_env.py setup --backend pixi`. |
| no | no | Conda body: the `unstable` script. It creates the `helao` env from `helao_dev_<platform>.yml` if missing, uv-installs `requirements.txt`, runs `helao_env.py setup --backend conda`, then sets `PYTHONPATH` and `HELAOLAUNCH` with `conda env config vars set`. |
| no | yes | Refuse with exit 1: `this host uses pixi (.helao-env); run setup_env --pixi <prefixes>, or delete .helao-env to return to conda`. |

The refusal exists because the wrappers would keep activating pixi, so a conda
setup there would be silently unused.

### `update_env.sh` / `update_env.bat [prefix ...]`

Stays a one-line wrapper that runs `setup_env` in update mode
(`HELAO_ENV_MODE=update`). In update mode `setup_env` takes the backend from the
detection rule and ignores the table above.

- Pixi host: the current pixi update.
- Conda host: the `unstable` update, which runs
  `conda env update -f helao_dev_<platform>.yml`, uv-installs
  `requirements.txt`, then runs `helao_env.py update --backend conda`.
- `--pixi` in update mode fails with exit 1:
  `--pixi is a setup_env option; run setup_env --pixi <prefixes> to move this host to pixi`.
  Moving a host between backends is always an explicit `setup_env` run.

## `helao_env.py`

One module. It gains `--backend {conda,pixi}`, which is required: the shell
scripts always pass it, so the module never has to guess.

Shared and unchanged:

- `resolve_config`, `server_folders`, `pip_env_overrides`;
- the hte clone and pull logic (`hte_state`, `ensure_hte`, `wants_hte`, ...);
- the states files: `states_paths`, `_write_states`, `stored_configs`;
- `main`'s prefix and update flow.

Backend-specific:

- `install_pixi(folders, states_files, ...)` is the current pixi `install()`,
  renamed.
- `install_conda(folders, ...)` is `unstable`'s `install()`, renamed: one
  merged `conda env update --prefix sys.prefix` from the folders'
  `environment*.yml`, then `uv pip install` per folder `requirements.txt` with
  the `pip_env` overrides. `merge_environment`, `_conda` and `_child_env` come
  back with it.
- `record(configs, backend)` writes the states files for both backends, as the
  pixi version does now. For conda it then runs
  `conda env config vars set HELAO_STATION_PREFIXES=...`, as `unstable` does.
  Pixi needs no extra step, because `pixi_compose` puts the variable in the
  workspace's activation env.
- The "no configs" messages in `main` name the backend's base spec:
  `helao_dev_<platform>.yml` for conda, `pixi.toml` for pixi. The pixi-only
  hint "a host moving from conda must name its prefixes once" stays on the
  pixi path.

`tomli_w` and `pixi_compose` stay imported only inside `install_pixi`, so the
conda path never needs them.

## Files restored from `unstable`

The `unstable` versions as of the merge, including the `greenlet` addition:

- `helao_dev_linux-64.yml`, `helao_dev_win-64.yml`;
- `helao_pinned_linux-64.yml`, `helao_pinned_win-64.yml`;
- `requirements.txt`, `requirements_pinned_linux-64.txt`,
  `requirements_pinned_win-64.txt`;
- `repin_envs.py`, `helao/core/tests/test_repin_envs.py`.

Pins: `repin_envs.py` stays the conda repin tool; `pixi.lock` (`pixi lock`)
stays the pixi one. Each backend keeps its own pins. Keeping pinned versions
equal across backends is out of scope.

## Keeping the package lists in step

New test `helao/core/tests/test_env_parity.py`. It compares package names,
normalised to lowercase with `_` read as `-`:

- pixi side: `[dependencies]` and `[pypi-dependencies]`, top level and every
  `[target.*]`;
- conda side: `helao_dev_linux-64.yml` and `helao_dev_win-64.yml`
  dependencies (the pip sub-list included), plus `requirements.txt`.

The test fails if either side has a name the other lacks, unless the name is in
`PIXI_ONLY` or `CONDA_ONLY`. Each entry carries a one-line reason. A name on
the conda side as a conda package and on the pixi side as a PyPI package (or
the reverse) is allowed, because some packages move to PyPI on purpose. Only
the name has to match.

Today's differences and how they are resolved:

| name | side | resolution |
|---|---|---|
| `tomli-w` | pixi only | `PIXI_ONLY`: `install_pixi` writes the composed manifest with it |
| `jupyterlab` | both (conda as `conda-forge::jupyterlab`) | none: the parity test strips a `channel::` prefix |
| `polars` | pixi only (823e304b) | add `polars` to both `helao_dev_*.yml` |
| `yamlrocks` | pixi only (823e304b) | add `yamlrocks` to `requirements.txt` (PyPI only) |

`feat/polars-logs-env` may add `polars` to the conda side as well. Whichever
branch merges second resolves the duplicate.

`CONDA_ONLY` starts empty.

## Tests

- `test_helao_env.py`: the current pixi tests stay, with `--backend pixi`
  passed where `main` is called. `unstable`'s conda tests for `install` and
  `record` (command lines, `pip_env` overrides, the conda vars call) come back
  as `install_conda` / `record(..., "conda")` tests.
- `.bat` scripts: no test runs cmd today. A static check
  (`test_env_bat_text.py`) checks the flag, backend and message strings.
  One manual run on a Windows host (a Linux dev host) checks behaviour: conda setup,
  `--pixi` refusal, update autodetect.
- `test_env_wrappers.py`, bash, against stub conda/pixi/uv:
  - `--pixi` at the first, middle and last position selects pixi and is
    stripped from the prefixes;
  - with no `--pixi` and an existing workspace, setup refuses with the message
    above and exit 1;
  - update with a workspace runs pixi; update without one runs conda;
  - update with `--pixi` fails;
  - `activate_helao` prints no conda warning.
- `test_env_parity.py`, new, as above.
- `test_repin_envs.py`, restored.
- `test_pixi_compose.py` and `test_tljh_kernel_script.py`: unchanged.

## Docs

- `CLAUDE.md`, "Environment & common commands": conda env `helao` is the
  default (`setup_env <prefixes>`); pixi is opt-in (`setup_env --pixi
  <prefixes>`) and sticky through `.helao-env/`; `update_env` detects the
  backend. Name both pin tools. Keep the existing conda text from `unstable`
  and append the pixi paragraph instead of replacing it.
- `readme.md`: the same, in the setup section.
- Each private deployment's `CLAUDE.md`/`readme.md`: env lines say "the root
  `setup_env` (conda by default, pixi with `--pixi`)". Package locations read
  "base `helao_dev_*.yml` / `pixi.toml`".

## Order of work

1. Merge `unstable` into `feat/pixi-env`.
   - Env yml and pin conflicts: keep `unstable`'s version (no longer deleted).
   - Runner conflicts: take `unstable`.
2. Restore the remaining conda files listed above.
3. Change `helao_env.py`, then the scripts, then the tests and docs.
4. Merge `main` into each private deployment's `feat/pixi-env`, resolving the
   Deployment-F `CLAUDE.md` and Deployment-A a server `README.md` conflicts with the
   wording above.
5. Verify:
   - the suites above;
   - `run_unit_tests.py`;
   - on the dev workstation, a conda `setup_env test` in a scratch clone with a
     temporary `root`;
   - an `update_env` on one pixi host (pixi-host-2).

Nothing is committed or pushed without the user's approval. Note1 and the
stations stay on conda and need no action when PR #235 merges.

## Out of scope

- Converting any host between backends.
- Windows `.bat` gates on real stations, which stay open from the original
  pixi spec.
- Keeping pinned versions equal across backends.
