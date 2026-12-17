"""Regenerate the pinned conda env files from fresh solves of the dev env files.

For each platform, ``<prefix>_dev_<platform>.yml`` is solved from scratch
(dry run, nothing installed) and ``<prefix>_pinned_<platform>.yml`` plus
``requirements_pinned_<platform>.txt`` (the pip pins, installed with uv after
conda) are rewritten against that solve:

* a pinned conda package takes the solved version, written as ``name=version``
  with no build string;
* a pinned conda package the fresh solve no longer installs is dropped;
* a pinned pip package takes the version pip resolves for the target platform
  from ``requirements.txt`` (the dev pip list); one pip cannot resolve is
  kept as-is;
* pip lines that install from a URL are kept verbatim and never pinned;
* packages the solve adds that are not already pinned are reported, not added
  (for pip, only ``requirements.txt`` specs are reported);
* a pip spec with no wheel (sdist only) is resolved in a ``--no-deps`` pass, so
  its dependencies must be in the dev env file.

Before anything is written, the rewritten conda pins are solved again on
their platform, so a file that would not install is never written. Windows
files are solved from Linux with ``--platform win-64``; that covers which
versions exist and fit together, not a real install.

With ``--test``, the new pins of the host platform are also installed and
tested before anything is written: a scratch conda env is built from them, and
(when the root has a ``pixi.toml`` and pixi is found) a copy of the pixi
workspace is ``pixi update``d and installed. ``run_tests.py`` sweeps each new
env and the current one; a test file that passes on the current env and fails
or times out on a new one blocks ``--write``. ENV and NOTESTS results never
count, since station packages are not in the scratch envs. Only with
``--test --write`` is the updated ``pixi.lock`` copied back. The other platform
gets the dry-run solve only.

    python repin_envs.py                 # report only, parent env files
    python repin_envs.py --write         # rewrite the pinned files
    python repin_envs.py --test --write  # install + sweep the new pins, then write
    python repin_envs.py --root <dir> --prefix <name>   # another repo's files
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PIP_PLATFORMS = {
    "linux-64": [
        "manylinux2014_x86_64",
        "manylinux_2_17_x86_64",
        "manylinux_2_28_x86_64",
        "manylinux_2_34_x86_64",
        "linux_x86_64",
    ],
    "win-64": ["win_amd64"],
}
CONDA_PIN = re.compile(r"^  - ([A-Za-z0-9_.\-]+)=([^=\s]+)(?:=\S+)?$")
PIP_PIN = re.compile(r"^([A-Za-z0-9_.\-]+)==(\S+)$")


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def read_dev(path: Path, requirements: Path) -> tuple[list[str], list[str], list[str]]:
    """Return (channels, conda specs, pip specs without URLs).

    Channels and conda specs come from the dev env file, pip specs from the
    requirements file; blank lines, comments and URL lines are skipped.
    """
    channels, conda, section = [], [], None
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("channels:"):
            section = "channels"
        elif line.startswith("dependencies:"):
            section = "deps"
        elif line.startswith("  - "):
            (channels if section == "channels" else conda).append(line[4:].strip())
    pip = [
        s
        for s in requirements.read_text(encoding="utf-8").splitlines()
        if s.strip() and not s.lstrip().startswith("#") and "://" not in s
    ]
    return channels, conda, [s.strip() for s in pip]


def conda_solve(
    channels: list[str], specs: list[str], platform: str, solver: str
) -> dict[str, str]:
    """Dry-run solve `specs` for `platform`; return {name: version}."""
    conda = os.environ.get("CONDA_EXE") or shutil.which("conda") or "conda"
    with tempfile.TemporaryDirectory() as tmp:
        cmd = [conda, "create", "--dry-run", "--json", f"--solver={solver}"]
        cmd += ["--platform", platform, "-p", str(Path(tmp) / "env")]
        cmd += ["--override-channels"] + [a for c in channels for a in ("-c", c)]
        out = subprocess.run(cmd + specs, capture_output=True, text=True).stdout
    try:
        result = json.loads(out)
    except json.JSONDecodeError:
        raise SystemExit(f"conda solve for {platform} printed no JSON:\n{out[-2000:]}")
    if not result.get("success"):
        msg = result.get("message") or result.get("error") or out[-2000:]
        raise SystemExit(f"conda solve for {platform} failed:\n{msg}")
    return {p["name"]: p["version"] for p in result["actions"]["LINK"]}


NO_DIST = re.compile(r"No matching distribution found for ([A-Za-z0-9_.\-]+)")


def _pip_report(specs: list[str], platform: str, python: str, deps: bool) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "report.json"
        cmd = [sys.executable, "-m", "pip", "install", "--dry-run", "--quiet"]
        cmd += ["--ignore-installed", "--report", str(report)]
        cmd += ["--target", str(Path(tmp) / "t")]
        # pip allows sdists in a cross-platform resolve only with --no-deps
        cmd += ["--only-binary=:all:"] if deps else ["--no-deps"]
        cmd += ["--python-version", python, "--implementation", "cp"]
        cmd += [a for p in PIP_PLATFORMS[platform] for a in ("--platform", p)]
        run = subprocess.run(cmd + specs, capture_output=True, text=True)
        if run.returncode:
            return {"error": run.stderr}
        items = json.loads(report.read_text(encoding="utf-8"))["install"]
    return {norm(i["metadata"]["name"]): i["metadata"]["version"] for i in items}


def pip_resolve(specs: list[str], platform: str, python: str) -> dict[str, str]:
    """Resolve pip `specs` for the target platform; return {normalized name: version}.

    A spec with no wheel at all (an sdist-only package such as pyft232) is
    moved to a second, --no-deps pass that may use sdists; its own
    dependencies are then not resolved, so they must come from conda.
    """

    def name(spec: str) -> str:
        return norm(re.match(r"[A-Za-z0-9_.\-]+", spec)[0])  # type: ignore[index]

    wheels, sdists = list(specs), []
    while True:
        got = _pip_report(wheels, platform, python, deps=True) if wheels else {}
        m = NO_DIST.search(got.get("error", ""))
        if not m or norm(m[1]) not in {name(s) for s in wheels}:
            break
        sdists += [s for s in wheels if name(s) == norm(m[1])]
        wheels = [s for s in wheels if name(s) != norm(m[1])]
    if sdists and "error" not in got:
        print(f"  sdist-only, resolved without deps: {', '.join(sdists)}")
        got.update(_pip_report(sdists, platform, python, deps=False))
    if "error" in got:
        raise SystemExit(f"pip resolve for {platform} failed:\n{got['error'][-2000:]}")
    return got


def regenerate_pip(text: str, pip: dict[str, str]) -> tuple[str, list[str]]:
    """Rewrite a pinned requirements file's text against resolved versions.

    Returns the new text and human-readable report lines. Line endings are
    preserved, so a CRLF file stays CRLF.
    """
    eol = "\r\n" if "\r\n" in text else "\n"
    out, report = [], []
    for line in text.splitlines():
        if m := PIP_PIN.match(line):
            new = pip.get(norm(m[1]))
            if new is None:
                report.append(f"  pip {m[1]}=={m[2]}: not resolved, kept")
            else:
                if new != m[2]:
                    report.append(f"  pip {m[1]}: {m[2]} -> {new}")
                line = f"{m[1]}=={new}"
        out.append(line)
    return eol.join(out) + eol, report


def regenerate(text: str, conda: dict[str, str]) -> tuple[str, list[str]]:
    """Rewrite a pinned env file's text against solved conda versions.

    Returns the new text and human-readable report lines. Line endings are
    preserved, so a CRLF file stays CRLF.
    """
    eol = "\r\n" if "\r\n" in text else "\n"
    out, report = [], []
    for line in text.splitlines():
        if m := CONDA_PIN.match(line):
            new = conda.get(m[1])
            if new is None:
                report.append(f"  drop {m[1]}={m[2]}: not in the fresh solve")
                continue
            if new != m[2]:
                report.append(f"  {m[1]}: {m[2]} -> {new}")
            line = f"  - {m[1]}={new}"
        out.append(line)
    return eol.join(out) + eol, report


def conda_pins(text: str) -> list[str]:
    pins = []
    for line in text.splitlines():
        if m := CONDA_PIN.match(line):
            pins.append(f"{m[1]}=={m[2]}")
    return pins


RUN_TESTS = Path(__file__).resolve().parent / "run_tests.py"
BROKEN = {"FAIL", "TIMEOUT"}


def host_platform() -> str:
    return "win-64" if sys.platform == "win32" else "linux-64"


def new_failures(base: dict[str, str], new: dict[str, str]) -> list[str]:
    """Files that PASS on the current env and FAIL or TIME OUT on the new one."""
    return sorted(f for f, v in new.items() if v in BROKEN and base.get(f) == "PASS")


def _run(cmd: list) -> None:
    if subprocess.run([str(c) for c in cmd]).returncode:
        raise SystemExit(f"failed: {' '.join(map(str, cmd))}")


def build_conda(yml: str, pip: str, prefix: Path, solver: str) -> list[str]:
    """Create a conda env at `prefix` from pinned file texts; return its python."""
    prefix.parent.mkdir(parents=True, exist_ok=True)
    yml_path = prefix.parent / "pinned.yml"
    pip_path = prefix.parent / "requirements_pinned.txt"
    yml_path.write_text(yml, encoding="utf-8")
    pip_path.write_text(pip, encoding="utf-8")
    conda = os.environ.get("CONDA_EXE") or shutil.which("conda") or "conda"
    _run([conda, "env", "create", f"--solver={solver}", "-p", prefix, "-f", yml_path])
    py = prefix / "python.exe" if sys.platform == "win32" else prefix / "bin/python"
    _run([shutil.which("uv") or "uv", "pip", "install", "--python", py, "-r", pip_path])
    return [str(py)]


def find_pixi() -> str | None:
    home = Path.home() / ".pixi" / "bin" / "pixi"
    return shutil.which("pixi") or (str(home) if home.exists() else None)


def build_pixi(pixi: str, root: Path, work: Path) -> list[str]:
    """Update and install a copy of root's pixi workspace; return its python cmd."""
    work.mkdir(parents=True, exist_ok=True)
    for name in ("pixi.toml", "pixi.lock"):
        shutil.copy2(root / name, work / name)
    manifest = work / "pixi.toml"
    _run([pixi, "update", "--manifest-path", manifest])
    _run([pixi, "install", "--manifest-path", manifest])
    # pixi run, not a path into .pixi/envs: the env may be detached
    return [pixi, "run", "--frozen", "--manifest-path", str(manifest), "python"]


