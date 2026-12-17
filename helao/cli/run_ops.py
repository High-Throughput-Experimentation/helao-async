"""Commands that run a repo script in this process (same process tree as
`python <script>`; see helao/helpers/CLAUDE.md for why launch depends on it)."""

import runpy
import shutil
import sys
from pathlib import Path

from helao.cli import REPO_ROOT


def run_script(path, argv):
    saved = sys.argv
    sys.argv = [str(path), *argv]
    try:
        runpy.run_path(str(path), run_name="__main__")
    except SystemExit as exc:
        if exc.code is None:
            return 0
        if isinstance(exc.code, int):
            return exc.code
        print(exc.code, file=sys.stderr)
        return 1
    finally:
        sys.argv = saved
    return 0


def launch(args, root=REPO_ROOT):
    positional = [a for a in args if not a.startswith("--")]
    if not positional:
        print("usage: helao launch <prefix> [extraopt] [--flags]", file=sys.stderr)
        return 2
    try:
        from helao.cli.group_ops import recorded_prefixes
    except ImportError:
        recorded_prefixes = None
    if recorded_prefixes is not None:
        prefix = Path(positional[0].replace("\\", "/")).stem
        try:
            if prefix not in recorded_prefixes():
                print(
                    f"helao: {prefix} is not among this env's station configs "
                    "(helao list); launching anyway",
                    file=sys.stderr,
                )
        except Exception as exc:
            print(f"helao: could not read recorded prefixes: {exc}", file=sys.stderr)
    leftover = (
        root / "helao" / "core" / "servers"
    )  # deleted from git; drop the untracked copy
    if leftover.is_dir():
        shutil.rmtree(leftover, ignore_errors=True)
    return run_script(root / "launch.py", args)


def ipython(args):
    import IPython

    IPython.start_ipython(argv=args)
    return 0


def test(args, root=REPO_ROOT):
    name = "run_unit_tests.py" if "--unit" in args else "run_tests.py"
    return run_script(root / name, [a for a in args if a != "--unit"])
