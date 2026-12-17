"""Bash wrappers against stub pixi/conda executables (no real env needed)."""

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="bash wrappers")


def _exe(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


@pytest.fixture
def repo(tmp_path):
    """A copy of the wrappers in a directory whose name has a space."""
    r = tmp_path / "helao async"
    r.mkdir()
    for name in ("activate_helao.sh", "helao.sh", "setup_env.sh"):
        if (REPO / name).exists():
            shutil.copy2(REPO / name, r / name)
    (r / "pixi.toml").write_text("[workspace]\n", encoding="utf-8")
    (r / "pixi.lock").write_text("version: 6\n", encoding="utf-8")
    (r / "helao").mkdir()
    (r / "helao/__init__.py").write_text("", encoding="utf-8")
    (r / "helao/cli").mkdir()
    (r / "helao/cli/__init__.py").write_text("", encoding="utf-8")
    (r / "helao/cli/__main__.py").write_text(
        "import os, sys\n"
        "open(os.environ['OUT'], 'w').write(repr((sys.argv[1:], "
        "os.environ.get('HOOKED'), os.environ.get('CONDA_STUB'))))\n"
        "sys.exit(int(os.environ.get('CLI_RC', '0')))\n",
        encoding="utf-8",
    )
    (r / "helao/cli/launchers").mkdir()
    shutil.copy2(
        REPO / "helao/cli/launchers/helao.in", r / "helao/cli/launchers/helao.in"
    )
    (r / "helao_env.py").write_text(
        "import os, sys\n"
        "log = os.environ.get('CONDA_LOG')\n"
        "if log:\n"
        "    open(log, 'a').write('helao_env ' + ' '.join(sys.argv[1:]) + '\\n')\n"
        "sys.exit(int(os.environ.get('HE_RC', '0')))\n",
        encoding="utf-8",
    )
    return r


def _workspace(repo: Path, lock: bool = True) -> None:
    ws = repo / ".helao-env"
    ws.mkdir(exist_ok=True)
    (ws / "pixi.toml").write_text("", encoding="utf-8")
    if lock:
        (ws / "pixi.lock").write_text("", encoding="utf-8")


def _stub_conda(bindir: Path) -> Path:
    return _exe(
        bindir / "conda",
        'case "$1" in\n'
        '  env) echo "helao   /x/miniforge3/envs/helao";;\n'
        '  shell.bash) echo "conda() { export CONDA_STUB=\\"\\$*\\"; export PATH=\\"'
        + str(Path(sys.executable).parent)
        + ':\\$PATH\\"; }";;\n'
        "esac\n",
    )


def _stub_pixi(bindir: Path, log: Path) -> Path:
    # shell-hook prints an activation that marks itself and puts a python on PATH
    py = bindir / "envpy"
    py.mkdir(parents=True, exist_ok=True)
    os.symlink(sys.executable, py / "python")
    return _exe(
        bindir / "pixi",
        f'printf \'%s\\n\' "$@" >> "{log}"\n'
        f"printf -- '---\\n' >> \"{log}\"\n"
        'case "$1" in\n'
        f'  shell-hook) echo "export HOOKED=1; export PATH=\\"{py}:$PATH\\"";;\n'
        "esac\n",
    )


def _run(cmd, env, cwd):
    return subprocess.run(
        ["bash", *cmd], env=env, cwd=cwd, capture_output=True, text=True
    )


def _update_env(repo, env, *args):
    return _run(
        [str(repo / "setup_env.sh"), *args], {**env, "HELAO_ENV_MODE": "update"}, repo
    )


def _env(tmp_path, path_dirs, home=None):
    return {
        "PATH": os.pathsep.join(map(str, path_dirs)) + ":/usr/bin:/bin",
        "HOME": str(home or tmp_path / "home"),
        "OUT": str(tmp_path / "out.txt"),
    }


def test_helao_sh_activates_with_pixi_and_passes_args(repo, tmp_path):
    _workspace(repo)
    log = tmp_path / "pixi.log"
    bindir = tmp_path / "bin"
    _stub_pixi(bindir, log)
    r = _run(
        [str(repo / "helao.sh"), "demo1", "--restore"], _env(tmp_path, [bindir]), repo
    )
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "out.txt").read_text() == repr(
        (["demo1", "--restore"], "1", None)
    )
    call = log.read_text().split("---\n")[0].splitlines()
    assert call == [
        "shell-hook",
        "--frozen",
        "--manifest-path",
        str(repo / ".helao-env" / "pixi.toml"),
        "--shell",
        "bash",
    ]


