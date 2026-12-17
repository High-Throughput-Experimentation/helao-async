"""Running helao groups, found from process command lines (no pid files).

Servers run as ``python -u <fast|bokeh|reflex>_launcher.py <config> <server_key>``
(launch.py); the monitor as ``python launch.py <config> ...`` or
``python -m helao.cli [launch] <config> ...``."""

import os
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

LAUNCHER_SCRIPTS = ("fast_launcher.py", "bokeh_launcher.py", "reflex_launcher.py")


def _name(token):
    return PurePosixPath(token.replace("\\", "/")).name


_PYTHON = re.compile(r"python(w)?(\d+(\.\d+)*)?(\.exe)?", re.IGNORECASE)


def config_prefix(token):
    """Prefix of a config token: basename minus its final extension, as launch.py derives it."""
    return os.path.splitext(_name(token))[0]


def parse_server_cmdline(cmdline):
    if not cmdline or not _PYTHON.fullmatch(_name(cmdline[0])):
        return None  # an editor or pager with a launcher script as an argument
    for i, arg in enumerate(cmdline):
        if _name(arg) in LAUNCHER_SCRIPTS and len(cmdline) > i + 2:
            return config_prefix(cmdline[i + 1]), cmdline[i + 2], cmdline[i + 1]
    return None


def parse_monitor_cmdline(cmdline):
    if not cmdline or not _PYTHON.fullmatch(_name(cmdline[0])):
        return None  # an editor or pager with launch.py as an argument
    for i, arg in enumerate(cmdline):
        if _name(arg) == "launch.py":
            rest = [a for a in cmdline[i + 1 :] if not a.startswith("-")]
        elif arg == "helao.cli" and i and cmdline[i - 1] == "-m":
            rest = [a for a in cmdline[i + 1 :] if not a.startswith("-")]
            if rest[:1] == ["launch"]:
                rest = rest[1:]
        else:
            continue
        return config_prefix(rest[0]) if rest else None
    return None


@dataclass
class Group:
    prefix: str
    config: str  # config token as passed to the launchers (bare prefix or path)
    servers: dict = field(default_factory=dict)  # server_key -> pid
    monitors: list = field(default_factory=list)  # launcher monitor pids


def scan():
    import psutil

    groups, monitors = {}, []
    for proc in psutil.process_iter(["pid", "cmdline", "status"]):
        info = proc.info
        cmd = info.get("cmdline") or []
        if info.get("status") == psutil.STATUS_ZOMBIE:
            continue
        hit = parse_server_cmdline(cmd)
        if hit:
            prefix, key, token = hit
            groups.setdefault(prefix, Group(prefix, token)).servers[key] = info["pid"]
            continue
        prefix = parse_monitor_cmdline(cmd)
        if prefix:
            monitors.append((prefix, info["pid"]))
    for prefix, pid in monitors:
        if prefix in groups:
            groups[prefix].monitors.append(pid)
    return groups
