import argparse
import os
from pathlib import Path
import json
import pickle
import subprocess
from datetime import datetime, timedelta  # noqa: F401

import pytest

from helao.cli import group_ops
from helao.helpers.group_scan import Group

REAL_CONF = group_ops._conf


def states(tmp_path, monkeypatch, paths):
    f = tmp_path / "STATES" / "setup_env_prefixes.json"
    f.parent.mkdir(parents=True)
    f.write_text(json.dumps([str(p) for p in paths]), encoding="utf-8")
    monkeypatch.setenv("HELAO_STATION_PREFIXES", str(f))


@pytest.fixture(autouse=True)
def no_config_loading(monkeypatch):
    """list/status tests do not exercise config_loader."""
    monkeypatch.setattr(group_ops, "_conf", lambda token: {"root": "/data"})


def fake_repo(tmp_path):
    for dep, name in (("test", "sim"), ("test", "demo0"), ("other", "demo0")):
        p = tmp_path / "repo/helao/deploy" / dep / "configs" / f"{name}.yml"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("root: /data\nservers: {}\n", encoding="utf-8")
    return tmp_path / "repo"


def test_recorded_configs_marks_missing(tmp_path, monkeypatch):
    repo = fake_repo(tmp_path)
    sim = (repo / "helao/deploy/test/configs/sim.yml").resolve()
    gone = tmp_path / "gone.yml"
    states(tmp_path, monkeypatch, [sim, gone])
    assert group_ops.recorded_configs() == {sim: True, gone: False}
    assert group_ops.recorded_prefixes() == {"sim", "gone"}


def test_list_shows_recorded_and_disambiguates(tmp_path, monkeypatch, capsys):
    repo = fake_repo(tmp_path)
    states(
        tmp_path,
        monkeypatch,
        [(repo / "helao/deploy/other/configs/demo0.yml").resolve()],
    )
    assert group_ops.list_configs(argparse.Namespace(all=False), root=repo) == 0
    out = capsys.readouterr().out
    assert "other/demo0" in out and "sim" not in out


def test_list_all_stars_recorded(tmp_path, monkeypatch, capsys):
    repo = fake_repo(tmp_path)
    states(
        tmp_path, monkeypatch, [(repo / "helao/deploy/test/configs/sim.yml").resolve()]
    )
    group_ops.list_configs(argparse.Namespace(all=True), root=repo)
    lines = capsys.readouterr().out.splitlines()
    assert any(ln.startswith("*sim") for ln in lines)
    assert any(ln.startswith(" test/demo0") for ln in lines)