def test_activate_finds_pixi_in_home_bin(repo, tmp_path):
    _workspace(repo)
    home = tmp_path / "home"
    _stub_pixi(home / ".pixi" / "bin", tmp_path / "pixi.log")
    r = _run([str(repo / "helao.sh"), "x"], _env(tmp_path, [], home=home), repo)
    assert r.returncode == 0, r.stderr


def test_activate_without_pixi_names_it(repo, tmp_path):
    _workspace(repo)
    r = _run([str(repo / "helao.sh"), "x"], _env(tmp_path, []), repo)
    assert r.returncode != 0
    assert "pixi" in r.stderr and "setup_env" in r.stderr


def test_helao_sh_falls_back_to_conda_quietly(repo, tmp_path):
    bindir = tmp_path / "bin"
    _exe(
        bindir / "conda",
        'case "$1" in\n'
        '  env) echo "helao   /x/miniforge3/envs/helao";;\n'
        '  shell.bash) echo "conda() { export CONDA_STUB=\\"\\$*\\"; export PATH=\\"'
        + str(Path(sys.executable).parent)
        + ':\\$PATH\\"; }";;\n'
        "esac\n",
    )
    r = _run([str(repo / "helao.sh"), "x"], _env(tmp_path, [bindir]), repo)
    assert r.returncode == 0, r.stderr
    assert "still on conda" not in r.stderr
    assert (tmp_path / "out.txt").read_text() == repr((["x"], None, "activate helao"))


def test_pixi_wins_over_conda_when_both_exist(repo, tmp_path):
    bindir = tmp_path / "bin"
    _stub_pixi(bindir, tmp_path / "pixi.log")
    _stub_conda(bindir)
    _workspace(repo)
    r = _run([str(repo / "helao.sh"), "x"], _env(tmp_path, [bindir]), repo)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "out.txt").read_text() == repr((["x"], "1", None))


def test_toml_without_lock_is_not_a_workspace(repo, tmp_path):
    bindir = tmp_path / "bin"
    _stub_pixi(bindir, tmp_path / "pixi.log")
    _stub_conda(bindir)
    _workspace(repo, lock=False)
    r = _run([str(repo / "helao.sh"), "x"], _env(tmp_path, [bindir]), repo)
    assert r.returncode == 0, r.stderr
    assert "still on conda" not in r.stderr
    assert (tmp_path / "out.txt").read_text() == repr((["x"], None, "activate helao"))


def test_helao_sh_without_any_env_says_run_setup_env(repo, tmp_path):
    r = _run([str(repo / "helao.sh"), "x"], _env(tmp_path, []), repo)
    assert r.returncode != 0 and "setup_env" in r.stderr


def _stub_pixi_run(bindir: Path, log: Path) -> Path:
    """pixi stub: logs its args; `run` exits with the code in <log>.rc if present."""
    return _exe(
        bindir / "pixi",
        f'echo "$@" >> "{log}"\n'
        f'if [ "$1" = run ] && [ -f "{log}.rc" ]; then exit "$(cat "{log}.rc")"; fi\n',
    )


def test_setup_env_copies_base_once_then_runs_helao_env_in_the_env(repo, tmp_path):
    log = tmp_path / "pixi.log"
    bindir = tmp_path / "bin"
    _stub_pixi_run(bindir, log)
    env = _env(tmp_path, [bindir])
    r = _run([str(repo / "setup_env.sh"), "--pixi", "demo1"], env, repo)
    assert r.returncode == 0, r.stderr
    ws = repo / ".helao-env"
    assert (ws / "pixi.toml").read_text() == "[workspace]\n"  # copied base
    assert (ws / "pixi.lock").read_text() == "version: 6\n"
    run = f"run --frozen --manifest-path {ws / 'pixi.toml'} python {repo / 'helao_env.py'}"
    assert log.read_text().splitlines() == [f"{run} setup --backend pixi demo1"]
    (ws / "pixi.toml").write_text("[workspace]\n# composed\n", encoding="utf-8")
    r = _update_env(repo, env)
    assert r.returncode == 0, r.stderr
    assert (ws / "pixi.toml").read_text().endswith("# composed\n")  # not re-copied
    assert log.read_text().splitlines()[-1] == f"{run} update --backend pixi"


