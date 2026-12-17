import pytest

from helao.cli import __main__ as cli

DELETED = [
    "update.sh",
    "update.bat",
    "switch.sh",
    "switch.bat",
    "reset_unstable.bat",
    "hipy.bat",
    "launch.bat",
    "update_env.sh",
    "update_env.bat",
]


def test_help_lists_every_command_and_every_deleted_script(capsys):
    assert cli.main([]) == 0
    out = capsys.readouterr().out
    for name in cli.NAMES:
        assert f"  {name}" in out
    for script in DELETED:
        assert script in out
    assert str(cli.REPO_ROOT) in out


def test_help_word_and_bare_are_the_same(capsys):
    cli.main([])
    bare = capsys.readouterr().out
    cli.main(["help"])
    assert capsys.readouterr().out == bare


def test_help_for_one_command(capsys):
    assert cli.main(["help", "switch"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("usage: helao switch")
    assert "reset_unstable.bat" in out


def test_every_argparse_command_has_a_parser():
    sub = next(a for a in cli.build_parser()._actions if a.dest == "command")
    passthrough = {"help", "launch", "ipython", "test"}
    assert set(sub.choices) == set(cli.NAMES) - passthrough


def test_unknown_first_word_is_a_deprecated_launch(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(cli, "_call", lambda target, *a: seen.append((target, a)) or 0)
    assert cli.main(["demo1", "--restore"]) == 0
    assert seen == [("helao.cli.run_ops:launch", (["demo1", "--restore"],))]
    assert "deprecated" in capsys.readouterr().err


def test_env_repin_is_passthrough(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "_call", lambda target, *a: seen.append((target, a)) or 0)
    cli.main(["env", "repin", "--dry-run"])
    assert seen == [("helao.cli.env_ops:repin", (["--dry-run"],))]


def test_switch_parses_one_or_two_names(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "_call", lambda target, ns: seen.append(ns) or 0)
    cli.main(["switch", "hte", "unstable", "--force"])
    assert seen[0].names == ["hte", "unstable"] and seen[0].force


def test_leading_dash_is_a_usage_error(capsys):
    assert cli.main(["--bogus"]) == 2


def test_cli_modules_import_only_stdlib_at_top():
    import ast
    import sys
    from pathlib import Path

    def top_level(body):
        for node in body:
            yield node
            if isinstance(node, ast.If):
                yield from top_level(node.body + node.orelse)
            elif isinstance(node, ast.Try):
                yield from top_level(
                    node.body
                    + node.orelse
                    + node.finalbody
                    + [n for h in node.handlers for n in h.body]
                )

    def ok(name):
        return (
            name.split(".")[0] in sys.stdlib_module_names
            or name == "helao.cli"
            or name.startswith("helao.cli.")
        )

    for path in (Path(cli.__file__).parent).glob("*.py"):
        for node in top_level(ast.parse(path.read_text(encoding="utf-8")).body):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                names = [node.module]
            else:
                continue
            for n in names:
                assert ok(n), f"{path.name}: top-level import {n}"


def test_env_update_rejects_abbreviated_flags():
    # the shell wrappers only drop an exact --force
    with pytest.raises(SystemExit) as e:
        cli.main(["env", "update", "--for"])
    assert e.value.code == 2