def test_list_with_nothing_recorded(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("HELAO_STATION_PREFIXES", raising=False)
    group_ops.list_configs(argparse.Namespace(all=False), root=fake_repo(tmp_path))
    assert "no station configs recorded" in capsys.readouterr().out


def test_format_group():
    g = Group("sim", "sim", {"SIM": 12, "ORCH": 11}, [])
    conf = {
        "root": "/d",
        "servers": {
            "ORCH": {"group": "orchestrator", "port": 8001},
            "SIM": {"group": "action", "port": 8002},
        },
    }
    out = group_ops.format_group(g, conf).splitlines()
    assert out[0].startswith("sim") and "detached" in out[0] and "--reconnect" in out[0]
    assert out[1].split()[:2] == ["ORCH", "orchestrator"] and ":8001" in out[1]


def test_status_exit_codes(monkeypatch, capsys):
    from helao.helpers import group_scan

    monkeypatch.setattr(group_scan, "scan", lambda: {})
    assert (
        group_ops.status(
            argparse.Namespace(prefix=None, stale=False, fetch=False, no_repos=True)
        )
        == 1
    )
    assert "no running helao groups" in capsys.readouterr().out
    monkeypatch.setattr(
        group_scan, "scan", lambda: {"sim": Group("sim", "sim", {"A": 1}, [9])}
    )
    monkeypatch.setattr(group_ops, "_conf", lambda token: {})
    assert (
        group_ops.status(
            argparse.Namespace(prefix=None, stale=False, fetch=False, no_repos=True)
        )
        == 0
    )
    assert "monitor: attached" in capsys.readouterr().out


def test_real_conf_is_silent(tmp_path, capsys):
    p = tmp_path / "x.yml"
    p.write_text("root: /x\nservers: {}\n", encoding="utf-8")
    assert REAL_CONF(p)["root"] == "/x"
    assert capsys.readouterr().out == ""


def test_config_dir_absolute_root(tmp_path, capsys):
    assert (
        group_ops.config_dir({"root": str(tmp_path)}, "STATES") == tmp_path / "STATES"
    )
    assert capsys.readouterr().err == ""


def test_config_dir_warns(tmp_path, capsys):
    group_ops.config_dir({}, "STATES", root=tmp_path)
    assert "config has no root:" in capsys.readouterr().err
    group_ops.config_dir({"root": "rel"}, "STATES", root=tmp_path)
    err = capsys.readouterr().err
    assert "relative root: rel" in err and "launcher's working directory" in err


def test_list_empty_root(tmp_path, monkeypatch, capsys):
    repo = fake_repo(tmp_path)
    states(
        tmp_path, monkeypatch, [(repo / "helao/deploy/test/configs/sim.yml").resolve()]
    )
    monkeypatch.setattr(group_ops, "_conf", lambda token: {"root": None})
    assert group_ops.list_configs(argparse.Namespace(all=False), root=repo) == 0


def test_stale(tmp_path, monkeypatch, capsys):
    from helao.helpers import group_scan

    (tmp_path / "STATES").mkdir()
    (tmp_path / "STATES" / "pids_demo0_x.pck").write_bytes(
        pickle.dumps(
            {
                "A": {"host": "h", "port": 1, "pid": 111},
                "B": {"host": "h", "port": 2, "pid": 222},
            }
        )
    )
    bad = tmp_path / "STATES" / "pids_demo0_bad.pck"
    bad.write_bytes(b"garbage")
    monkeypatch.setattr(group_ops, "_conf", lambda token: {"root": str(tmp_path)})
    monkeypatch.setattr(
        group_scan, "scan", lambda: {"demo0": Group("demo0", "demo0", {"B": 222}, [])}
    )
    group_ops._stale("other/demo0")
    out = capsys.readouterr().out
    assert "A pid 111" in out and "B pid 222" not in out
    assert "unreadable  pids_demo0_bad.pck" in out
    assert bad.read_bytes() == b"garbage"


def test_stop_unknown_prefix(monkeypatch, capsys):
    from helao.helpers import group_scan

    monkeypatch.setattr(group_scan, "scan", lambda: {})
    assert group_ops.stop(argparse.Namespace(prefix="sim")) == 1
    assert "no running group for sim" in capsys.readouterr().err


def test_stop_uses_pid_files_then_signals_leftovers(tmp_path, monkeypatch):
    from helao.helpers import group_scan

    scans = iter(
        [
            {"sim": Group("sim", "sim", {"A": 1, "B": 2}, [])},  # before
            {"sim": Group("sim", "sim", {"B": 2}, [])},  # after pid-file teardown
            {},  # after terminate
        ]
    )
    monkeypatch.setattr(group_scan, "scan", lambda: next(scans))
    states = tmp_path / "STATES"
    states.mkdir()
    (states / "pids_sim_.pck").write_bytes(b"")
    monkeypatch.setattr(group_ops, "_conf", lambda token: {"root": str(tmp_path)})
    calls = []

    class FakeLaunch:
        class Pidd:
            def __init__(self, pidFile, pidPath, configPrefix):
                calls.append(("pidd", pidFile, configPrefix))

        @staticmethod
        def shutdown_live_members(pidd, conf):
            calls.append(("shutdown",))
            return True

    monkeypatch.setattr(group_ops, "import_launch", lambda: FakeLaunch)
    monkeypatch.setattr(
        group_ops, "terminate", lambda pids: calls.append(("kill", pids)) or []
    )
    assert group_ops.stop(argparse.Namespace(prefix="sim")) == 0
    assert calls == [("pidd", "pids_sim_.pck", "sim"), ("shutdown",), ("kill", [2])]


class FakeProc:
    def __init__(self, pid, calls, denied=False, exits=True):
        self.pid, self.calls, self.denied, self.running = pid, calls, denied, True
        self.exits = exits

    def terminate(self):
        import psutil

        if self.denied:
            raise psutil.AccessDenied(self.pid)
        self.calls.append(("term", self.pid))
        if self.exits:
            self.running = False

    def is_running(self):
        return self.running


def stub_stop(monkeypatch, tmp_path, scans, procs, calls, windows=False):
    """Fake scan sequence (last item repeats), monitor procs and launch."""
    from helao.helpers import group_scan

    it = iter(scans)
    last = [scans[-1]]

    def scan():
        last[0] = next(it, last[0])
        return last[0]

    monkeypatch.setattr(group_scan, "scan", scan)
    (tmp_path / "STATES").mkdir(exist_ok=True)
    monkeypatch.setattr(group_ops, "_conf", lambda token: {"root": str(tmp_path)})
    monkeypatch.setattr(group_ops, "IS_WINDOWS", windows)
    monkeypatch.setattr(group_ops, "_procs", lambda pids: procs)
    monkeypatch.setattr(group_ops, "_wait", lambda ps, timeout: None)

    class FakeLaunch:
        class Pidd:
            def __init__(self, pidFile, pidPath, configPrefix):
                calls.append(("pidd", pidFile))

        @staticmethod
        def shutdown_live_members(pidd, conf):
            calls.append(("shutdown",))

    monkeypatch.setattr(group_ops, "import_launch", lambda: FakeLaunch)
    monkeypatch.setattr(
        group_ops, "terminate", lambda pids: calls.append(("kill", pids)) or []
    )


def run_stop():
    return group_ops.stop(argparse.Namespace(prefix="sim"))


def test_stop_through_monitor(monkeypatch, tmp_path):
    calls = []
    procs = [FakeProc(9, calls)]
    g = Group("sim", "sim", {"A": 1}, [9])
    stub_stop(monkeypatch, tmp_path, [{"sim": g}, {}], procs, calls)
    assert run_stop() == 0
    assert calls == [("term", 9)]  # no teardown, no terminate


def test_stop_monitor_ignores_sigterm(monkeypatch, tmp_path):
    calls = []
    procs = [FakeProc(9, calls, exits=False)]
    g = Group("sim", "sim", {}, [9])  # servers gone, launcher still up
    stub_stop(monkeypatch, tmp_path, [{"sim": g}, {"sim": g}], procs, calls)
    assert run_stop() == 0
    assert calls == [("term", 9), ("kill", [9])]


def test_stop_monitor_does_not_finish(monkeypatch, tmp_path):
    calls = []
    procs = [FakeProc(9, calls, exits=False)]
    g = Group("sim", "sim", {"A": 1}, [9])
    (tmp_path / "STATES").mkdir()
    (tmp_path / "STATES" / "pids_sim_.pck").write_bytes(b"")
    scans = [{"sim": g}, {"sim": g}, {"sim": g}, {}]
    stub_stop(monkeypatch, tmp_path, scans, procs, calls)
    assert run_stop() == 0
    assert calls == [
        ("term", 9),
        ("pidd", "pids_sim_.pck"),
        ("shutdown",),
        ("kill", [1]),
        ("kill", [9]),
    ]


def test_stop_access_denied(monkeypatch, tmp_path, capsys):
    calls = []
    procs = [FakeProc(9, calls, denied=True), FakeProc(8, calls)]
    g = Group("sim", "sim", {}, [9, 8])
    stub_stop(monkeypatch, tmp_path, [{"sim": g}, {}], procs, calls)
    assert run_stop() == 1
    assert ("term", 8) in calls  # the second monitor is still signalled
    assert "access denied for pid [9]" in capsys.readouterr().err


def test_terminate_access_denied(monkeypatch):
    import psutil

    class P:
        def __init__(self, pid):
            self.pid = pid

        def terminate(self):
            if self.pid == 1:
                raise psutil.AccessDenied(1)

        def kill(self):
            raise psutil.NoSuchProcess(self.pid)

    monkeypatch.setattr(psutil, "Process", P)
    monkeypatch.setattr(psutil, "wait_procs", lambda ps, timeout: ([], list(ps)))
    assert group_ops.terminate([1, 2]) == [1]


def test_stop_windows_tears_down_before_terminating_monitor(monkeypatch, tmp_path):
    calls = []
    procs = [FakeProc(9, calls)]
    g = Group("sim", "sim", {"A": 1}, [9])
    (tmp_path / "STATES").mkdir()
    (tmp_path / "STATES" / "pids_sim_.pck").write_bytes(b"")
    stub_stop(monkeypatch, tmp_path, [{"sim": g}, {}], procs, calls, windows=True)
    procs[0].running = True
    assert run_stop() == 0
    assert calls == [("pidd", "pids_sim_.pck"), ("shutdown",), ("kill", [9])]


def test_stop_leaves_other_groups_pid_files(monkeypatch, tmp_path):
    calls = []
    g = Group("sim", "sim", {"A": 1}, [])
    (tmp_path / "STATES").mkdir()
    for name in ("pids_sim_.pck", "pids_sim_nolive.pck", "pids_sim_x_.pck"):
        (tmp_path / "STATES" / name).write_bytes(b"")
    stub_stop(monkeypatch, tmp_path, [{"sim": g}, {}], [], calls)
    assert run_stop() == 0
    pidds = [c[1] for c in calls if c[0] == "pidd"]
    assert pidds == ["pids_sim_.pck", "pids_sim_nolive.pck"]


import gzip
from datetime import datetime, timedelta, timezone


def rec(ts, level="INFO", server="ORCH", msg="hello"):
    return {"ts": ts, "level": level, "server": server, "logger": "x", "msg": msg}


def test_parse_since():
    now = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    assert group_ops.parse_since("30m", now) == now - timedelta(minutes=30)
    assert group_ops.parse_since("2d", now) == now - timedelta(days=2)
    assert group_ops.parse_since("2026-12-17T10:00:00+00:00", now) == now - timedelta(
        hours=2
    )


def test_make_filter():
    t = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    keep = group_ops.make_filter(server="ORCH", level="warning", since=t, grep="mot.r")
    assert keep(rec(t, "ERROR", msg="motor stall"))
    assert not keep(rec(t, "INFO", msg="motor stall"))
    assert not keep(rec(t, "ERROR", server="SIM", msg="motor stall"))
    assert not keep(rec(t - timedelta(seconds=1), "ERROR", msg="motor stall"))
    assert not keep(rec(t, "ERROR", msg="pump"))
    assert group_ops.make_filter(None, None, None, None)(rec(t))


def test_format_record_colours_only_non_info():
    t = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
    assert "\x1b[" not in group_ops.format_record(rec(t), color=True)
    line = group_ops.format_record(rec(t, "ERROR"), color=True)
    assert line.startswith("\x1b[38;2;") and line.endswith("\x1b[0m") and "ORCH" in line
    assert "\x1b[" not in group_ops.format_record(rec(t, "ERROR"), color=False)


def test_logs_skips_ledger_and_reads_gz(tmp_path, monkeypatch, capsys):
    from helao.helpers import group_scan

    logdir = tmp_path / "LOGS"
    logdir.mkdir()
    line = '{"ts": "2026-12-17T12:00:00+00:00", "level": "INFO", "server": "ORCH", "logger": "x", "pid": 1, "seq": %d, "msg": "%s"}\n'
    with gzip.open(
        logdir / "helao_sim_20261217T115900.jsonl.gz", "wt", encoding="utf-8"
    ) as f:
        f.write(line % (1, "from-gz"))
    (logdir / "artifacts_sim.jsonl").write_text(
        line % (2, "from-ledger"), encoding="utf-8"
    )
    monkeypatch.setattr(group_scan, "scan", lambda: {})
    monkeypatch.setattr(group_ops, "_conf", lambda token: {"root": str(tmp_path)})
    ns = argparse.Namespace(
        prefix="sim",
        server=None,
        level=None,
        since=None,
        grep=None,
        follow=False,
        no_pager=True,
    )
    assert group_ops.logs(ns) == 0
    out = capsys.readouterr().out
    assert "from-gz" in out and "from-ledger" not in out


def test_tail_new_reads_only_appended_complete_lines(tmp_path):
    f = tmp_path / "helao_sim.jsonl"
    f.write_text(
        '{"ts": "2026-12-17T12:00:00+00:00", "msg": "old"}\n', encoding="utf-8"
    )
    offsets = {}
    group_ops.tail_new(tmp_path, offsets, start_at_end=True)
    with open(f, "a", encoding="utf-8") as fh:
        fh.write('{"ts": "2026-12-17T12:00:01+00:00", "msg": "new"}\n{"ts": "2026')
    got = group_ops.tail_new(tmp_path, offsets)
    assert [r["msg"] for r in got] == ["new"]


def test_find_pager_prefers_env(monkeypatch):
    monkeypatch.setenv("PAGER", "most")
    assert group_ops.find_pager() == ["most"]


def _jl(i):
    return '{"ts": "2026-12-17T12:00:00+00:00", "msg": "m%d"}\n' % i


def test_tail_new_follows_rotation_by_inode(tmp_path):
    live = tmp_path / "helao_sim.jsonl"
    live.write_text("".join(_jl(i) for i in range(1000)), encoding="utf-8")
    offsets = {}
    group_ops.tail_new(tmp_path, offsets, start_at_end=True)
    with open(live, "a", encoding="utf-8") as fh:
        fh.write(_jl(1000))
    live.rename(tmp_path / "helao_sim_20261217T120000.jsonl")
    live.write_text(_jl(1001), encoding="utf-8")
    got = group_ops.tail_new(tmp_path, offsets)
    assert sorted(r["msg"] for r in got) == ["m1000", "m1001"]


def test_find_pager_splits_and_survives_missing_git(monkeypatch):
    monkeypatch.setenv("PAGER", "less -S")
    assert group_ops.find_pager() == ["less", "-S"]
    monkeypatch.delenv("PAGER")
    monkeypatch.setattr(group_ops.shutil, "which", lambda name: None)
    monkeypatch.setattr(group_ops.os, "name", "nt")

    def nogit(*a, **k):
        raise FileNotFoundError("git")

    monkeypatch.setattr(group_ops.subprocess, "run", nogit)
    assert group_ops.find_pager() is None


def _ns(**kw):
    d = dict(
        prefix="sim",
        server=None,
        level=None,
        since=None,
        grep=None,
        follow=False,
        no_pager=True,
    )
    d.update(kw)
    return argparse.Namespace(**d)


def test_logs_bad_arguments_rc2(tmp_path, monkeypatch, capsys):
    from helao.helpers import group_scan

    monkeypatch.setattr(group_scan, "scan", lambda: {})
    for bad in ({"level": "foo"}, {"since": "yesterdayish"}, {"grep": "("}):
        assert group_ops.logs(_ns(**bad)) == 2
    assert "Traceback" not in capsys.readouterr().err


def test_logs_since_passes_min_mtime(tmp_path, monkeypatch, capsys):
    import os
    import time

    from helao.helpers import group_scan

    logdir = tmp_path / "LOGS"
    logdir.mkdir()
    old = logdir / "helao_sim_20200101T000000.jsonl"
    old.write_text(_jl(1).replace("12:00:00", "12:00:00"), encoding="utf-8")
    os.utime(old, (1, 1))
    monkeypatch.setattr(group_scan, "scan", lambda: {})
    monkeypatch.setattr(group_ops, "_conf", lambda token: {"root": str(tmp_path)})
    seen = {}
    from helao.helpers import log_jsonl

    real = log_jsonl.read_logs

    def spy(d, *a, **k):
        seen.update(k)
        return real(d, *a, **k)

    monkeypatch.setattr(log_jsonl, "read_logs", spy)
    assert group_ops.logs(_ns(since="1h")) == 0
    assert seen.get("min_mtime", 0) > time.time() - 7200


def test_logs_pager_missing_falls_back_to_pydoc(tmp_path, monkeypatch, capsys):
    from helao.helpers import group_scan

    logdir = tmp_path / "LOGS"
    logdir.mkdir()
    (logdir / "helao_sim.jsonl").write_text(
        '{"ts": "2026-12-17T12:00:00+00:00", "level": "INFO", "server": "S", '
        '"logger": "x", "pid": 1, "seq": 1, "msg": "hi"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(group_scan, "scan", lambda: {})
    monkeypatch.setattr(group_ops, "_conf", lambda token: {"root": str(tmp_path)})
    monkeypatch.setattr(group_ops.sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(group_ops, "find_pager", lambda: ["nonexistent-pager"])
    shown = []
    import pydoc

    monkeypatch.setattr(pydoc, "pager", lambda text: shown.append(text))
    assert group_ops.logs(_ns(no_pager=False)) == 0
    assert "hi" in shown[0]


_ONE = (
    '{"ts": "2026-12-17T12:00:00+00:00", "level": "INFO", "server": "S", '
    '"logger": "x", "pid": 1, "seq": %d, "msg": "%s"}\n'
)


def _tty_setup(tmp_path, monkeypatch):
    from helao.helpers import group_scan

    logdir = tmp_path / "LOGS"
    logdir.mkdir(exist_ok=True)
    (logdir / "helao_sim.jsonl").write_text(_ONE % (1, "first"), encoding="utf-8")
    monkeypatch.setattr(group_scan, "scan", lambda: {})
    monkeypatch.setattr(group_ops, "_conf", lambda token: {"root": str(tmp_path)})
    return logdir


def test_follow_prints_record_written_during_history_load_once(
    tmp_path, monkeypatch, capsys
):
    from helao.helpers import log_jsonl

    logdir = _tty_setup(tmp_path, monkeypatch)
    real = log_jsonl.read_logs

    def spy(d, *a, **k):  # a record lands after the offset snapshot, before the read
        with open(logdir / "helao_sim.jsonl", "a", encoding="utf-8") as fh:
            fh.write(_ONE % (2, "during-load"))
        return real(d, *a, **k)

    def stop(_):
        raise KeyboardInterrupt

    monkeypatch.setattr(log_jsonl, "read_logs", spy)
    monkeypatch.setattr(group_ops.time, "sleep", stop)
    assert group_ops.logs(_ns(follow=True)) == 0
    out = capsys.readouterr().out
    assert out.count("during-load") == 1 and out.count("first") == 1


def test_logs_pager_pipe_oserror_is_a_clean_quit(tmp_path, monkeypatch):
    _tty_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(group_ops.sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(group_ops, "find_pager", lambda: ["fakepager"])

    class Pipe:
        def write(self, text):
            raise OSError(22, "EINVAL")

        def flush(self):
            pass

        def close(self):
            raise OSError(22, "EINVAL")

    class Proc:
        stdin = Pipe()

        def poll(self):
            return None

        def wait(self):
            return 0

    monkeypatch.setattr(group_ops.subprocess, "Popen", lambda *a, **k: Proc())
    assert group_ops.logs(_ns(no_pager=False)) == 0


def test_find_pager_strips_windows_quotes(monkeypatch):
    monkeypatch.setenv("PAGER", '"C:\\Program Files\\less.exe" -S')
    monkeypatch.setattr(group_ops.os, "name", "nt")
    assert group_ops.find_pager() == ["C:\\Program Files\\less.exe", "-S"]


def test_tail_new_falls_back_to_path_when_inode_is_zero(tmp_path, monkeypatch):
    f = tmp_path / "helao_sim.jsonl"
    f.write_text(_jl(0), encoding="utf-8")
    real = Path.stat

    def zero_ino(self, *a, **k):
        st = real(self, *a, **k)
        return os.stat_result(
            (
                st.st_mode,
                0,
                st.st_dev,
                st.st_nlink,
                st.st_uid,
                st.st_gid,
                st.st_size,
                int(st.st_atime),
                int(st.st_mtime),
                int(st.st_ctime),
            )
        )

    monkeypatch.setattr(Path, "stat", zero_ino)
    offsets = {}
    group_ops.tail_new(tmp_path, offsets, start_at_end=True)
    assert list(offsets) == [f]
    with open(f, "a", encoding="utf-8") as fh:
        fh.write(_jl(1))
    assert [r["msg"] for r in group_ops.tail_new(tmp_path, offsets)] == ["m1"]


from helao.cli.tests.test_git_ops import (
    git_identity,
    make_origin,
    sh,
)  # noqa: F401,E402


def test_status_prints_checkout_block(monkeypatch, capsys):
    from helao.helpers import group_scan

    monkeypatch.setattr(group_scan, "scan", lambda: {})
    monkeypatch.setattr(
        group_ops, "checkout_block", lambda root, fetch=False: f"CHECKOUT {fetch}"
    )
    ns = argparse.Namespace(prefix=None, stale=False, fetch=True, no_repos=False)
    assert group_ops.status(ns) == 1  # exit code unchanged with no group
    assert "CHECKOUT True" in capsys.readouterr().out
    ns.no_repos = True
    group_ops.status(ns)
    assert "CHECKOUT" not in capsys.readouterr().out


@pytest.fixture
def checkout(tmp_path):
    bare, _ = make_origin(tmp_path, "parent", {"a.txt": "a\n"})
    root = tmp_path / "root"
    subprocess.run(["git", "clone", "-q", str(bare), str(root)], check=True)
    nbare, _ = make_origin(tmp_path, "dep", {"b.txt": "b\n"})
    nested = root / "helao" / "deploy" / "dep"
    subprocess.run(["git", "clone", "-q", str(nbare), str(nested)], check=True)
    return root, nested


def test_checkout_block_never_fetched_then_fetched(checkout):
    root, _ = checkout
    out = group_ops.checkout_block(root)
    assert out.splitlines()[0] == f"checkout {root}  (never fetched)"
    out = group_ops.checkout_block(root, fetch=True)
    head, *rows = out.splitlines()
    assert head.startswith(f"checkout {root}  (fetched ") and "0 min ago" in head
    assert [r.split()[0] for r in rows] == ["root", "dep"]
    assert all(r.rstrip().endswith("up to date") for r in rows)
    assert all("main" in r and "origin/main" in r for r in rows)


def test_checkout_block_fetch_failure_one_line(checkout):
    root, nested = checkout
    sh(nested, "remote", "set-url", "origin", str(root.parent / "missing.git"))
    lines = group_ops.checkout_block(root, fetch=True).splitlines()
    assert sum("dep: fetch failed:" in ln for ln in lines) == 1
    assert not any(ln.endswith("and the repository exists.") for ln in lines)


def test_checkout_block_without_git(checkout, monkeypatch):
    root, _ = checkout
    monkeypatch.setenv("PATH", "")
    lines = group_ops.checkout_block(root).splitlines()
    assert lines[0].endswith("(never fetched)")
    assert all("unknown (" in ln for ln in lines[1:]) and len(lines) == 3


def test_ago():
    assert group_ops._ago(30) == "0 min ago"
    assert group_ops._ago(7 * 60) == "7 min ago"
    assert group_ops._ago(3 * 3600) == "3 h ago"
    assert group_ops._ago(3 * 86400) == "3 d ago"
