# Conda default, pixi optional — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Keep both helao env backends on `feat/pixi-env`: the conda env `helao` stays the default, `setup_env --pixi` opts a host into pixi, and `update_env` detects the backend.

**Architecture:** One detection rule: `.helao-env/pixi.toml` + `.helao-env/pixi.lock` present means pixi, otherwise conda. `setup_env.sh`/`.bat` parse `--pixi` and branch into the pixi body (from `feat/pixi-env`) or the conda body (from `unstable`). `helao_env.py` takes a required `--backend`; `install()` and `record()` dispatch per backend, everything else stays shared. The conda files deleted on the branch come back from `unstable`, and a parity test keeps `pixi.toml` and the conda files listing the same packages.

**Tech Stack:** bash, cmd batch, Python 3.14, pytest, conda (miniforge, rattler solver), uv, pixi.

**Spec:** `docs/superpowers/specs/2026-12-07-conda-default-pixi-optional-design.md` (read it first).

## Global Constraints

- Work in the existing worktree `WT=/mnt/STORAGE/repos/helao/wt-pixi-env` (branch `feat/pixi-env`). Use `git -C <repo>` on every git call.
- Test interpreter: `PY=/home/dan/miniforge3/envs/helao/bin/python`. Run tests as `cd $WT && PYTHONPATH=$WT $PY -m pytest <file> -q`.
- Run `black` on changed `.py` files right before each commit: `$PY -m black <files>`.
- Commits are local only. **Never `git push`**. Never `git stash`. Commit only after the user approves executing this plan.
- Never write under `/mnt/wd4`, `/mnt/st2`, `/mnt/k`, `/mnt/j` or `/mnt/i`.
- Never name private deployments in tracked parent-repo files (this repo is public). Say "private deployments".
- Exact user-facing messages (copy verbatim):
  - refusal: `this host uses pixi (.helao-env); run setup_env --pixi <prefixes>, or delete .helao-env to return to conda`
  - update flag: `--pixi is a setup_env option; run setup_env --pixi <prefixes> to move this host to pixi`
  - no conda: `ERROR: conda not found; install miniforge, or run setup_env --pixi <prefixes>`
- `PIXI_ONLY` allow-list: `tomli-w` (jupyterlab dropped in Task 2: the conda ymls carry it as `conda-forge::jupyterlab`). `CONDA_ONLY` starts empty.

## Review Focus

1. **`CONDA_EXE` unset but `conda` on PATH** (non-interactive shells, cron): setup must still find conda; with neither, it fails with the no-conda message instead of sourcing `/etc/profile.d/conda.sh`. Tested in Task 4 (`test_conda_setup_without_conda_names_both_ways_out`, `test_conda_found_on_path_without_conda_exe`).
2. **`.helao-env/pixi.toml` without `pixi.lock`** (a failed first pixi setup): it counts as conda for setup, update and activation alike, so no command refuses with "this host uses pixi" while activation runs conda. Tested in Task 4 (`test_toml_without_lock_counts_as_conda_for_setup`).
3. **`helao_env.py` failing on the conda path**: setup must stop before `conda env config vars set`, so a failed run never re-points `PYTHONPATH`. Tested in Task 4 (`test_conda_setup_stops_when_helao_env_fails`).
4. **`--pixi` spelled at a position other than first, or given to `update_env`**: stripped, and never passed through as a config prefix. Tested in Task 4 (parametrized test) and Task 3 (`helao_env.py` itself rejects `--pixi` as an unknown argument, so a leaked flag fails loudly).
5. **Calling `helao_env.py` without `--backend`** (an old wrapper, or a hand-typed call): argparse exits 2 naming `--backend` and never guesses. Tested in Task 3 (`test_main_requires_backend`).

---

### Task 1: Merge `unstable` into `feat/pixi-env`

**Files:**
- Modify (merge): whole tree; conflict files `helao_dev_linux-64.yml`, `helao_dev_win-64.yml`, `helao_pinned_linux-64.yml`, `helao_pinned_win-64.yml`, `helao/deploy/test/runners/{README.md,oersim_runner.py,simulatews_runner.py,test_runner.py}`

**Interfaces:**
- Consumes: `origin/unstable`, `origin/feat/pixi-env`.
- Produces: a merge commit on local `feat/pixi-env` that has the four conda env ymls (with `greenlet`) and `unstable`'s runner modules.

- [ ] **Step 1: Check the worktree is clean and synced**

```bash
WT=/mnt/STORAGE/repos/helao/wt-pixi-env
git -C $WT fetch origin
git -C $WT status --short            # expect only the untracked spec + this plan
git -C $WT rev-list --left-right --count feat/pixi-env...origin/feat/pixi-env   # expect "0	0"
```

- [ ] **Step 2: Baseline the suites this plan touches (record failures in the job dir)**

```bash
PY=/home/dan/miniforge3/envs/helao/bin/python
cd $WT && PYTHONPATH=$WT $PY -m pytest helao/core/tests/test_helao_env.py helao/core/tests/test_env_wrappers.py helao/core/tests/test_pixi_compose.py helao/core/tests/test_tljh_kernel_script.py -q > $CLAUDE_JOB_DIR/tmp/baseline.txt 2>&1; tail -3 $CLAUDE_JOB_DIR/tmp/baseline.txt
```
Expected: all pass. If anything fails, stop and report it; do not continue on a red baseline.

- [ ] **Step 3: Merge without committing, resolve the eight conflicts to `unstable`'s side**

```bash
git -C $WT merge --no-ff --no-commit origin/unstable
git -C $WT checkout origin/unstable -- helao_dev_linux-64.yml helao_dev_win-64.yml helao_pinned_linux-64.yml helao_pinned_win-64.yml helao/deploy/test/runners/README.md helao/deploy/test/runners/oersim_runner.py helao/deploy/test/runners/simulatews_runner.py helao/deploy/test/runners/test_runner.py
git -C $WT add helao_dev_linux-64.yml helao_dev_win-64.yml helao_pinned_linux-64.yml helao_pinned_win-64.yml helao/deploy/test/runners
git -C $WT diff --name-only --diff-filter=U    # expect empty
git -C $WT grep -n -E 'conda run' -- helao/deploy/test/runners   # expect no hits
```

- [ ] **Step 4: Run the baseline suites plus the runner tests**

```bash
cd $WT && PYTHONPATH=$WT $PY -m pytest helao/core/tests/test_helao_env.py helao/core/tests/test_env_wrappers.py helao/core/tests/test_pixi_compose.py helao/core/tests/test_runner_requirements.py -q 2>&1 | tail -3
```
Expected: all pass.

- [ ] **Step 5: Commit the merge**

```bash
git -C $WT commit -m "Merge unstable into feat/pixi-env

Keep the conda env ymls (unstable added greenlet; conda stays the default
backend per docs/superpowers/specs/2026-12-07-conda-default-pixi-optional-design.md)
and take unstable's runner modules, which already dropped conda run."
```

---

### Task 2: Restore the conda files; add the parity test

**Files:**
- Restore from `origin/unstable`: `requirements.txt`, `requirements_pinned_linux-64.txt`, `requirements_pinned_win-64.txt`, `repin_envs.py`, `helao/core/tests/test_repin_envs.py`
- Modify: `helao_dev_linux-64.yml`, `helao_dev_win-64.yml` (add `polars`), `requirements.txt` (add `yamlrocks`)
- Create: `helao/core/tests/test_env_parity.py`

**Interfaces:**
- Consumes: Task 1's merged tree.
- Produces: `PIXI_ONLY` / `CONDA_ONLY` dicts in `test_env_parity.py`. Later tasks add packages to both sides.

- [ ] **Step 1: Restore the files**

```bash
git -C $WT checkout origin/unstable -- requirements.txt requirements_pinned_linux-64.txt requirements_pinned_win-64.txt repin_envs.py helao/core/tests/test_repin_envs.py
```

- [ ] **Step 2: Write the parity test**

Create `helao/core/tests/test_env_parity.py`:

```python
"""pixi.toml and the conda env files list the same package names.

Spec: docs/superpowers/specs/2026-12-07-conda-default-pixi-optional-design.md
("Keeping the package lists in step"). Names only; pins and the conda/PyPI
side of a package may differ on purpose.
"""

import re
import tomllib
from pathlib import Path

from ruamel.yaml import YAML

REPO = Path(__file__).resolve().parents[3]

PIXI_ONLY = {
    "tomli-w": "helao_env.install_pixi writes the composed manifest with it",
    "jupyterlab": "the base pixi env serves the TLJH kernel host "
    "(tools/tljh_pixi_kernel.sh); conda hosts have their own Jupyter",
}
CONDA_ONLY: dict[str, str] = {}


def _norm(spec: str) -> str:
    name = re.split(r"[\s<>=!~\[;]", spec.strip(), maxsplit=1)[0]
    return name.lower().replace("_", "-")


def pixi_names() -> set[str]:
    t = tomllib.loads((REPO / "pixi.toml").read_text(encoding="utf-8"))
    out: set[str] = set()
    for sec in [t, *t.get("target", {}).values()]:
        for key in ("dependencies", "pypi-dependencies"):
            out |= {_norm(k) for k in sec.get(key, {})}
    return out


def conda_names() -> set[str]:
    out: set[str] = set()
    for plat in ("linux-64", "win-64"):
        text = (REPO / f"helao_dev_{plat}.yml").read_text(encoding="utf-8")
        for dep in YAML(typ="safe").load(text)["dependencies"]:
            if isinstance(dep, dict):
                out |= {_norm(p) for p in dep.get("pip", [])}
            else:
                out.add(_norm(dep))
    for line in (REPO / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line and not line.startswith("-"):
            out.add(_norm(line))
    return out


def test_pixi_and_conda_list_the_same_packages():
    pixi, conda = pixi_names(), conda_names()
    assert sorted(pixi - conda - set(PIXI_ONLY)) == []
    assert sorted(conda - pixi - set(CONDA_ONLY)) == []


def test_allow_lists_hold_no_stale_names():
    pixi, conda = pixi_names(), conda_names()
    assert [n for n in PIXI_ONLY if not (n in pixi and n not in conda)] == []
    assert [n for n in CONDA_ONLY if not (n in conda and n not in pixi)] == []


def test_norm_reads_conda_pip_and_extras_forms():
    assert _norm("python=3.14") == "python"
    assert _norm("xy[reflex]") == "xy"
    assert _norm("Typing_Extensions>=4") == "typing-extensions"
    assert _norm("pymodbus ; sys_platform == 'win32'") == "pymodbus"
```

- [ ] **Step 3: Run it; it must fail on exactly polars and yamlrocks**

Run: `cd $WT && PYTHONPATH=$WT $PY -m pytest helao/core/tests/test_env_parity.py -q`
Expected: `test_pixi_and_conda_list_the_same_packages` FAILS with `['polars', 'yamlrocks'] == []`; the other two pass. Any other name in the diff means the spec's table is stale: stop and report it.

- [ ] **Step 4: Add the two packages to the conda side**

In both `helao_dev_linux-64.yml` and `helao_dev_win-64.yml`, add `  - polars` to the dependency list in alphabetical position (after `plotly`). Append to `requirements.txt`:

```
# PyPI only: not on conda-forge.
yamlrocks
```

Do not touch the `*_pinned_*` files; `repin_envs.py` moves pins (spec: each backend keeps its own pins).

- [ ] **Step 5: Run parity and repin tests**

Run: `cd $WT && PYTHONPATH=$WT $PY -m pytest helao/core/tests/test_env_parity.py helao/core/tests/test_repin_envs.py -q`
Expected: all pass.

- [ ] **Step 6: Commit**

```bash
$PY -m black helao/core/tests/test_env_parity.py
git -C $WT add requirements.txt requirements_pinned_linux-64.txt requirements_pinned_win-64.txt repin_envs.py helao/core/tests/test_repin_envs.py helao/core/tests/test_env_parity.py helao_dev_linux-64.yml helao_dev_win-64.yml
git -C $WT commit -m "feat(env): restore the conda env files; parity test against pixi.toml

Conda stays the default backend. test_env_parity fails when pixi.toml and
helao_dev_*.yml + requirements.txt list different package names, except the
PIXI_ONLY/CONDA_ONLY entries, each with its reason. polars and yamlrocks
(pixi only since 823e304b) join the conda side."
```

---

### Task 3: `helao_env.py` — `--backend`, conda install and record

**Files:**
- Modify: `helao_env.py` (docstring; imports; `_run`; add `merge_environment`, `_conda`, `_child_env`, `install_conda`; rename `install` to `install_pixi`; new dispatching `install`; `record`; `main`)
- Test: `helao/core/tests/test_helao_env.py`