def clean_pixi(pixi: str, work: Path) -> None:
    # removes the env even when it is detached (outside `work`)
    subprocess.run([pixi, "clean", "--manifest-path", str(work / "pixi.toml")])


def sweep(cmd: list[str], out: Path, filt: str | None) -> dict[str, str]:
    """run_tests.py under `cmd` (a python); return {file: verdict}."""
    args = [*cmd, str(RUN_TESTS), "--json", str(out)]  # --jobs: one per CPU
    args += ["--filter", filt] if filt else []
    log = out.with_suffix(".log")
    print(f"  sweeping with {' '.join(cmd)} (log: {log})", flush=True)
    with log.open("w", encoding="utf-8") as fh:
        subprocess.run(args, stdout=fh, stderr=subprocess.STDOUT)
    if not out.exists():
        raise SystemExit(f"run_tests.py wrote no results; see {log}")
    return json.loads(out.read_text(encoding="utf-8"))


def check_new_pins(
    args, host_new: tuple[str, str], scratch: Path
) -> tuple[bool, bytes | None]:
    """Build and sweep the new envs. Returns (no file newly fails, the updated
    pixi.lock or None without pixi)."""
    pixi = find_pixi() if (args.root / "pixi.toml").exists() else None
    if (args.root / "pixi.toml").exists() and not pixi:
        print("pixi not found: pixi.lock is neither tested nor updated")
    work, lock, broken = scratch / "pixi", None, {}
    try:
        envs = {"conda": build_conda(*host_new, scratch / "conda", args.solver)}
        if pixi:
            envs["pixi"] = build_pixi(pixi, args.root, work)
            lock = (work / "pixi.lock").read_bytes()
        base = sweep([sys.executable], scratch / "current.json", args.test_filter)
        for name, cmd in envs.items():
            new = sweep(cmd, scratch / f"{name}.json", args.test_filter)
            broken[name] = new_failures(base, new)
    finally:
        if args.keep_env:
            print(f"  scratch envs kept in {scratch}")
        else:
            if pixi and (work / "pixi.toml").exists():
                clean_pixi(pixi, work)
            shutil.rmtree(scratch / "conda", ignore_errors=True)
            shutil.rmtree(work, ignore_errors=True)
    for name, files in broken.items():
        print(f"== {name} sweep: {len(files) or 'no'} newly failing file(s)")
        for f in files:
            print(f"  {f}")
    if any(broken.values()):
        print(f"nothing written; sweep logs in {scratch}")
        return False, lock
    if not args.keep_env:
        shutil.rmtree(scratch, ignore_errors=True)
    return True, lock


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Regenerate the pinned conda env files.")
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parent)
    ap.add_argument("--prefix", default="helao")
    ap.add_argument("--platforms", nargs="+", default=["linux-64", "win-64"])
    ap.add_argument("--solver", default="rattler")
    ap.add_argument("--write", action="store_true", help="rewrite the pinned files")
    ap.add_argument(
        "--test", action="store_true", help="install and sweep the new pins first"
    )
    ap.add_argument("--test-filter", help="--test: run_tests.py --filter value")
    ap.add_argument("--scratch", type=Path, help="--test: dir for the scratch envs")
    ap.add_argument("--keep-env", action="store_true", help="--test: keep them")
    args = ap.parse_args(argv)
    if args.test and host_platform() not in args.platforms:
        raise SystemExit(f"--test needs the host platform {host_platform()}")
    pending: list[tuple[Path, str]] = []
    host_new = ("", "")

    for platform in args.platforms:
        dev = args.root / f"{args.prefix}_dev_{platform}.yml"
        pinned = args.root / f"{args.prefix}_pinned_{platform}.yml"
        pinned_pip = args.root / f"requirements_pinned_{platform}.txt"
        channels, conda_specs, pip_specs = read_dev(dev, args.root / "requirements.txt")
        print(f"== {pinned.name}: solving {dev.name} for {platform}")
        conda = conda_solve(channels, conda_specs, platform, args.solver)
        python = ".".join(conda["python"].split(".")[:2])
        pip = pip_resolve(pip_specs, platform, python) if pip_specs else {}

        old = pinned.read_bytes().decode()
        new, report = regenerate(old, conda)
        old_pip = pinned_pip.read_bytes().decode()
        new_pip, pip_report = regenerate_pip(old_pip, pip)
        report += pip_report
        pinned_names = {p.split("==")[0] for p in conda_pins(new)}
        added = sorted(set(conda) - pinned_names)
        print("\n".join(report) or "  no version changes")
        if added:
            print(f"  not pinned (solve installs them, not added): {', '.join(added)}")
        # top-level specs only: pip resolves --ignore-installed, so its other
        # packages include many that conda already supplies
        pip_pinned = {
            norm(m[1]) for ln in new_pip.splitlines() if (m := PIP_PIN.match(ln))
        }
        top = {norm(re.split(r"[\[<>=!~; ]", spec)[0]) for spec in pip_specs}
        if pip_added := sorted(top - pip_pinned):
            print(f"  pip spec not pinned (add it by hand): {', '.join(pip_added)}")

        conda_solve(channels, conda_pins(new), platform, args.solver)
        print(f"  rewritten pins solve on {platform}")
        pending += [(pinned, new)] if new != old else []
        pending += [(pinned_pip, new_pip)] if new_pip != old_pip else []
        if platform == host_platform():
            host_new = (new, new_pip)

    if args.test:
        scratch = args.scratch or Path(tempfile.mkdtemp(prefix="helao-repin-"))
        scratch.mkdir(parents=True, exist_ok=True)
        ok, lock = check_new_pins(args, host_new, scratch)
        if not ok:
            return 1
        lock_path = args.root / "pixi.lock"
        if lock is not None and lock != lock_path.read_bytes():
            pending.append((lock_path, lock.decode()))
    if args.write:
        for path, text in pending:
            path.write_bytes(text.encode())
            print(f"  wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
