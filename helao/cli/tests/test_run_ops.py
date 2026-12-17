import sys

from helao.cli import env_ops, run_ops


def script(path, body):
    path.write_text(body, encoding="utf-8")
    return path


def test_run_script_returns_exit_code_and_restores_argv(tmp_path):
    s = script(tmp_path / "x.py", "import sys\nsys.exit(int(sys.argv[1]))\n")
    saved = list(sys.argv)
    assert run_ops.run_script(s, ["3"]) == 3
    assert sys.argv == saved
    assert run_ops.run_script(script(tmp_path / "q.py", "quit()\n"), []) == 0
    assert (
        run_ops.run_script(script(tmp_path / "m.py", "raise SystemExit('bad')\n"), [])
        == 1
    )


def test_run_script_runs_as_main_with_file(tmp_path):
    out = tmp_path / "out.txt"
    s = script(
        tmp_path / "x.py",
        "import sys\nif __name__ == '__main__':\n"
        f"    open({str(out)!r}, 'w', encoding='utf-8').write(__file__ + '|' + ' '.join(sys.argv))\n",
    )
    run_ops.run_script(s, ["a", "--b"])
    assert out.read_text(encoding="utf-8") == f"{s}|{s} a --b"


def test_launch_runs_launch_py_and_removes_leftover(tmp_path):
    out = tmp_path / "out.txt"
    script(
        tmp_path / "launch.py",
        f"import sys\nopen({str(out)!r}, 'w', encoding='utf-8').write(repr(sys.argv[1:]))\n",
    )
    (tmp_path / "helao/core/servers/__pycache__").mkdir(parents=True)
    assert run_ops.launch(["sim", "--restore"], root=tmp_path) == 0
    assert out.read_text(encoding="utf-8") == repr(["sim", "--restore"])
    assert not (tmp_path / "helao/core/servers").exists()


def test_launch_without_prefix_is_usage_error(tmp_path, capsys):
    assert run_ops.launch(["--restore"], root=tmp_path) == 2
    assert "usage: helao launch" in capsys.readouterr().err


def test_test_picks_script_and_strips_unit(tmp_path):
    out = tmp_path / "out.txt"
    for name in ("run_tests.py", "run_unit_tests.py"):
        script(
            tmp_path / name,
            f"import sys\nopen({str(out)!r}, 'w', encoding='utf-8').write({name!r} + repr(sys.argv[1:]))\n",
        )
    run_ops.test(["--filter", "cli"], root=tmp_path)
    assert out.read_text(encoding="utf-8") == "run_tests.py" + repr(["--filter", "cli"])
    run_ops.test(["--unit"], root=tmp_path)
    assert out.read_text(encoding="utf-8") == "run_unit_tests.py" + repr([])


def test_repin_passes_args(tmp_path):
    script(
        tmp_path / "repin_envs.py", "import sys\nraise SystemExit(len(sys.argv) - 1)\n"
    )
    assert env_ops.repin(["--a", "--b"], root=tmp_path) == 2


def test_launch_survives_unreadable_recorded_prefixes(tmp_path, monkeypatch, capsys):
    from helao.cli import group_ops

    def boom():
        raise RuntimeError("bad states file")

    monkeypatch.setattr(group_ops, "recorded_prefixes", boom)
    script(tmp_path / "launch.py", "pass\n")
    assert run_ops.launch(["sim"], root=tmp_path) == 0
    assert (
        "could not read recorded prefixes: bad states file" in capsys.readouterr().err
    )


def test_list_and_logs_report_unreadable_recorded_prefixes(monkeypatch, capsys):
    import argparse

    from helao.cli import group_ops

    def boom(*a):
        raise RuntimeError("bad states file")

    monkeypatch.setattr(group_ops, "recorded_configs", boom)
    monkeypatch.setattr(group_ops, "recorded_prefixes", boom)
    assert group_ops.list_configs(argparse.Namespace(all=False)) == 1
    from helao.helpers import group_scan

    monkeypatch.setattr(group_scan, "scan", lambda: {})
    ns = argparse.Namespace(
        prefix=None, server=None, level=None, since=None, grep=None, follow=False
    )
    assert group_ops.logs(ns) == 1
    assert "bad states file" in capsys.readouterr().err
