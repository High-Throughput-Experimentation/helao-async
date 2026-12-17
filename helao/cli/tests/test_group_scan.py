from helao.helpers import group_scan as gs


def test_parse_server_cmdline():
    assert gs.parse_server_cmdline(
        ["python", "-u", "fast_launcher.py", "sim", "ORCH"]
    ) == ("sim", "ORCH", "sim")


def test_parse_server_cmdline_windows_path():
    cmd = [
        r"C:\envs\helao\python.exe",
        "-u",
        "bokeh_launcher.py",
        r"C:\helao-async\helao\deploy\test\configs\sim.yml",
        "LIVE",
    ]
    assert gs.parse_server_cmdline(cmd)[:2] == ("sim", "LIVE")


def test_parse_server_cmdline_rejects_others():
    assert gs.parse_server_cmdline(["python", "launch.py", "sim"]) is None
    assert gs.parse_server_cmdline(["python", "-u", "fast_launcher.py", "sim"]) is None
    assert gs.parse_server_cmdline(["vim", "my_fast_launcher.py.bak", "a", "b"]) is None


def test_parse_monitor_cmdline():
    assert (
        gs.parse_monitor_cmdline(
            ["python", "/r/launch.py", "sim", "nolive", "--restore"]
        )
        == "sim"
    )
    assert (
        gs.parse_monitor_cmdline(["python", "-m", "helao.cli", "launch", "sim"])
        == "sim"
    )
    assert gs.parse_monitor_cmdline(["python", "-m", "helao.cli", "sim"]) == "sim"
    assert (
        gs.parse_monitor_cmdline(["python", "-u", "fast_launcher.py", "sim", "X"])
        is None
    )
    assert gs.parse_monitor_cmdline(["python", "-m", "helao.cli"]) is None


def test_scan_groups_servers_and_monitors(monkeypatch):
    class P:
        def __init__(self, pid, cmd, status="running"):
            self.info = {"pid": pid, "cmdline": cmd, "status": status}

    procs = [
        P(1, ["python", "-m", "helao.cli", "launch", "sim"]),
        P(2, ["python", "-u", "fast_launcher.py", "sim", "ORCH"]),
        P(3, ["python", "-u", "fast_launcher.py", "sim", "SIM"]),
        P(4, ["python", "-u", "fast_launcher.py", "demo0", "ORCH"], status="zombie"),
        P(5, None),
        P(6, ["python", "-m", "helao.cli", "status"]),
    ]
    import psutil

    monkeypatch.setattr(psutil, "process_iter", lambda attrs: iter(procs))
    groups = gs.scan()
    assert list(groups) == ["sim"]
    assert groups["sim"].servers == {"ORCH": 2, "SIM": 3}
    assert groups["sim"].monitors == [1]


def test_parse_monitor_cmdline_needs_python_argv0():
    assert gs.parse_monitor_cmdline(["vim", "launch.py", "configs/sim.yml"]) is None
    assert gs.parse_monitor_cmdline(["less", "-m", "helao.cli", "sim"]) is None
    for exe in ("python3.14", r"C:\envs\helao\pythonw.exe", "/usr/bin/python3"):
        assert gs.parse_monitor_cmdline([exe, "launch.py", "sim"]) == "sim"


def test_parse_server_cmdline_needs_python_argv0():
    assert (
        gs.parse_server_cmdline(["vim", "fast_launcher.py", "sim", "launch.py"]) is None
    )
    for exe in ("python3.14", r"C:\envs\helao\python.exe", "/usr/bin/python3"):
        assert gs.parse_server_cmdline([exe, "-u", "fast_launcher.py", "sim", "K"])[
            :2
        ] == (
            "sim",
            "K",
        )


def test_parse_monitor_cmdline_python_dash_p_and_windows_exe():
    assert (
        gs.parse_monitor_cmdline(["python", "-P", "-m", "helao.cli", "launch", "sim"])
        == "sim"
    )
    assert (
        gs.parse_monitor_cmdline(
            [r"C:\envs\helao\python.exe", "-P", "-m", "helao.cli", "launch", "sim"]
        )
        == "sim"
    )