def test_setup_env_stops_when_helao_env_fails(repo, tmp_path):
    log = tmp_path / "pixi.log"
    bindir = tmp_path / "bin"
    _stub_pixi_run(bindir, log)
    Path(f"{log}.rc").write_text("2", encoding="utf-8")
    r = _run(
        [str(repo / "setup_env.sh"), "--pixi", "x"], _env(tmp_path, [bindir]), repo
    )
    assert r.returncode != 0 and "complete" not in r.stdout


def _fail_run(log):
    Path(f"{log}.rc").write_text("2", encoding="utf-8")


def test_failed_first_run_removes_the_new_manifest(repo, tmp_path):
    log = tmp_path / "pixi.log"
    bindir = tmp_path / "bin"
    _stub_pixi_run(bindir, log)
    _fail_run(log)
    r = _run(
        [str(repo / "setup_env.sh"), "--pixi", "x"], _env(tmp_path, [bindir]), repo
    )
    assert r.returncode == 2
    assert not (repo / ".helao-env" / "pixi.toml").exists()
    assert not (repo / ".helao-env" / "pixi.lock").exists()
    assert "removed the new .helao-env manifest" in r.stdout


def test_failed_later_run_keeps_the_workspace(repo, tmp_path):
    log = tmp_path / "pixi.log"
    bindir = tmp_path / "bin"
    _stub_pixi_run(bindir, log)
    _fail_run(log)
    ws = repo / ".helao-env"
    ws.mkdir()
    (ws / "pixi.toml").write_text("mine\n", encoding="utf-8")
    (ws / "pixi.lock").write_text("lock\n", encoding="utf-8")
    r = _update_env(repo, _env(tmp_path, [bindir]))
    assert r.returncode == 2
    assert (ws / "pixi.toml").read_text() == "mine\n"
    assert (ws / "pixi.lock").read_text() == "lock\n"


def test_workspace_without_lock_is_reseeded(repo, tmp_path):
    log = tmp_path / "pixi.log"
    bindir = tmp_path / "bin"
    _stub_pixi_run(bindir, log)
    ws = repo / ".helao-env"
    ws.mkdir()
    (ws / "pixi.toml").write_text("stale\n", encoding="utf-8")
    r = _run(
        [str(repo / "setup_env.sh"), "--pixi", "x"], _env(tmp_path, [bindir]), repo
    )
    assert r.returncode == 0, r.stderr
    assert (ws / "pixi.toml").read_text() == "[workspace]\n"
    assert (ws / "pixi.lock").read_text() == "version: 6\n"
    assert log.read_text().startswith("run --frozen")


def test_pixi_path_reaches_the_child(repo, tmp_path):
    log = tmp_path / "pixi.log"
    bindir = tmp_path / "bin"
    stub = _exe(bindir / "pixi", f'echo "PIXI=$PIXI" >> "{log}"\n')
    r = _run([str(repo / "setup_env.sh"), "--pixi"], _env(tmp_path, [bindir]), repo)
    assert r.returncode == 0, r.stderr
    assert log.read_text().strip() == f"PIXI={stub}"


def test_setup_uses_pixi_in_home_bin(repo, tmp_path):
    log = tmp_path / "pixi.log"
    home = tmp_path / "home"
    _stub_pixi_run(home / ".pixi" / "bin", log)
    r = _run(
        [str(repo / "setup_env.sh"), "--pixi", "x"], _env(tmp_path, [], home=home), repo
    )
    assert r.returncode == 0, r.stderr
    assert log.read_text().startswith("run --frozen")


