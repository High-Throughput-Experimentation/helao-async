"""Dispatch for `helao <command>`. Top level is stdlib only: help, update and
switch must run in a half-updated env."""

import argparse
import importlib
import sys

from helao.cli import REPO_ROOT

# name, usage, summary, replaces, target
COMMANDS = [
    ("help", "help [<command>]", "list commands, or show one command's usage", "", ""),
    (
        "list",
        "list [--all]",
        "station configs this env was set up for",
        "",
        "helao.cli.group_ops:list_configs",
    ),
    (
        "launch",
        "launch <prefix> [extraopt] [--flags]",
        "launch an orchestration group",
        "helao.sh <prefix>, helao.bat <prefix>",
        "helao.cli.run_ops:launch",
    ),
    (
        "ipython",
        "ipython [args]",
        "IPython in the helao env",
        "hipy.bat",
        "helao.cli.run_ops:ipython",
    ),
    (
        "update",
        "update [--force]",
        "fast-forward the parent and nested deploy repos; --force discards edits first",
        "update.sh, update.bat",
        "helao.cli.git_ops:update",
    ),
    (
        "switch",
        "switch [<deploy>] <branch> [--force]",
        "switch repos to a branch, resetting it to origin",
        "switch.sh, switch.bat; reset_unstable.bat is 'switch unstable'",
        "helao.cli.git_ops:switch",
    ),
    (
        "env",
        "env update [<prefix>...] [--force] | env repin [args]",
        "update the env, or repin the env files",
        "update_env.sh, update_env.bat; python repin_envs.py",
        "helao.cli.env_ops:update",
    ),
    (
        "test",
        "test [--unit] [args]",
        "pytest sweep, or the unit gate with --unit",
        "python run_tests.py, python run_unit_tests.py",
        "helao.cli.run_ops:test",
    ),
    (
        "status",
        "status [<prefix>] [--stale] [--fetch] [--no-repos]",
        "running groups, their servers, and the checkout against origin",
        "",
        "helao.cli.group_ops:status",
    ),
    (
        "stop",
        "stop <prefix>",
        "shut a running group down",
        "",
        "helao.cli.group_ops:stop",
    ),
    (
        "logs",
        "logs [<prefix>] [--server K] [--level L] [--since T] [--grep RE] [-f]",
        "page through a group's logs",
        "",
        "helao.cli.group_ops:logs",
    ),
]
NAMES = [c[0] for c in COMMANDS]
_BY_NAME = {c[0]: c for c in COMMANDS}
PASSTHROUGH = {"launch", "ipython", "test"}
REMOVED = {
    "launch.bat": "python <repo>/launch.py <prefix>, in an env you activated yourself"
}


def help_text(command=None):
    if command:
        if command not in _BY_NAME:
            return f"helao: unknown command {command!r}\n\n" + help_text()
        _, usage, summary, replaces, _ = _BY_NAME[command]
        out = f"usage: helao {usage}\n\n{summary}\n"
        return out + (f"replaces: {replaces}\n" if replaces else "")
    width = max(len(c[0]) for c in COMMANDS)
    lines = [
        f"helao ({REPO_ROOT})",
        "usage: helao <command> [args]    helao help <command> for its options",
        "",
    ]
    for name, _, summary, replaces, _ in COMMANDS:
        lines.append(
            f"  {name:<{width}}  {summary}"
            + (f"  [was {replaces}]" if replaces else "")
        )
    lines += ["", "removed without a command:"]
    lines += [f"  {k}: {v}" for k, v in REMOVED.items()]
    return "\n".join(lines) + "\n"


def _is_config(token):
    """Whether a bare first word names a config (the deprecated `helao <prefix>`)."""
    from pathlib import Path

    if Path(token).is_file():
        return True
    stem = Path(token.replace("\\", "/")).stem
    try:
        from helao.cli.group_ops import all_configs

        return stem in {p.stem for p in all_configs()}
    except Exception:
        return False


def _call(target, *args):
    module, func = target.split(":")
    return int(getattr(importlib.import_module(module), func)(*args) or 0)


def build_parser():
    p = argparse.ArgumentParser(prog="helao")
    sub = p.add_subparsers(dest="command", required=True)

    def add(name, **kw):
        s = sub.add_parser(name, **kw)
        s.set_defaults(target=_BY_NAME[name][4])
        return s

    add("list").add_argument("--all", action="store_true")
    add("update").add_argument("--force", action="store_true")
    s = add("switch")
    s.add_argument("names", nargs="+", metavar="[deploy] branch")
    s.add_argument("--force", action="store_true")
    env = add("env")
    esub = env.add_subparsers(dest="env_command", required=True)
    eu = esub.add_parser("update", allow_abbrev=False)
    eu.add_argument("prefixes", nargs="*")
    eu.add_argument("--force", action="store_true")
    eu.add_argument("--pixi", action="store_true", help=argparse.SUPPRESS)
    esub.add_parser("repin")  # dispatched before argparse; listed for -h
    s = add("status")
    s.add_argument("prefix", nargs="?")
    s.add_argument("--stale", action="store_true")
    s.add_argument("--fetch", action="store_true", help="git fetch each repo first")
    s.add_argument("--no-repos", action="store_true", help="omit the checkout block")
    add("stop").add_argument("prefix")
    s = add("logs")
    s.add_argument("prefix", nargs="?")
    s.add_argument("--server")
    s.add_argument("--level")
    s.add_argument("--since", help="ISO time, or a span such as 30m, 2h, 1d")
    s.add_argument("--grep", help="regular expression matched against the message")
    s.add_argument("-f", "--follow", action="store_true")
    s.add_argument("--no-pager", action="store_true")
    return p


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] in ([], ["help"], ["-h"], ["--help"]):
        sys.stdout.write(help_text(argv[1] if len(argv) > 1 else None))
        return 0
    if argv[0] not in _BY_NAME:
        if argv[0].startswith("-"):
            sys.stderr.write(help_text())
            return 2
        if not _is_config(argv[0]):
            sys.stderr.write(f"helao: unknown command {argv[0]!r}\n\n" + help_text())
            return 2
        sys.stderr.write(
            f"helao: 'helao {argv[0]}' is deprecated; use 'helao launch {argv[0]}'\n"
        )
        argv = ["launch", *argv]
    if argv[0] == "launch" and {"-h", "--help"} & set(argv[1:]):
        sys.stdout.write(help_text("launch"))
        return 0
    if argv[0] in PASSTHROUGH:
        return _call(_BY_NAME[argv[0]][4], argv[1:])
    if argv[:2] == ["env", "repin"]:
        return _call("helao.cli.env_ops:repin", argv[2:])
    ns = build_parser().parse_args(argv)
    return _call(ns.target, ns)


if __name__ == "__main__":
    sys.exit(main())
