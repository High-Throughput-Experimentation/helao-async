"""env update (handed back to the shell) and env repin."""

import sys

from helao.cli import REPO_ROOT

#: Exit code that tells helao.sh/.bat to run setup_env in update mode once this
#: Python (an env Python, whose files the update replaces) has exited.
HANDOFF = 100


def repin(args, root=REPO_ROOT):
    from helao.cli.run_ops import run_script

    return run_script(root / "repin_envs.py", args)


def update(ns):
    if ns.pixi:
        print(
            "--pixi is a setup_env option; run setup_env --pixi <prefixes> to move "
            "this host to pixi",
            file=sys.stderr,
        )
        return 1
    if not ns.force:
        from helao.helpers import group_scan

        try:
            live = sorted(group_scan.scan())
        except ImportError:
            print(
                "cannot check for running groups (psutil unavailable); "
                "rerun with --force if none are running",
                file=sys.stderr,
            )
            return 1
        if live:
            print(
                f"live group(s): {', '.join(live)}; stop them (helao stop <prefix>) "
                "or rerun with --force",
                file=sys.stderr,
            )
            return 1
    return HANDOFF