def test_failed_pixi_install_stops_before_the_workspace(repo, tmp_path):
    bindir = tmp_path / "bin"
    _exe(bindir / "curl", "exit 6\n")
    r = _run(
        [str(repo / "setup_env.sh"), "--pixi", "x"], _env(tmp_path, [bindir]), repo
    )
    assert r.returncode != 0 and "pixi install failed" in r.stderr
    assert not (repo / ".helao-env" / "pixi.toml").exists()


# --- conda default, pixi opt-in (spec 2026-12-07) ----------------------------

CONDA_PREFIX = "/x/miniforge3/envs/helao"


def _conda_install(tmp_path, has_env=True, set_exe=True, rattler=True, root=None):
    """Stub miniforge: conda.sh defines a logging conda(); a bin dir holds uv
    and python. Returns (log, env)."""
    log = tmp_path / "conda.log"
    root = root or tmp_path / "mf"
    prof = root / "etc" / "profile.d"
    prof.mkdir(parents=True)
    listing = "helao   /x/miniforge3/envs/helao" if has_env else "base   /x/miniforge3"
    plugin = "conda-rattler-solver  26.11.0  pyh_0  conda-forge" if rattler else ""
    (prof / "conda.sh").write_text(
        "conda() {\n"
        f'  echo "conda $*" >> "{log}"\n'
        '  case "$1 $2" in\n'
        f'    "env list") echo "{listing}";;\n'
        f'    "list -n") echo "# Name  Version"; echo "{plugin}";;\n'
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
        "conda list -n base -f conda-rattler-solver",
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
    assert lines[2] == (
        f"conda env create --solver=rattler -f {repo / 'helao_dev_linux-64.yml'} -n helao"
    )
    assert "helao_env setup --backend conda" in lines


def test_update_env_without_a_workspace_updates_conda(repo, tmp_path):
    log, env = _conda_install(tmp_path)
    r = _update_env(repo, env)
    assert r.returncode == 0, r.stderr
    lines = log.read_text().splitlines()
    assert lines[2] == (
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
    r = _update_env(repo, env)
    assert r.returncode == 0, r.stderr
    assert (
        plog.read_text().splitlines()[0].endswith("helao_env.py update --backend pixi")
    )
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
    assert (
        log.read_text()
        .splitlines()[0]
        .endswith("helao_env.py setup --backend pixi a b")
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
    r = _update_env(repo, env, "--pixi")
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


def test_failed_miniforge_install_names_both_ways_out(repo, tmp_path):
    bindir = tmp_path / "bin"
    _exe(bindir / "curl", "exit 6\n")
    r = _run([str(repo / "setup_env.sh")], _env(tmp_path, [bindir]), repo)
    assert r.returncode == 1
    assert (
        "ERROR: miniforge install failed; install miniforge, "
        "or run setup_env --pixi <prefixes>"
    ) in r.stderr


def test_setup_env_installs_miniforge_when_conda_is_missing(repo, tmp_path):
    """curl fetches an installer; the installer (-b -p DIR) lays down conda."""
    home = tmp_path / "home"
    mf = home / "miniforge3"
    home.mkdir()
    seed = tmp_path / "seed"
    log, env = _conda_install(tmp_path, root=seed)
    env["CONDA_EXE"] = ""
    env["HOME"] = str(home)
    bindir = tmp_path / "bin"
    _exe(
        bindir / "curl",
        'echo "curl $*" >> "$CONDA_LOG"\n'
        'while [ "$1" != -fsSLo ]; do shift; done\n'
        f'printf \'%s\\n\' \'cp -r "{seed}" "$3"\' > "$2"\n',
    )
    env["PATH"] = f"{bindir}:{env['PATH']}"
    r = _run([str(repo / "setup_env.sh"), "demo1"], env, repo)
    assert r.returncode == 0, r.stderr
    lines = log.read_text().splitlines()
    assert "/releases/latest/download/Miniforge3-Linux-" in lines[0]
    assert (mf / "bin" / "conda").exists()
    assert "helao_env setup --backend conda demo1" in lines


def test_setup_env_uses_miniforge_in_home_without_path(repo, tmp_path):
    home = tmp_path / "home"
    log, env = _conda_install(tmp_path, root=home / "miniforge3")
    env["CONDA_EXE"] = ""
    env["HOME"] = str(home)
    r = _run([str(repo / "setup_env.sh"), "demo1"], env, repo)
    assert r.returncode == 0, r.stderr
    assert "helao_env setup --backend conda demo1" in log.read_text().splitlines()


def test_setup_env_installs_the_rattler_solver_when_missing(repo, tmp_path):
    log, env = _conda_install(tmp_path, rattler=False)
    r = _run([str(repo / "setup_env.sh")], env, repo)
    assert r.returncode == 0, r.stderr
    lines = log.read_text().splitlines()
    assert lines[:3] == [
        "conda list -n base -f conda-rattler-solver",
        "conda install -n base -c conda-forge -y conda-rattler-solver",
        "conda env list",
    ]


def test_setup_env_skips_the_rattler_solver_when_present(repo, tmp_path):
    log, env = _conda_install(tmp_path)
    r = _run([str(repo / "setup_env.sh")], env, repo)
    assert r.returncode == 0, r.stderr
    assert not any(l.startswith("conda install") for l in log.read_text().splitlines())


def test_conda_found_on_path_without_conda_exe(repo, tmp_path):
    log, env = _conda_install(tmp_path, set_exe=False)
    r = _run([str(repo / "setup_env.sh"), "demo1"], env, repo)
    assert r.returncode == 0, r.stderr
    assert "helao_env setup --backend conda demo1" in log.read_text().splitlines()


def test_interrupted_first_pixi_setup_leaves_no_workspace(repo, tmp_path):
    """Ctrl-C (SIGINT to the process group) while the first `pixi run` installs
    must not leave .helao-env/pixi.toml + pixi.lock behind: they would flip
    the host's backend to a pixi env without its station packages."""
    bindir = tmp_path / "bin"
    _exe(bindir / "pixi", 'if [ "$1" = run ]; then kill -INT 0; sleep 5; fi\n')
    r = subprocess.run(
        ["bash", str(repo / "setup_env.sh"), "--pixi", "x"],
        env=_env(tmp_path, [bindir]),
        cwd=repo,
        capture_output=True,
        text=True,
        start_new_session=True,
    )
    assert r.returncode != 0
    assert not (repo / ".helao-env" / "pixi.toml").exists()
    assert not (repo / ".helao-env" / "pixi.lock").exists()


def test_activate_finds_conda_via_conda_exe_only(repo, tmp_path):
    """note1 and stations may have conda only in CONDA_EXE, not on PATH."""
    hidden = tmp_path / "miniforge" / "bin"
    env = _env(tmp_path, [tmp_path / "empty"])
    env["CONDA_EXE"] = str(_stub_conda(hidden))
    r = _run([str(repo / "helao.sh"), "x"], env, repo)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "out.txt").read_text() == repr((["x"], None, "activate helao"))


def test_activate_finds_conda_in_home_miniforge(repo, tmp_path):
    """A setup_env-installed miniforge is not on PATH (no conda init)."""
    home = tmp_path / "home"
    _stub_conda(home / "miniforge3" / "bin")
    env = _env(tmp_path, [tmp_path / "empty"], home=home)
    r = _run([str(repo / "helao.sh"), "x"], env, repo)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "out.txt").read_text() == repr((["x"], None, "activate helao"))


def test_env_update_handoff_drops_force(repo, tmp_path):
    _workspace(repo)
    log = tmp_path / "pixi.log"
    bindir = tmp_path / "bin"
    _stub_pixi(bindir, log)
    env = {**_env(tmp_path, [bindir]), "CLI_RC": "100"}
    r = _run([str(repo / "helao.sh"), "env", "update", "demo1", "--force"], env, repo)
    assert r.returncode == 0, r.stderr
    run_call = [c for c in log.read_text().split("---\n") if c.startswith("run\n")][0]
    assert "demo1" in run_call.splitlines() and "--force" not in run_call.splitlines()


def test_exit_100_from_other_commands_is_not_a_handoff(repo, tmp_path):
    _workspace(repo)
    log = tmp_path / "pixi.log"
    bindir = tmp_path / "bin"
    _stub_pixi(bindir, log)
    env = {**_env(tmp_path, [bindir]), "CLI_RC": "100"}
    r = _run([str(repo / "helao.sh"), "launch", "demo1"], env, repo)
    assert r.returncode == 100
    assert not [c for c in log.read_text().split("---\n") if c.startswith("run\n")]


def test_helao_sh_puts_its_repo_first_on_pythonpath(repo, tmp_path):
    _workspace(repo)
    bindir = tmp_path / "bin"
    _stub_pixi(bindir, tmp_path / "pixi.log")
    (repo / "helao/cli/__main__.py").write_text(
        "import os\nopen(os.environ['OUT'], 'w').write(os.environ['PYTHONPATH'])\n",
        encoding="utf-8",
    )
    env = {**_env(tmp_path, [bindir]), "PYTHONPATH": "/elsewhere"}
    _run([str(repo / "helao.sh"), "help"], env, repo)
    assert (tmp_path / "out.txt").read_text().split(":")[:2] == [
        str(repo),
        "/elsewhere",
    ]


def test_setup_env_writes_path_launcher(repo, tmp_path):
    _workspace(repo)
    bindir = tmp_path / "bin"
    _stub_pixi(bindir, tmp_path / "pixi.log")
    home = tmp_path / "home"
    r = _run(
        [str(repo / "setup_env.sh"), "--pixi"],
        _env(tmp_path, [bindir], home=home),
        repo,
    )
    assert r.returncode == 0, r.stderr
    launcher = home / ".local/bin/helao"
    assert launcher.stat().st_mode & 0o111
    assert str(repo).replace(" ", "\\ ") in launcher.read_text()  # %q-escaped
    assert ".local/bin" in (home / ".profile").read_text()
    # second run does not add the PATH line twice
    _run(
        [str(repo / "setup_env.sh"), "--pixi"],
        _env(tmp_path, [bindir], home=home),
        repo,
    )
    assert (home / ".profile").read_text().count(".local/bin") == 1


def test_path_launcher_repo_override(repo, tmp_path):
    _workspace(repo)
    bindir = tmp_path / "bin"
    _stub_pixi(bindir, tmp_path / "pixi.log")
    home = tmp_path / "home"
    _run(
        [str(repo / "setup_env.sh"), "--pixi"],
        _env(tmp_path, [bindir], home=home),
        repo,
    )
    other = tmp_path / "other"
    other.mkdir()
    _exe(other / "helao.sh", f'echo "$@" > "{tmp_path}/other.txt"\n')
    _run(
        [str(home / ".local/bin/helao"), "--repo", str(other), "status", "x"],
        _env(tmp_path, [bindir], home=home),
        tmp_path,
    )
    assert (tmp_path / "other.txt").read_text().strip() == "status x"
    _run(
        [str(home / ".local/bin/helao"), "list"],
        {**_env(tmp_path, [bindir], home=home), "HELAO_REPO": str(other)},
        tmp_path,
    )
    assert (tmp_path / "other.txt").read_text().strip() == "list"


def test_helao_sh_ignores_a_decoy_helao_package_in_cwd(repo, tmp_path):
    _workspace(repo)
    bindir = tmp_path / "bin"
    _stub_pixi(bindir, tmp_path / "pixi.log")
    decoy = tmp_path / "decoy"
    (decoy / "helao/cli").mkdir(parents=True)
    (decoy / "helao/__init__.py").write_text("", encoding="utf-8")
    (decoy / "helao/cli/__init__.py").write_text("", encoding="utf-8")
    (decoy / "helao/cli/__main__.py").write_text(
        "raise SystemExit('decoy ran')\n", encoding="utf-8"
    )
    r = _run([str(repo / "helao.sh"), "help"], _env(tmp_path, [bindir]), decoy)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "out.txt").exists()


