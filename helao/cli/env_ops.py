"""env update (handed back to the shell) and env repin."""

from helao.cli import REPO_ROOT


def repin(args, root=REPO_ROOT):
    from helao.cli.run_ops import run_script

    return run_script(root / "repin_envs.py", args)