**Interfaces:**
- Consumes: nothing new.
- Produces (used by Task 4's scripts):
  - CLI: `python helao_env.py {setup,update} --backend {conda,pixi} [prefix ...] [--dry-run]`, with `--backend` required.
  - `install(folders, *, backend: str, states_files=(), runner=None, dry_run: bool = False)` dispatches to:
    - `install_conda(folders, runner=_run, dry_run=False) -> list[list[str]]`
    - `install_pixi(folders, states_files=(), runner=None, dry_run=False, workspace=None) -> dict`
  - `record(configs, *, backend: str, runner=None) -> list[Path]` returns every states file (sorted). For conda, after it wrote at least one file, it runs `conda env config vars set --prefix sys.prefix HELAO_STATION_PREFIXES=<files joined by os.pathsep>`.
  - `_run(cmd: list[str], env: dict | None = None) -> None`

- [ ] **Step 1: Point the existing pixi tests at the new names**

In `helao/core/tests/test_helao_env.py`:

```bash
cd $WT
sed -i 's/he\.main(\["/he.main(["--backend", "pixi", "/' helao/core/tests/test_helao_env.py
sed -i 's/\bhe\.install(/he.install_pixi(/' helao/core/tests/test_helao_env.py
grep -n 'he\.record(' helao/core/tests/test_helao_env.py
```
For every `he.record(...)` call that grep lists, add `backend="pixi"` as the last argument, for example `he.record([cfg])` becomes `he.record([cfg], backend="pixi")`. Leave the `monkeypatch.setattr(he, "install", ...)` / `(he, "record", ...)` stubs as they are: they take `**k` and `main` passes the backend as a keyword.

- [ ] **Step 2: Add the conda and backend tests**

Append to `helao/core/tests/test_helao_env.py` (`_env` and `_pip_folder` are the file's existing helpers):

```python
# --- conda backend (restored from unstable, spec 2026-12-07) ---------------


def test_merge_unions_channels_deps_and_pip(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    _env(a, "channels: [conda-forge]\ndependencies: [pyserial, {pip: [x==1]}]\n")
    _env(
        b,
        "channels: [conda-forge, other]\ndependencies: [pyserial, pyvisa=1.13, {pip: [x==2]}]\n",
    )
    env = he.merge_environment({a, b})
    assert env is not None
    assert env["channels"] == ["conda-forge", "other"]
    assert env["dependencies"][:2] == ["pyserial", "pyvisa=1.13"]
    assert env["dependencies"][-1] == {"pip": ["x==1", "x==2"]}


def test_merge_none_when_no_env_files(tmp_path):
    assert he.merge_environment({tmp_path}) is None


def test_platform_file_merged_only_for_matching_platform(tmp_path, monkeypatch):
    a = tmp_path / "a"
    _env(a, "dependencies: [base]\n")
    (a / "environment_win-64.yml").write_text("dependencies: [winonly]\n", "utf-8")
    (a / "environment_linux-64.yml").write_text("dependencies: [linonly]\n", "utf-8")
    monkeypatch.setattr(he, "platform_tag", lambda: "win-64")
    assert he.merge_environment({a})["dependencies"] == ["base", "winonly"]
    monkeypatch.setattr(he, "platform_tag", lambda: "linux-64")
    assert he.merge_environment({a})["dependencies"] == ["base", "linonly"]


def test_install_conda_runs_conda_once_then_uv_per_folder(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    _env(a, "dependencies: [pyserial]\n")
    b.mkdir()
    (b / "requirements.txt").write_text("nidaqmx\n", encoding="utf-8")
    cmds = []
    he.install_conda({a, b}, runner=lambda c, e=None: cmds.append(c))
    assert [c[1:3] for c in cmds] == [["env", "update"], ["pip", "install"]]
    assert cmds[0][cmds[0].index("--prefix") + 1] == sys.prefix
    assert cmds[1][-1] == str(b / "requirements.txt")


def test_install_conda_removes_tmp_dir_and_dry_run_prints_plus_form(
    tmp_path, capsys
):
    a = tmp_path / "a"
    _env(a, "dependencies: [pyserial]\n")
    seen = []
    he.install_conda({a}, runner=lambda cmd, env=None: seen.append(Path(cmd[-1]).parent))
    assert not seen[0].exists()
    he.install_conda({a}, dry_run=True)
    assert capsys.readouterr().out.startswith("+ ")


def test_pip_env_reaches_only_its_folder_and_expands(tmp_path, monkeypatch):
    monkeypatch.setattr(he, "platform_tag", lambda: "linux-64")
    monkeypatch.setenv("PATH", "/orig")
    monkeypatch.setenv("FC_LD", "keepme")
    monkeypatch.delenv("CC", raising=False)
    a = _pip_folder(tmp_path, "a", 'CC: gcc\nFC_LD: ""\nPATH: "{prefix}/bin;{PATH}"\n')
    b = _pip_folder(tmp_path, "b", None)
    _env(tmp_path / "c", "dependencies: [pyserial]\n")
    calls = []
    he.install_conda(
        {a, b, tmp_path / "c"}, runner=lambda c, e=None: calls.append((c, e))
    )
    by_dir = {
        Path(c[-1]).parent.name if c[1] == "pip" else "conda": e for c, e in calls
    }
    assert by_dir["conda"] is None and by_dir["b"] is None
    env = by_dir["a"]
    assert env["CC"] == "gcc"
    assert "FC_LD" not in env
    assert env["PATH"] == f"{sys.prefix}/bin;/orig"
    assert "CC" not in os.environ and os.environ["FC_LD"] == "keepme"


def test_install_conda_dry_run_shows_templates_and_conda_deps(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(he, "platform_tag", lambda: "linux-64")
    a = _pip_folder(tmp_path, "a", "CC: gcc\nPATH: '{prefix}\\Library;{PATH}'\n")
    _env(a, "dependencies: [pyserial]\n")
    he.install_conda({a}, dry_run=True)
    out = capsys.readouterr().out
    assert "CC=gcc" in out and "PATH={prefix}\\Library;{PATH}" in out
    assert "['pyserial']" in out


def test_gpsim_folder_conda_env_brings_pytorch_and_gpytorch():
    cfg = he.resolve_config("test/demo1")
    env = he.merge_environment(he.server_folders(cfg))
    assert env is not None
    assert {"pytorch-cpu", "gpytorch"} <= set(env["dependencies"])


def test_install_dispatches_on_backend(monkeypatch):
    seen = []
    monkeypatch.setattr(he, "install_conda", lambda f, **k: seen.append("conda"))
    monkeypatch.setattr(he, "install_pixi", lambda f, **k: seen.append("pixi"))
    he.install(set(), backend="conda")
    he.install(set(), backend="pixi", states_files=[Path("s")])
    assert seen == ["conda", "pixi"]


def _two_cfgs(tmp_path):
    root = tmp_path / "rel_root"
    cfgs = []
    for n in ("c1", "c2"):
        c = tmp_path / f"{n}.yml"
        c.write_text(f"root: {root}\nservers: {{}}\n", encoding="utf-8")
        cfgs.append(c)
    return root, cfgs


def test_record_conda_sets_the_env_var_to_every_states_file(tmp_path, monkeypatch):
    root, (cfg1, cfg2) = _two_cfgs(tmp_path)
    other = tmp_path / "other_states.json"
    other.write_text("[]", encoding="utf-8")
    monkeypatch.setenv(he.ENV_VAR, str(other))
    calls = []
    he.record([cfg1], backend="conda", runner=calls.append)
    files = he.record([cfg2], backend="conda", runner=calls.append)
    mine = root / "STATES" / he.STATES_FILE
    data = json.loads(mine.read_text(encoding="utf-8"))
    assert data == sorted([str(cfg1.resolve()), str(cfg2.resolve())])
    assert files == sorted([other, mine])
    assert calls[-1][:4] == [he._conda(), "env", "config", "vars"]
    assert calls[-1][-1] == f"{he.ENV_VAR}=" + os.pathsep.join(
        sorted([str(other), str(mine)])
    )


def test_record_pixi_runs_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv(he.ENV_VAR, raising=False)
    _, (cfg1, _) = _two_cfgs(tmp_path)
    calls = []
    he.record([cfg1], backend="pixi", runner=calls.append)
    assert calls == []


def test_record_conda_without_root_runs_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv(he.ENV_VAR, raising=False)
    cfg = tmp_path / "c.yml"
    cfg.write_text("servers: {}\n", encoding="utf-8")
    calls = []
    assert he.record([cfg], backend="conda", runner=calls.append) == []
    assert calls == []


def test_main_requires_backend(capsys):
    with pytest.raises(SystemExit) as exc:
        he.main(["setup"])
    assert exc.value.code == 2
    assert "--backend" in capsys.readouterr().err


def test_main_rejects_a_leaked_pixi_flag():
    with pytest.raises(SystemExit):
        he.main(["--backend", "conda", "setup", "--pixi"])


def test_main_passes_the_backend_to_install_and_record(monkeypatch, tmp_path):
    cfg = tmp_path / "c.yml"
    cfg.write_text("root: x\nservers: {}\n", encoding="utf-8")
    seen = []
    monkeypatch.setattr(he, "hte_state", lambda *a, **k: "repo")
    monkeypatch.setattr(he, "ensure_hte", lambda **k: "pulled")
    monkeypatch.setattr(he, "config_hte_use", lambda c: "none")
    monkeypatch.setattr(he, "resolve_config", lambda arg, *a, **k: cfg)
    monkeypatch.setattr(he, "server_folders", lambda c: set())
    monkeypatch.setattr(he, "states_paths", lambda c: [])
    monkeypatch.setattr(
        he, "install", lambda folders, **k: seen.append(("install", k["backend"]))
    )
    monkeypatch.setattr(
        he, "record", lambda configs, **k: seen.append(("record", k["backend"]))
    )
    assert he.main(["--backend", "conda", "setup", "x"]) == 0
    assert seen == [("install", "conda"), ("record", "conda")]


def test_main_conda_messages_name_the_conda_base(monkeypatch, capsys):
    monkeypatch.delenv(he.ENV_VAR, raising=False)
    monkeypatch.setattr(he, "hte_state", lambda *a, **k: "repo")
    monkeypatch.setattr(he, "ensure_hte", lambda **k: "pulled")
    monkeypatch.setattr(he, "install", lambda folders, **k: None)
    assert he.main(["--backend", "conda", "setup"]) == 0
    out = capsys.readouterr().out
    assert f"helao_dev_{he.platform_tag()}.yml" in out and "pixi.toml" not in out
    assert he.main(["--backend", "conda", "update"]) == 0
    out = capsys.readouterr().out
    assert "setup_env" in out and "moving from conda" not in out
```

- [ ] **Step 3: Run the file; the new tests and the renamed calls must fail**

Run: `cd $WT && PYTHONPATH=$WT $PY -m pytest helao/core/tests/test_helao_env.py -q 2>&1 | tail -15`
Expected: failures with `AttributeError: module 'helao_env' has no attribute 'install_pixi'` / `'merge_environment'` / `'install_conda'`, and `unrecognized arguments: --backend` for the `main` calls.

- [ ] **Step 4: Implement in `helao_env.py`**

1. Replace the module docstring with:

```python
"""Install the packages a station's servers need, from its config prefixes.

    python helao_env.py setup  --backend {conda,pixi} <prefix|deployment/prefix|path> ...
    python helao_env.py update --backend {conda,pixi} [<prefix> ...]

Called by setup_env/update_env inside the base env, which names the backend.
conda (the default env `helao`): one merged `conda env update` from the
server folders' environment*.yml, then `uv pip install` per folder
requirements.txt. pixi (opt-in, `setup_env --pixi`): the host workspace
<repo>/.helao-env/pixi.toml is composed from the tracked base pixi.toml plus
the same env files (pixi_compose.py), its lock is seeded from the tracked
pixi.lock, and `pixi install` applies it. A prefix resolves against every
helao/deploy/*/configs/; one found in several deployments is asked about on a
terminal and is an error without one. Resolved config paths are recorded in
<root>/STATES/setup_env_prefixes.json per config root; the env var
HELAO_STATION_PREFIXES lists those files (conda: set in the env's config
vars; pixi: set by the workspace's activation), so a later update with no
arguments reinstalls the same set.
"""
```

2. Add `import tempfile` to the imports (alphabetical, after `sys`).

3. Replace `_run`:

```python
def _run(cmd: list[str], env: dict | None = None) -> None:
    print("+ " + " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, env=env)
```

4. After `platform_tag()`, add (verbatim from `origin/unstable:helao_env.py`):

```python
def merge_environment(folders) -> dict | None:
    """One conda env spec from every folder's environment.yml, then
    environment_<platform>.yml (union, order kept)."""
    channels: list[str] = []
    deps: list[str] = []
    pip: list[str] = []
    for folder in sorted(folders):
        for name in ("environment.yml", f"environment_{platform_tag()}.yml"):
            f = Path(folder) / name
            if not f.is_file():
                continue
            data = _yaml().load(f.read_text(encoding="utf-8")) or {}
            channels += [c for c in data.get("channels", []) if c not in channels]
            for d in data.get("dependencies", []):
                if isinstance(d, dict):
                    pip += [p for p in d.get("pip", []) if p not in pip]
                elif d not in deps:
                    deps.append(d)
    if not deps and not pip:
        return None
    return {
        "channels": channels or ["conda-forge"],
        "dependencies": deps + ([{"pip": pip}] if pip else []),
    }


def _conda() -> str:
    return os.environ.get("CONDA_EXE", "conda")
```

5. After `pip_env_overrides`, add (verbatim from `unstable`):

```python
def _child_env(over: dict[str, str]) -> dict[str, str] | None:
    """os.environ plus expanded overrides; an empty value unsets the variable."""
    if not over:
        return None
    subs = {"{prefix}": sys.prefix, "{PATH}": os.environ.get("PATH", "")}
    env = dict(os.environ)
    for k, v in over.items():
        for a, b in subs.items():
            v = v.replace(a, b)
        env[k] = v
    for k, v in over.items():
        if v == "":
            env.pop(k, None)
    return env
```

6. Rename `def install(` to `def install_pixi(` (body unchanged). Directly above it add:

```python
def install(
    folders, *, backend: str, states_files=(), runner=None, dry_run: bool = False
):
    """Install the folders' packages into the running env with ``backend``."""
    if backend == "conda":
        return install_conda(folders, runner=runner or _run, dry_run=dry_run)
    return install_pixi(
        folders, states_files=states_files, runner=runner, dry_run=dry_run
    )


def install_conda(folders, runner=_run, dry_run: bool = False) -> list[list[str]]:
    """Conda first (one merged update), then uv per folder requirements.txt.

    A folder's pip_env_<platform>.yml overrides reach only that folder's uv
    command; the runner is called ``runner(cmd, env)`` (env None = inherit).
    """
    cmds: list[list[str]] = []
    overs: list[dict] = []
    env = merge_environment(folders)
    tmpdir = Path(tempfile.mkdtemp())
    try:
        if env is not None:
            tmp = tmpdir / "station_env.yml"
            with open(tmp, "w", encoding="utf-8") as fh:
                _yaml().dump(env, fh)
            cmds.append(
                [
                    _conda(),
                    "env",
                    "update",
                    "--solver=rattler",
                    "--prefix",
                    sys.prefix,
                    "-f",
                    str(tmp),
                ]
            )
            overs.append({})
        for folder in sorted(folders):
            req = Path(folder) / "requirements.txt"
            over = pip_env_overrides(folder)  # also warns on a stray pip_env file
            if req.is_file():
                cmds.append(
                    ["uv", "pip", "install", "--python", sys.executable, "-r", str(req)]
                )
                overs.append(over)
        for cmd, over in zip(cmds, overs):
            if dry_run:
                note = "".join(f"  [env {k}={v}]" for k, v in over.items())
                print("+ " + " ".join(cmd) + note, flush=True)
                if cmd is cmds[0] and env is not None:
                    print(f"  conda dependencies: {env['dependencies']}", flush=True)
            else:
                runner(cmd, _child_env(over))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return cmds
```

7. In `install_pixi`, the line `runner([_pixi(), "install", "--manifest-path", str(target)])` stays; `_run` now takes an optional `env`, so the default runner still works.

8. Replace `record`:

```python
def record(configs, *, backend: str, runner=None) -> list[Path]:
    """Add ``configs`` to <root>/STATES/setup_env_prefixes.json; return every
    states file (those already in HELAO_STATION_PREFIXES plus those written).

    conda keeps the pointer in the env's config vars, so it is set here;
    pixi's comes from the composed workspace's activation.
    """
    from helao.helpers.config_loader import read_config

    files = set(_states_files(os.environ))
    wrote = False
    for cfg in configs:
        root = read_config(str(cfg)).get("root")
        if not root:
            _warn(f"{cfg} has no root:, so its prefix is not recorded")
            continue
        states = (REPO_ROOT / root).resolve() / "STATES" / STATES_FILE
        _write_states(states, cfg)
        files.add(states)
        wrote = True
    out = sorted(files)
    if backend == "conda" and wrote:
        (runner or _run)(
            [
                _conda(),
                "env",
                "config",
                "vars",
                "set",
                "--prefix",
                sys.prefix,
                f"{ENV_VAR}={os.pathsep.join(map(str, out))}",
            ]
        )
    return out
```

9. In `main`:
   - After `p.add_argument("mode", ...)` add
     `p.add_argument("--backend", choices=["conda", "pixi"], required=True)`.
   - Replace the "no configs" block with:

```python
        if not configs:
            base = (
                "pixi.toml"
                if a.backend == "pixi"
                else f"helao_dev_{platform_tag()}.yml + requirements.txt"
            )
            if a.mode == "setup":
                print(
                    f"no config prefix given: base env only ({base}). Add "
                    "config prefixes to setup_env to also install a station's "
                    "server packages."
                )
            elif a.backend == "pixi":
                print(
                    "no station configs given or recorded: base env only. A "
                    "host moving from conda must run setup_env --pixi <config prefix> "
                    "... once; the record is <root>/STATES/setup_env_prefixes.json, only its "
                    "HELAO_STATION_PREFIXES pointer lived in the conda env."
                )
            else:
                print(
                    f"no station configs given or recorded: base env only ({base}). "
                    "Run setup_env <config prefix> ... to add a station."
                )
```

   - Replace `install(folders, states_files=states, dry_run=a.dry_run)` with
     `install(folders, backend=a.backend, states_files=states, dry_run=a.dry_run)`.
   - Replace `record(configs)` with `record(configs, backend=a.backend)`.

- [ ] **Step 5: Run the file**

Run: `cd $WT && PYTHONPATH=$WT $PY -m pytest helao/core/tests/test_helao_env.py helao/core/tests/test_pixi_compose.py -q 2>&1 | tail -3`
Expected: all pass. If `test_main_update_without_records_tells_a_migrating_host_to_pass_prefixes` fails on its expected text, update that assertion to the new pixi message (`setup_env --pixi <config prefix>`) and nothing else.

- [ ] **Step 6: Commit**

```bash
$PY -m black helao_env.py helao/core/tests/test_helao_env.py
git -C $WT add helao_env.py helao/core/tests/test_helao_env.py
git -C $WT commit -m "feat(env): helao_env.py serves both backends via --backend

install() dispatches to install_conda (unstable's conda env update + uv per
folder) or install_pixi (compose + pixi install). record() writes the states
files for both; conda also sets HELAO_STATION_PREFIXES in the env's config
vars. --backend is required so the module never guesses."
```

---

### Task 4: bash entry points (`setup_env.sh`, `activate_helao.sh`)

**Files:**
- Modify: `setup_env.sh` (full rewrite below), `activate_helao.sh` (drop warning line)
- Unchanged: `update_env.sh` (`HELAO_ENV_MODE=update exec bash .../setup_env.sh "$@"`)
- Test: `helao/core/tests/test_env_wrappers.py`

**Interfaces:**
- Consumes: Task 3's CLI `helao_env.py {setup,update} --backend {conda,pixi} ...`.
- Produces: `setup_env.sh [--pixi] [prefix ...]` and `update_env.sh [prefix ...]` with the behaviour in the spec's table.

- [ ] **Step 1: Update the existing wrapper tests**

In `helao/core/tests/test_env_wrappers.py`:

1. In the `repo` fixture, after the `launch.py` stub, add a fake `helao_env.py`. It logs to `$CONDA_LOG` when that is set; pixi stubs never run it.

```python
    (r / "helao_env.py").write_text(
        "import os, sys\n"
        "log = os.environ.get('CONDA_LOG')\n"
        "if log:\n"
        "    open(log, 'a').write('helao_env ' + ' '.join(sys.argv[1:]) + '\\n')\n"
        "sys.exit(int(os.environ.get('HE_RC', '0')))\n",
        encoding="utf-8",
    )
```

2. `test_helao_sh_falls_back_to_conda_with_a_warning`: rename it to `test_helao_sh_falls_back_to_conda_quietly` and change `assert "still on conda" in r.stderr` to `assert "still on conda" not in r.stderr`.
3. `test_toml_without_lock_is_not_a_workspace`: change `assert "still on conda" in r.stderr` to `assert "still on conda" not in r.stderr`.
4. Delete `test_update_env_refuses_without_a_workspace` (Step 2 replaces it).
5. Add `"--pixi"` as the first argument after the script path in every `setup_env.sh` call in: `test_setup_env_copies_base_once_then_runs_helao_env_in_the_env`, `test_setup_env_stops_when_helao_env_fails`, `test_failed_first_run_removes_the_new_manifest`, `test_workspace_without_lock_is_reseeded`, `test_pixi_path_reaches_the_child`, `test_setup_uses_pixi_in_home_bin`, `test_failed_pixi_install_stops_before_the_workspace`. Example: `[str(repo / "setup_env.sh"), "demo1"]` becomes `[str(repo / "setup_env.sh"), "--pixi", "demo1"]`.
6. In `test_setup_env_copies_base_once_then_runs_helao_env_in_the_env`, change `f"{run} setup demo1"` to `f"{run} setup --backend pixi demo1"` and `f"{run} update"` to `f"{run} update --backend pixi"`.

- [ ] **Step 2: Add the new wrapper tests**

Append to `helao/core/tests/test_env_wrappers.py`:

```python
# --- conda default, pixi opt-in (spec 2026-12-07) ----------------------------

CONDA_PREFIX = "/x/miniforge3/envs/helao"


def _conda_install(tmp_path, has_env=True, set_exe=True):
    """Stub miniforge: conda.sh defines a logging conda(); a bin dir holds uv
    and python. Returns (log, env)."""
    log = tmp_path / "conda.log"
    root = tmp_path / "mf"
    prof = root / "etc" / "profile.d"
    prof.mkdir(parents=True)
    listing = "helao   /x/miniforge3/envs/helao" if has_env else "base   /x/miniforge3"
    (prof / "conda.sh").write_text(
        "conda() {\n"
        f'  echo "conda $*" >> "{log}"\n'
        '  case "$1 $2" in\n'
        f'    "env list") echo "{listing}";;\n'
        f'    "activate helao") export CONDA_DEFAULT_ENV=helao CONDA_PREFIX={CONDA_PREFIX};;\n'
        "  esac\n"
        "  return 0\n"
        "}\n",
        encoding="utf-8",
    )
    bindir = tmp_path / "cbin"
    _exe(bindir / "uv", f'echo "uv $*" >> "{log}"\n')
    os.symlink(sys.executable, bindir / "python")
    _exe(root / "bin" / "conda", "exit 0\n")
    path_dirs = [bindir] if set_exe else [bindir, root / "bin"]
    env = _env(tmp_path, path_dirs)
    if set_exe:
        env["CONDA_EXE"] = str(root / "bin" / "conda")
    env["CONDA_LOG"] = str(log)
    return log, env


def test_setup_env_defaults_to_conda(repo, tmp_path):
    log, env = _conda_install(tmp_path)
    r = _run([str(repo / "setup_env.sh"), "demo1"], env, repo)
    assert r.returncode == 0, r.stderr
    assert log.read_text().splitlines() == [
        "conda env list",
        "conda activate helao",
        f"uv pip install --python {CONDA_PREFIX}/bin/python -r {repo / 'requirements.txt'}",
        "helao_env setup --backend conda demo1",
        f"conda env config vars set PYTHONPATH={repo}",
        f"conda env config vars set HELAOLAUNCH={repo / 'helao.sh'}",
        "conda deactivate",
    ]
    assert not (repo / ".helao-env").exists()
    assert "'helao' environment setup is complete" in r.stdout


def test_setup_env_creates_a_missing_conda_env(repo, tmp_path):
    log, env = _conda_install(tmp_path, has_env=False)
    r = _run([str(repo / "setup_env.sh")], env, repo)
    assert r.returncode == 0, r.stderr
    lines = log.read_text().splitlines()
    assert lines[1] == (
        f"conda env create --solver=rattler -f {repo / 'helao_dev_linux-64.yml'} -n helao"
    )
    assert "helao_env setup --backend conda" in lines


def test_update_env_without_a_workspace_updates_conda(repo, tmp_path):
    log, env = _conda_install(tmp_path)
    r = _run([str(repo / "update_env.sh")], env, repo)
    assert r.returncode == 0, r.stderr
    lines = log.read_text().splitlines()
    assert lines[1] == (
        f"conda env update --solver=rattler -n helao -f {repo / 'helao_dev_linux-64.yml'}"
    )
    assert "helao_env update --backend conda" in lines
    assert "'helao' environment update is complete" in r.stdout


def test_update_env_with_a_workspace_uses_pixi_even_with_conda(repo, tmp_path):
    _workspace(repo)
    clog, env = _conda_install(tmp_path)
    plog = tmp_path / "pixi.log"
    bindir = tmp_path / "bin"
    _stub_pixi_run(bindir, plog)
    env["PATH"] = f"{bindir}:{env['PATH']}"
    r = _run([str(repo / "update_env.sh")], env, repo)
    assert r.returncode == 0, r.stderr
    assert plog.read_text().splitlines()[0].endswith("helao_env.py update --backend pixi")
    assert not clog.exists()


@pytest.mark.parametrize(
    "args", [["--pixi", "a", "b"], ["a", "--pixi", "b"], ["a", "b", "--pixi"]]
)
def test_pixi_flag_anywhere_selects_pixi_and_is_stripped(repo, tmp_path, args):
    log = tmp_path / "pixi.log"
    bindir = tmp_path / "bin"
    _stub_pixi_run(bindir, log)
    r = _run([str(repo / "setup_env.sh"), *args], _env(tmp_path, [bindir]), repo)
    assert r.returncode == 0, r.stderr
    assert log.read_text().splitlines()[0].endswith(
        "helao_env.py setup --backend pixi a b"
    )


def test_setup_without_pixi_refuses_on_a_pixi_host(repo, tmp_path):
    _workspace(repo)
    log, env = _conda_install(tmp_path)
    r = _run([str(repo / "setup_env.sh"), "demo1"], env, repo)
    assert r.returncode == 1
    assert (
        "this host uses pixi (.helao-env); run setup_env --pixi <prefixes>, "
        "or delete .helao-env to return to conda"
    ) in r.stderr
    assert not log.exists()


def test_toml_without_lock_counts_as_conda_for_setup(repo, tmp_path):
    _workspace(repo, lock=False)
    log, env = _conda_install(tmp_path)
    r = _run([str(repo / "setup_env.sh"), "demo1"], env, repo)
    assert r.returncode == 0, r.stderr
    assert "helao_env setup --backend conda demo1" in log.read_text().splitlines()


def test_update_with_pixi_flag_fails(repo, tmp_path):
    log, env = _conda_install(tmp_path)
    r = _run([str(repo / "update_env.sh"), "--pixi"], env, repo)
    assert r.returncode == 1
    assert (
        "--pixi is a setup_env option; run setup_env --pixi <prefixes> "
        "to move this host to pixi"
    ) in r.stderr
    assert not log.exists()


def test_conda_setup_stops_when_helao_env_fails(repo, tmp_path):
    log, env = _conda_install(tmp_path)
    env["HE_RC"] = "2"
    r = _run([str(repo / "setup_env.sh"), "x"], env, repo)
    assert r.returncode != 0
    assert not any("config vars set" in l for l in log.read_text().splitlines())
    assert "complete" not in r.stdout


def test_conda_setup_without_conda_names_both_ways_out(repo, tmp_path):
    r = _run([str(repo / "setup_env.sh")], _env(tmp_path, []), repo)
    assert r.returncode == 1
    assert (
        "ERROR: conda not found; install miniforge, or run setup_env --pixi <prefixes>"
        in r.stderr
    )


def test_conda_found_on_path_without_conda_exe(repo, tmp_path):
    log, env = _conda_install(tmp_path, set_exe=False)
    r = _run([str(repo / "setup_env.sh"), "demo1"], env, repo)
    assert r.returncode == 0, r.stderr
    assert "helao_env setup --backend conda demo1" in log.read_text().splitlines()
```

- [ ] **Step 3: Run the wrapper tests; the new ones must fail**

Run: `cd $WT && PYTHONPATH=$WT $PY -m pytest helao/core/tests/test_env_wrappers.py -q 2>&1 | tail -20`
Expected: the new conda tests and the `--pixi`-edited tests fail (the current script ignores `--pixi` and has no conda path); the two "still on conda" tests fail.

- [ ] **Step 4: Rewrite `setup_env.sh`**

Replace the whole file with:

```bash
#!/usr/bin/env bash
# Create or update the helao environment, then install the packages of the
# given station config prefixes. Conda (env `helao`) is the default; --pixi
# selects a per-host pixi workspace in .helao-env/. update_env.sh runs this
# with HELAO_ENV_MODE=update, which takes the backend from the host: pixi when
# .helao-env/pixi.toml and pixi.lock exist (the rule activate_helao.sh uses),
# else conda. Spec: docs/superpowers/specs/2026-12-07-conda-default-pixi-optional-design.md
HA_DIR=$(dirname "$(readlink -f "$0")")
MODE=${HELAO_ENV_MODE:-setup}
WS="$HA_DIR/.helao-env"
USE_PIXI=0
ARGS=()
for a in "$@"; do
    if [ "$a" = --pixi ]; then USE_PIXI=1; else ARGS+=("$a"); fi
done
HAVE_WS=0
[ -f "$WS/pixi.toml" ] && [ -f "$WS/pixi.lock" ] && HAVE_WS=1
if [ "$MODE" = update ]; then
    if [ "$USE_PIXI" = 1 ]; then
        echo "--pixi is a setup_env option; run setup_env --pixi <prefixes> to move this host to pixi" >&2
        exit 1
    fi
    USE_PIXI=$HAVE_WS
elif [ "$USE_PIXI" = 0 ] && [ "$HAVE_WS" = 1 ]; then
    echo "this host uses pixi (.helao-env); run setup_env --pixi <prefixes>, or delete .helao-env to return to conda" >&2
    exit 1
fi

if [ "$USE_PIXI" = 1 ]; then
    PIXI=$(command -v pixi || true)
    [ -z "$PIXI" ] && [ -x "$HOME/.pixi/bin/pixi" ] && PIXI="$HOME/.pixi/bin/pixi"
    if [ -z "$PIXI" ]; then
        echo "pixi not found; installing it to ~/.pixi ..."
        curl -fsSL https://pixi.sh/install.sh | bash || exit 1
        PIXI="$HOME/.pixi/bin/pixi"
        [ -x "$PIXI" ] || { echo "ERROR: pixi install failed; install pixi from https://pixi.sh and rerun setup_env.sh" >&2; exit 1; }
    fi
    CREATED=0
    if [ "$HAVE_WS" = 0 ]; then
        mkdir -p "$WS" || exit 1
        CREATED=1
        cp "$HA_DIR/pixi.lock" "$WS/" || exit 1
        cp "$HA_DIR/pixi.toml" "$WS/" || exit 1
    fi
    # Run helao_env.py in the env. pixi installs it from the lock on first use, and
    # the env's location is pixi's business (detached-environments may move it).
    PIXI="$PIXI" "$PIXI" run --frozen --manifest-path "$WS/pixi.toml" \
        python "$HA_DIR/helao_env.py" "$MODE" --backend pixi "${ARGS[@]}"
    rc=$?
    if [ "$rc" -ne 0 ]; then
        if [ "$CREATED" = 1 ]; then
            rm -f "$WS/pixi.toml" "$WS/pixi.lock" "$WS/.seed"
            echo "setup failed; removed the new .helao-env manifest so helao.sh keeps using the previous environment"
        fi
        exit $rc
    fi
else
    CONDA_EXE=${CONDA_EXE:-$(command -v conda || true)}
    if [ -z "$CONDA_EXE" ]; then
        echo "ERROR: conda not found; install miniforge, or run setup_env --pixi <prefixes>" >&2
        exit 1
    fi
    CONDA_DIR=$(dirname "$(dirname "$CONDA_EXE")")
    source "$CONDA_DIR/etc/profile.d/conda.sh" || exit 1
    YML="$HA_DIR/helao_dev_linux-64.yml"
    if ! conda env list | grep -q "^helao.*envs/helao$"; then
        echo "'helao' conda environment was not found, creating it now..."
        conda env create --solver=rattler -f "$YML" -n helao || exit 1
    elif [ "$MODE" = update ]; then
        conda env update --solver=rattler -n helao -f "$YML" || exit 1
    fi
    conda activate helao
    if [ "$CONDA_DEFAULT_ENV" != "helao" ] || [[ "$CONDA_PREFIX" != */envs/helao ]]; then
        echo "ERROR: expected conda env 'helao', got '$CONDA_DEFAULT_ENV' ($CONDA_PREFIX)" >&2
        exit 1
    fi
    uv pip install --python "$CONDA_PREFIX/bin/python" -r "$HA_DIR/requirements.txt" || exit 1
    PYTHONPATH="$HA_DIR" python "$HA_DIR/helao_env.py" "$MODE" --backend conda "${ARGS[@]}" || exit 1
    echo "setting PYTHONPATH in 'helao' conda environment vars"
    conda env config vars set PYTHONPATH="$HA_DIR" > /dev/null
    conda env config vars set HELAOLAUNCH="$HA_DIR/helao.sh" > /dev/null
    conda deactivate
fi
chmod +x "$HA_DIR/helao.sh"
echo ""
echo "'helao' environment $MODE is complete"
```

Note: the conda stub's log sees `conda env config vars set PYTHONPATH=<path>` because the shell strips the quotes before the function runs; the `> /dev/null` does not hide the stub's log, because the stub writes to the log file, not to stdout.

- [ ] **Step 5: Drop the conda warning from `activate_helao.sh`**

Delete this line:

```bash
    echo "WARNING: helao is still on conda; run setup_env.sh to move to pixi" >&2
```

and change the header comment's last two lines to:

```bash
# Returns 0 when activated, 1 otherwise. Uses the pixi workspace
# <repo>/.helao-env when its pixi.toml and pixi.lock exist (opt-in via
# setup_env --pixi), else the conda env named helao (the default).
```

- [ ] **Step 6: Run the wrapper tests**

Run: `cd $WT && PYTHONPATH=$WT $PY -m pytest helao/core/tests/test_env_wrappers.py -q 2>&1 | tail -3`
Expected: all pass.

- [ ] **Step 7: Commit**

```bash
$PY -m black helao/core/tests/test_env_wrappers.py
git -C $WT add setup_env.sh activate_helao.sh helao/core/tests/test_env_wrappers.py
git -C $WT commit -m "feat(env): conda is the default setup_env backend; --pixi opts in

setup_env.sh takes --pixi at any position. Without it, a host that already
has a pixi workspace is refused rather than silently set up on an env the
wrappers would not activate. update_env takes the backend from the host
(.helao-env/pixi.toml + pixi.lock) and rejects --pixi. conda is also found on
PATH when CONDA_EXE is unset. activate_helao.sh no longer calls conda a
transition state."
```

---

### Task 5: Windows entry points (`setup_env.bat`, `activate_helao.bat`)

**Files:**
- Modify: `setup_env.bat` (full rewrite below), `activate_helao.bat` (drop the warning line, update the comment)
- Unchanged: `update_env.bat`
- Create: `helao/core/tests/test_env_bat_text.py`

**Interfaces:**
- Consumes: Task 3's CLI.
- Produces: `setup_env.bat [--pixi] [prefix ...]` and `update_env.bat [prefix ...]`, which behave like Task 4's bash scripts.

- [ ] **Step 1: Write the static test**

Create `helao/core/tests/test_env_bat_text.py`:

```python
"""Text checks on the cmd scripts; nothing runs cmd on Linux. Behaviour is
checked by hand on a Windows host (plan Task 5, Step 5)."""

from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def _text(name):
    return (REPO / name).read_text(encoding="utf-8")


def test_setup_env_bat_parses_pixi_and_names_both_backends():
    t = _text("setup_env.bat")
    assert 'if /i "%~1"=="--pixi"' in t
    assert "--backend conda %ARGS%" in t and "--backend pixi %ARGS%" in t
    assert "%*" not in t  # every pass-through goes via the filtered ARGS


def test_setup_env_bat_messages_match_the_bash_ones():
    t = _text("setup_env.bat")
    assert (
        "this host uses pixi ^(.helao-env^); run setup_env --pixi ^<prefixes^>, "
        "or delete .helao-env to return to conda"
    ) in t
    assert (
        "--pixi is a setup_env option; run setup_env --pixi ^<prefixes^> "
        "to move this host to pixi"
    ) in t
    assert (
        "ERROR: conda not found; install miniforge, or run setup_env --pixi ^<prefixes^>"
        in t
    )


def test_activate_bat_has_no_move_to_pixi_warning():
    assert "still on conda" not in _text("activate_helao.bat")
```

- [ ] **Step 2: Run it; it must fail**

Run: `cd $WT && PYTHONPATH=$WT $PY -m pytest helao/core/tests/test_env_bat_text.py -q`
Expected: 3 failures.

- [ ] **Step 3: Rewrite `setup_env.bat`**

Replace the whole file with (CRLF line endings are not required; the current file uses LF):

```bat
@echo off
rem Create or update the helao environment, then install the packages of the
rem given station config prefixes. Conda (env helao) is the default; --pixi
rem selects a per-host pixi workspace in .helao-env\. update_env.bat runs this
rem with HELAO_ENV_MODE=update, which takes the backend from the host: pixi
rem when .helao-env\pixi.toml and pixi.lock exist, else conda.
setlocal
set "HA_DIR=%~dp0"
if "%HA_DIR:~-1%"=="\" set "HA_DIR=%HA_DIR:~0,-1%"
if not defined HELAO_ENV_MODE set HELAO_ENV_MODE=setup
set "WS=%HA_DIR%\.helao-env"
set USE_PIXI=0
set "ARGS="
:argloop
if "%~1"=="" goto :argsdone
if /i "%~1"=="--pixi" (set USE_PIXI=1) else (set "ARGS=%ARGS% %1")
shift
goto :argloop
:argsdone
set HAVE_WS=0
if exist "%WS%\pixi.toml" if exist "%WS%\pixi.lock" set HAVE_WS=1
if /i not "%HELAO_ENV_MODE%"=="update" goto :setupmode
if "%USE_PIXI%"=="1" (
    echo --pixi is a setup_env option; run setup_env --pixi ^<prefixes^> to move this host to pixi 1>&2
    exit /b 1
)
set USE_PIXI=%HAVE_WS%
goto :dispatch
:setupmode
if "%USE_PIXI%"=="0" if "%HAVE_WS%"=="1" (
    echo this host uses pixi ^(.helao-env^); run setup_env --pixi ^<prefixes^>, or delete .helao-env to return to conda 1>&2
    exit /b 1
)
:dispatch
if "%USE_PIXI%"=="1" goto :pixi

:conda
where conda >nul 2>&1
if ERRORLEVEL 1 (
    echo ERROR: conda not found; install miniforge, or run setup_env --pixi ^<prefixes^> 1>&2
    exit /b 1
)
conda env list | findstr /r /c:"^helao.*envs\\helao$" >nul
if ERRORLEVEL 1 (
    echo 'helao' conda environment was not found, creating it now...
    call conda env create --solver=rattler -f "%HA_DIR%\helao_dev_win-64.yml" -n helao || exit /b 1
) else if /i "%HELAO_ENV_MODE%"=="update" (
    call conda env update --solver=rattler -n helao -f "%HA_DIR%\helao_dev_win-64.yml" || exit /b 1
)
call conda activate helao
if /I not "%CONDA_DEFAULT_ENV%"=="helao" (
    echo ERROR: expected conda env 'helao', got '%CONDA_DEFAULT_ENV%' 1>&2
    exit /b 1
)
uv pip install --python "%CONDA_PREFIX%\python.exe" -r "%HA_DIR%\requirements.txt"
if ERRORLEVEL 1 exit /b 1
set "PYTHONPATH=%HA_DIR%"
python "%HA_DIR%\helao_env.py" %HELAO_ENV_MODE% --backend conda %ARGS%
if ERRORLEVEL 1 exit /b 1
echo setting PYTHONPATH in 'helao' conda environment vars
call conda env config vars set PYTHONPATH=%HA_DIR%
call conda env config vars set HELAOLAUNCH=%HA_DIR%\helao.bat
call conda deactivate
goto :ok

:pixi
set "PIXI="
for /f "delims=" %%P in ('where pixi 2^>nul') do if not defined PIXI set "PIXI=%%P"
if not defined PIXI if exist "%USERPROFILE%\.pixi\bin\pixi.exe" set "PIXI=%USERPROFILE%\.pixi\bin\pixi.exe"
if defined PIXI goto :havepixi
echo pixi not found; installing it to %USERPROFILE%\.pixi ...
powershell -ExecutionPolicy ByPass -c "irm -useb https://pixi.sh/install.ps1 | iex" || exit /b 1
set "PIXI=%USERPROFILE%\.pixi\bin\pixi.exe"
if not exist "%PIXI%" (echo ERROR: pixi install failed; install pixi from https://pixi.sh and rerun setup_env.bat 1>&2 & exit /b 1)
:havepixi
set CREATED=
if "%HAVE_WS%"=="1" goto :haveenv
if not exist "%WS%" mkdir "%WS%" || exit /b 1
set CREATED=1
copy /y "%HA_DIR%\pixi.lock" "%WS%\" >nul || exit /b 1
copy /y "%HA_DIR%\pixi.toml" "%WS%\" >nul || exit /b 1
:haveenv
"%PIXI%" run --frozen --manifest-path "%WS%\pixi.toml" python "%HA_DIR%\helao_env.py" %HELAO_ENV_MODE% --backend pixi %ARGS%
set RC=%ERRORLEVEL%
if "%RC%"=="0" goto :ok
if defined CREATED (
    del /q "%WS%\pixi.toml" "%WS%\pixi.lock" "%WS%\.seed" 2>nul
    echo setup failed; removed the new .helao-env manifest so helao.bat keeps using the previous environment
)
exit /b %RC%

:ok
echo.
echo 'helao' environment %HELAO_ENV_MODE% is complete
```

- [ ] **Step 4: Edit `activate_helao.bat`**

Delete the line `echo WARNING: helao is still on conda; run setup_env.bat to move to pixi 1>&2`. Replace the comment lines `rem Prefers the pixi workspace <repo>\.helao-env; falls back to a conda env` / `rem named helao while hosts move over.` with:

```bat
rem Uses the pixi workspace <repo>\.helao-env when its pixi.toml and pixi.lock
rem exist (opt-in via setup_env --pixi), else the conda env helao (the default).
```

- [ ] **Step 5: Run the static test, then a manual Windows check**

Run: `cd $WT && PYTHONPATH=$WT $PY -m pytest helao/core/tests/test_env_bat_text.py -q`
Expected: 3 pass.

Manual check, after the user approves it, on a Windows host in a scratch checkout of the local branch. Do not use a station. Copy the branch with `git bundle`; do not push. Run in cmd:
1. `setup_env.bat` with no workspace: it finds the conda env, prints `+ uv ...`, ends with `'helao' environment setup is complete`.
2. `mkdir .helao-env`, then `type nul > .helao-env\pixi.toml & type nul > .helao-env\pixi.lock`, then `setup_env.bat x`: it prints the "this host uses pixi" message, and `echo %ERRORLEVEL%` gives 1.
3. `update_env.bat --pixi`: it prints the "--pixi is a setup_env option" message and exits 1.
4. Delete `.helao-env`, then `setup_env.bat a --pixi b`: the pixi run line shows `--backend pixi  a b` (doubled spaces are fine). Stop it with Ctrl-C at the pixi install if a real pixi env is not wanted.

Record what each step printed. If anything differs, fix `setup_env.bat` before committing.

- [ ] **Step 6: Commit**

```bash
$PY -m black helao/core/tests/test_env_bat_text.py
git -C $WT add setup_env.bat activate_helao.bat helao/core/tests/test_env_bat_text.py
git -C $WT commit -m "feat(env): setup_env.bat mirrors setup_env.sh (conda default, --pixi opt-in)"
```

---

### Task 6: Docs (parent repo)

**Files:**
- Modify: `CLAUDE.md` ("Environment & common commands" section), `readme.md` (setup section and file table)

**Interfaces:**
- Consumes: Tasks 2–5 behaviour.
- Produces: docs that match it. No code depends on them.

- [ ] **Step 1: `CLAUDE.md`**

Replace the paragraph that begins `The codebase runs in one pixi environment per host`, the code block after it, and the paragraph that begins `Every wrapper (`helao.sh`/`.bat`` with:

````markdown
The codebase runs in one environment per host (Python 3.14), and `PYTHONPATH` must point at the repo root. There are two backends.

- **conda (default):** the env is named `helao` and is defined by `helao_dev_<platform>.yml`. The pip packages are in `requirements.txt`, installed with `uv` after conda. Pins are in `helao_pinned_<platform>.yml` and `requirements_pinned_<platform>.txt`, refreshed with `repin_envs.py`. `PYTHONPATH`, `HELAOLAUNCH` and `HELAO_STATION_PREFIXES` are conda env config vars.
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
bash update_env.sh [<config prefix> ...]           # backend detected from the host
```

The backend rule: a host is on pixi when `.helao-env/pixi.toml` and `.helao-env/pixi.lock` both exist, otherwise on conda. `activate_helao.sh`/`.bat` and `update_env` apply it. A plain `setup_env` on a pixi host refuses and names both ways out (`--pixi`, or delete `.helao-env`). `update_env --pixi` is an error, because changing backend is always an explicit `setup_env` run.

Every wrapper (`helao.sh`/`.bat`, `hipy.bat`, `switch.*`, `reset_unstable.bat`) activates through `activate_helao.sh`/`.bat`: `pixi shell-hook --frozen` or `conda activate helao`. `python` then runs directly, never under `pixi run` or `conda run`, so the launcher's process tree is what `helao/helpers/CLAUDE.md` assumes. `setup_env`/`update_env` run `helao_env.py` through `pixi run --frozen` on purpose (the env may be detached); only launch must avoid `pixi run`. Never hardcode `.helao-env/.pixi/envs/...`.
````

In the later paragraph on station packages, which begins `With no prefix, \`setup_env\` installs only the base env`, make two replacements:
- the base-env parenthetical becomes `(conda: root \`helao_dev_<platform>.yml\` + \`requirements.txt\`; pixi: \`pixi.toml\`)`;
- any phrase saying the conda env var points at the states files becomes `the env var \`HELAO_STATION_PREFIXES\` (a conda env config var, or set by the pixi workspace's activation) points at those file(s)`.

- [ ] **Step 2: `readme.md`**

- Line 8 (prerequisites): replace the pixi bullet with `- [miniforge](https://conda-forge.org/download/) (conda, the default backend), or [pixi](https://pixi.sh) for \`setup_env --pixi\` (setup_env installs pixi into ~/.pixi if missing). Python 3.14 either way.`
- Replace the paragraph that begins `` `setup_env` installs pixi if it is missing`` with:

```markdown
`setup_env` builds the base env, then, for each config prefix you add (`setup_env.bat <prefix> ...` / `bash setup_env.sh <prefix> ...`), installs the packages that station's servers need and records the prefixes for later `update_env` runs. With no arguments it installs only the base env.

By default the base env is the conda env `helao`, built from `helao_dev_<platform>.yml` plus `requirements.txt`. With `--pixi`, `setup_env` instead installs pixi if missing, creates the host workspace `.helao-env/` from the tracked `pixi.toml` and `pixi.lock`, composes the station packages into it, and runs `pixi install`. A host stays on pixi from then on. A plain `setup_env` there refuses; delete `.helao-env` to go back to conda.
```

- Replace the paragraph that begins `To pick up changed env files later` with:

```markdown
To pick up changed env files later, run `update_env.bat` / `bash update_env.sh`. It detects the backend: pixi if `.helao-env/pixi.toml` and `pixi.lock` exist, else conda. With no arguments it replays the recorded station prefixes. A host moving from conda to pixi runs `setup_env --pixi <prefix> ...` once.
```

- In the paragraph about `pixi.lock` pins, put `For pixi hosts: ` in front of it. Add one sentence: `Conda pins live in \`helao_pinned_<platform>.yml\` / \`requirements_pinned_<platform>.txt\` and are refreshed with \`python repin_envs.py\`.`
- In the noexec paragraph, change the global `pixi config set --global detached-environments true` to `the per-workspace \`.helao-env/.pixi/config.toml\` with \`detached-environments = true\` (a global setting would move every other pixi workspace on the host)`.
- File table:
  - `activate_helao` row: `the one activation: \`pixi shell-hook\` on \`.helao-env/\` when present, else \`conda activate helao\``.
  - `setup_env` row: `conda env \`helao\` by default, or with \`--pixi\` install pixi, create \`.helao-env/\`, compose station packages, \`pixi install\``.
  - `update_env` row: `\`setup_env\` in update mode; backend detected; replays recorded prefixes`.
  - Add the rows from `origin/unstable:readme.md` for `helao_dev_*.yml`, `helao_pinned_*.yml`, `requirements*.txt` and `repin_envs.py`. Copy them with `git -C $WT show origin/unstable:readme.md | grep -E 'helao_dev|helao_pinned|requirements|repin_envs'`.

- [ ] **Step 3: Check for leftovers**

Run: `git -C $WT grep -n -E 'still on conda|move to pixi|moving from the old conda|while hosts move' -- CLAUDE.md readme.md '*.sh' '*.bat' helao_env.py`
Expected: no hits.

- [ ] **Step 4: Commit**

```bash
git -C $WT add CLAUDE.md readme.md docs/superpowers/specs/2026-12-07-conda-default-pixi-optional-design.md docs/superpowers/plans/2026-12-07-conda-default-pixi-optional.md
git -C $WT commit -m "docs(env): conda default, pixi opt-in; spec and plan"
```

---

### Task 7: Private deployments — merge `main` into each `feat/pixi-env`

**Files (per deployment repo, in a temporary worktree):**
- Deployment-F: `CLAUDE.md` (conflict), `readme.md`, a server `README.md`
- Deployment-A: a server `README.md` (conflict), `readme.md`, a server `README.md`
- Deployment-C: `readme.md`, a server `README.md`
- hte: `servers/biologic/README.md`, `servers/tec/README.md`
- Deployment-B: `readme.md`

**Interfaces:**
- Consumes: none from parent tasks; wording follows the spec's Docs section.
- Produces: one merge commit, plus one docs commit if any wording changed, on each deployment's local `feat/pixi-env`.

These repos are nested under `/mnt/STORAGE/repos/helao/helao-async/helao/deploy/<d>`. Their checkouts are on `main`, and hte's has uncommitted work on a feature branch. **Never switch or touch those checkouts.** Use a worktree per repo.

- [ ] **Step 1: Create the worktrees (local branches are already level with origin; check again)**

```bash
for d in Deployment-F Deployment-A Deployment-C hte Deployment-B; do
  D=/mnt/STORAGE/repos/helao/helao-async/helao/deploy/$d
  git -C $D fetch origin
  test "$(git -C $D rev-list --count origin/feat/pixi-env..feat/pixi-env)" = 0 || { echo "$d has unpushed local commits; stop"; break; }
  git -C $D worktree add /mnt/STORAGE/repos/helao/wt-$d-pixi feat/pixi-env
done
```
If `worktree add` says the branch is checked out elsewhere, stop and report where.

- [ ] **Step 2: Merge `origin/main` into each one**

```bash
for d in Deployment-F Deployment-A Deployment-C hte Deployment-B; do git -C /mnt/STORAGE/repos/helao/wt-$d-pixi merge --no-ff --no-commit origin/main; done
```
Expected conflicts: only Deployment-F `CLAUDE.md` and Deployment-A a server `README.md`.

- [ ] **Step 3: Resolve Deployment-F `CLAUDE.md`**

- Hunk 1: keep the `origin/main` side (the long line about servers, MFC units and VIS). In it, change `The env comes from the root \`setup_env Deployment-F\` (no Deployment-F-specific env files).` to `The env comes from the root \`setup_env Deployment-F\` (conda by default, pixi with \`--pixi\`; no Deployment-F-specific env files).`
- Hunk 2: keep main's `- Output catalog: ...` line, and use this tests line: `- Tests: \`python -m pytest helao/deploy/Deployment-F -q\` in the activated helao env. Format with \`black\` before every commit.`
- Remove all conflict markers, then `git -C $W add CLAUDE.md`.

- [ ] **Step 4: Resolve Deployment-A a server `README.md`**

Take `origin/main`'s version: `git -C $W checkout origin/main -- <server README>`. In the vendor-notes line, change `(in the root \`helao_dev_*.yml\`)` to `(in the root \`helao_dev_*.yml\` / \`pixi.toml\`)` and `(root \`requirements.txt\`)` to `(root \`requirements.txt\` / \`pixi.toml\`)`. Then `git -C $W add <server README>`.

- [ ] **Step 5: Commit the merges**

```bash
for d in Deployment-F Deployment-A Deployment-C hte Deployment-B; do
  W=/mnt/STORAGE/repos/helao/wt-$d-pixi
  test -z "$(git -C $W diff --name-only --diff-filter=U)" || { echo "$d unresolved"; break; }
  git -C $W commit -m "Merge main into feat/pixi-env"
done
```

- [ ] **Step 6: Make the pixi-only wording cover both backends**

Run `git -C $W grep -n 'pixi' -- '*.md'` in each worktree. Apply these exact phrase replacements wherever they occur:

| find | replace |
|---|---|
| `in the base \`pixi.toml\`` | `in the base \`helao_dev_*.yml\` / \`pixi.toml\`` |
| `(base \`pixi.toml\`)` | `(base \`helao_dev_*.yml\` / \`pixi.toml\`)` |
| `which the base \`pixi.toml\` installs on Windows` | `which the base env installs on Windows` |
| `(the base \`pixi.toml\` does not carry it)` | `(the base env does not carry it)` |

The setup paragraphs (Deployment-F `readme.md:12`, Deployment-A `readme.md:7,13`, Deployment-C `readme.md:5`, Deployment-B `readme.md:8`) get rewritten so that they say:
- conda is the default: `setup_env` builds the conda env `helao` from the base `helao_dev_<platform>.yml`;
- `setup_env --pixi` instead installs pixi if missing and composes `.helao-env/` from the base `pixi.toml`;
- either way, it installs the packages of the server folders the config uses.

Keep each paragraph's own deployment-specific details: Deployment-A's separate `data` conda env, Deployment-C's "Nothing here builds an env". Then commit in each repo that changed:

```bash
git -C $W commit -am "docs(env): conda default, pixi opt-in"
```

- [ ] **Step 7: Check each merged repo's tests collect**

```bash
cd $WT && for d in Deployment-F Deployment-A Deployment-C hte Deployment-B; do
  echo "== $d"; PYTHONPATH=$WT $PY run_tests.py --list --filter helao/deploy/$d 2>&1 | tail -2
done
```
The parent worktree has no nested repos, so run the deployment tests from their real location only after the user agrees. A full deployment sweep is part of Task 8.

---

### Task 8: Verification

**Files:** none changed (fixes found here go back to the owning task).

- [ ] **Step 1: Full suites in the parent worktree**

```bash
cd $WT && PYTHONPATH=$WT $PY -m pytest helao/core/tests/test_helao_env.py helao/core/tests/test_env_wrappers.py helao/core/tests/test_env_bat_text.py helao/core/tests/test_env_parity.py helao/core/tests/test_repin_envs.py helao/core/tests/test_pixi_compose.py helao/core/tests/test_tljh_kernel_script.py helao/core/tests/test_runner_requirements.py -q 2>&1 | tail -3
cd $WT && PYTHONPATH=$WT $PY run_unit_tests.py 2>&1 | tail -5
```
Expected: all pass, and the unit gate passes. Compare against `$CLAUDE_JOB_DIR/tmp/baseline.txt`.

- [ ] **Step 2: Real conda run on the dev workstation (user approval required first)**

This changes the env config vars of the dev workstation's real `helao` conda env. Save them, run, then restore:

```bash
conda env config vars list -n helao > $CLAUDE_JOB_DIR/tmp/helao_vars_before.txt
cd $WT && bash setup_env.sh --dry-run    # base env only; helao_env.py dry-run
conda env config vars set -n helao PYTHONPATH=/mnt/STORAGE/repos/helao/helao-async HELAOLAUNCH=/mnt/STORAGE/repos/helao/helao-async/helao.sh
conda env config vars list -n helao | diff - $CLAUDE_JOB_DIR/tmp/helao_vars_before.txt && echo restored
```
Expected:
- the run prints `--backend conda`, the uv install, and `'helao' environment setup is complete`;
- `restored`.

- [ ] **Step 3: Pixi host check (after the user approves a push)**

Once the branches are pushed with the user's approval, run on pixi-host-2: `ssh pixi-host-2 'cd ~/repos/helao-async && git pull && git -C helao/deploy/Deployment-C pull && bash update_env.sh'`. Expected: the pixi update replays `Deployment-C/pixi-host-2` and the unit gate passes. Not before the push.

- [ ] **Step 4: Request code review**

Use superpowers:requesting-code-review on `git -C $WT diff origin/feat/pixi-env..feat/pixi-env`. Exclude the merge noise with `--first-parent`, or review commit by commit.

- [ ] **Step 5: Report to the user**

Report:
- commit SHAs per repo (parent and five deployments);
- test totals before and after;
- the manual Windows results;
- what still needs approval: push, PR #235 description update, the pixi-host-2 check, worktree cleanup (`git worktree remove`).