def test_helao_bat_python_line_closes_with_exit_outside_the_if():
    lines = (REPO / "helao.bat").read_bytes().decode().split("\r\n")
    py = [ln for ln in lines if ln.startswith("python ")]
    assert len(py) == 1 and lines[-2:][0] == py[0]  # last statement of the file
    assert py[0].startswith("python -P -m helao.cli %* & (if ")
    assert py[0].endswith(")) & goto :eof")


def test_batch_files_keep_crlf():
    for f in ("helao.bat", "setup_env.bat", "helao/cli/launchers/helao.cmd.in"):
        raw = (REPO / f).read_bytes()
        assert raw.count(b"\n") == raw.count(b"\r\n"), f


def test_path_launcher_without_override_runs_the_bound_repo(repo, tmp_path):
    _workspace(repo)
    bindir = tmp_path / "bin"
    _stub_pixi(bindir, tmp_path / "pixi.log")
    home = tmp_path / "home"
    env = _env(tmp_path, [bindir], home=home)
    _run([str(repo / "setup_env.sh"), "--pixi"], env, repo)
    r = _run([str(home / ".local/bin/helao"), "status", "x"], env, tmp_path)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "out.txt").read_text().startswith("(['status', 'x']")


def test_path_launcher_repo_flag_needs_a_path(repo, tmp_path):
    _workspace(repo)
    bindir = tmp_path / "bin"
    _stub_pixi(bindir, tmp_path / "pixi.log")
    home = tmp_path / "home"
    env = _env(tmp_path, [bindir], home=home)
    _run([str(repo / "setup_env.sh"), "--pixi"], env, repo)
    r = _run([str(home / ".local/bin/helao"), "--repo"], env, tmp_path)
    assert r.returncode == 2 and "--repo needs a path" in r.stderr


def test_helao_cmd_template_repo_flag_needs_a_path():
    t = (REPO / "helao/cli/launchers/helao.cmd.in").read_bytes().decode()
    assert 'if "%~2"=="" (echo helao: --repo needs a path 1>&2 & exit /b 2)' in t
    assert 'if /i not "%~1"=="--repo" goto :eof' in t


def test_setup_env_bat_path_script_is_guarded_and_warnings_quoted():
    t = (REPO / "setup_env.bat").read_bytes().decode()
    assert '-c "try { $b = $env:LBIN;' in t and '} catch { exit 1 }"' in t
    assert 'echo WARNING: could not add "%LBIN%" to the user PATH' in t
    assert 'echo WARNING: could not write "%LBIN%\\helao.cmd"' in t


def test_path_launcher_runs_helao_sh_through_bash(tmp_path):
    # a checkout on a noexec mount cannot exec helao.sh directly (exit 126)
    assert 'exec bash "$repo/helao.sh"' in (
        REPO / "helao/cli/launchers/helao.in"
    ).read_text(encoding="utf-8")
    other = tmp_path / "other"
    other.mkdir()
    (other / "helao.sh").write_text(  # no exec bit
        f'echo "$@" > "{tmp_path}/other.txt"\n', encoding="utf-8"
    )
    launcher = tmp_path / "helao"
    launcher.write_text(
        (REPO / "helao/cli/launchers/helao.in")
        .read_text(encoding="utf-8")
        .replace("@HELAO_REPO@", str(other)),
        encoding="utf-8",
    )
    r = _run([str(launcher), "status", "x"], _env(tmp_path, []), tmp_path)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "other.txt").read_text().strip() == "status x"


def test_helao_sh_leaves_no_trailing_colon_when_pythonpath_unset(repo, tmp_path):
    _workspace(repo)
    bindir = tmp_path / "bin"
    _stub_pixi(bindir, tmp_path / "pixi.log")
    (repo / "helao/cli/__main__.py").write_text(
        "import os\nopen(os.environ['OUT'], 'w').write(os.environ['PYTHONPATH'])\n",
        encoding="utf-8",
    )
    r = _run([str(repo / "helao.sh"), "x"], _env(tmp_path, [bindir]), repo)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "out.txt").read_text() == str(repo)


def test_helao_bat_appends_pythonpath_only_when_defined():
    t = (REPO / "helao.bat").read_bytes().decode()
    assert 'set "PYTHONPATH=%HA_DIR%;%PYTHONPATH%"' not in t
    assert 'if defined HA_PP set "PYTHONPATH=%HA_DIR%;%HA_PP%"' in t
