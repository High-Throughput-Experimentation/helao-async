"""list, status, stop and logs."""

import contextlib
import io
import os
import pickle
import sys
import time
from collections import Counter
from pathlib import Path

from helao.cli import REPO_ROOT


def recorded_configs():
    """{config path: exists} from every states file HELAO_STATION_PREFIXES names."""
    import helao_env

    out = {}
    for states in helao_env._existing_states_files(os.environ):
        for p in helao_env._load_states(states):
            out[Path(p)] = Path(p).is_file()
    return dict(sorted(out.items()))


def recorded_prefixes():
    return {p.stem for p in recorded_configs()}


def all_configs(root=REPO_ROOT):
    return sorted(
        p.resolve()
        for p in (root / "helao" / "deploy").glob("*/configs/*")
        if p.suffix in (".yml", ".yaml", ".py") and p.name != "__init__.py"
    )


def _conf(token):
    from helao.helpers.config_loader import read_config

    try:
        with contextlib.redirect_stdout(io.StringIO()):
            return read_config(str(token))
    except Exception as exc:  # a broken config must not hide the rest
        print(f"helao: cannot read config {token}: {exc}", file=sys.stderr)
        return {}


def config_dir(conf, name, root=REPO_ROOT):
    conf_root = conf.get("root") or ""
    path = (root / conf_root).resolve() / name
    if not conf_root:
        print(f"helao: config has no root:; looking under {path}", file=sys.stderr)
    elif not Path(conf_root).is_absolute():
        print(
            f"helao: relative root: {conf_root} resolved against {REPO_ROOT}; "
            "launch.py resolves it against the launcher's working directory",
            file=sys.stderr,
        )
    return path


def list_configs(ns, root=REPO_ROOT):
    recorded = recorded_configs()
    configs = all_configs(root) if ns.all else list(recorded)
    if not configs:
        print(
            "no station configs recorded (base env only); run helao env update <prefix>"
        )
        return 0
    stems = Counter(p.stem for p in all_configs(root))
    for p in configs:
        name = p.stem if stems[p.stem] < 2 else f"{p.parents[1].name}/{p.stem}"
        mark = ("*" if p in recorded else " ") if ns.all else ""
        if p in recorded and not recorded[p]:
            print(f"{mark}{name:<28} missing  {p}")
            continue
        conf_root = _conf(p).get("root") or ""
        print(f"{mark}{name:<28} {p.parents[1].name:<10} {conf_root:<28} {p}")
    return 0


def format_group(g, conf):
    servers = conf.get("servers") or {}
    monitor = (
        "attached" if g.monitors else f"detached (helao launch {g.prefix} --reconnect)"
    )
    lines = [f"{g.prefix}  monitor: {monitor}  root: {conf.get('root', '?')}"]
    for key, pid in sorted(g.servers.items()):
        s = servers.get(key) or {}
        lines.append(
            f"  {key:<16} {s.get('group', '?'):<13} pid {pid:<8} :{s.get('port', '?')}"
        )
    return "\n".join(lines)


def import_launch():
    import logging

    import launch

    if launch.LAUNCH_LOGGER is None:
        log = logging.getLogger("helao.cli")
        if not log.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(message)s"))
            log.addHandler(handler)
            log.setLevel(logging.INFO)
        launch.LAUNCH_LOGGER = log
    return launch


def _stale(token):
    """Pid-file entries whose pid is not a running server of this prefix."""
    from helao.helpers import group_scan

    prefix = Path(token).stem
    g = group_scan.scan().get(prefix)
    live = set(g.servers.values()) if g else set()
    states = config_dir(_conf(token), "STATES")
    for pck in sorted(states.glob(f"pids_{prefix}_*.pck")):
        try:
            with open(pck, "rb") as f:
                d = pickle.load(f)
            entries = list(d.items())
        except Exception:
            print(f"  unreadable  {pck.name}")
            continue
        for key, entry in entries:
            pid = entry.get("pid") if isinstance(entry, dict) else None
            if pid not in live:
                print(f"  stale  {pck.name}: {key} pid {pid if pid else '?'}")


def status(ns):
    from helao.helpers import group_scan

    groups = group_scan.scan()
    if ns.prefix:
        groups = {k: v for k, v in groups.items() if k == Path(ns.prefix).stem}
    for g in groups.values():
        print(format_group(g, _conf(g.config)))
    if not groups:
        print("no running helao groups" + (f" for {ns.prefix}" if ns.prefix else ""))
    if ns.stale:
        if not ns.prefix:
            print("helao: --stale needs a prefix", file=sys.stderr)
            return 2
        _stale(ns.prefix)
    return 0 if groups else 1


def terminate(pids):
    import psutil

    procs = []
    for pid in pids:
        try:
            p = psutil.Process(pid)
            p.terminate()
            procs.append(p)
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(procs, timeout=7.0)  # Pidd.GRACEFUL_WAIT
    for p in alive:
        p.kill()
    psutil.wait_procs(alive, timeout=3.0)  # Pidd.FORCE_WAIT


STOP_WAIT_SECONDS = 60


def _signal_term(pid):
    import psutil

    try:
        psutil.Process(pid).terminate()
    except psutil.NoSuchProcess:
        pass


def _alive(pid):
    import psutil

    return psutil.pid_exists(pid)


def stop(ns):
    from helao.helpers import group_scan

    prefix = Path(ns.prefix.replace("\\", "/")).stem
    g = group_scan.scan().get(prefix)
    if not g:
        print(f"no running group for {prefix} (helao status)", file=sys.stderr)
        return 1
    monitors = list(g.monitors)
    left = g
    if monitors:
        # SIGTERM to the launcher runs its own ordered shutdown, like CTRL-x
        print(f"stopping {prefix} through its launcher (pid {monitors})")
        for pid in monitors:
            _signal_term(pid)
        for _ in range(int(STOP_WAIT_SECONDS)):
            left = group_scan.scan().get(prefix)
            if not left:
                break
            time.sleep(1)
    if left and left.servers:
        conf = _conf(g.config)
        states = config_dir(conf, "STATES")
        launch = import_launch()
        # Pidd(configPrefix=prefix) only acts on members whose cmdline names this
        # prefix, so the glob also matching pids_<prefix>_x_*.pck is harmless.
        for pck in sorted(states.glob(f"pids_{prefix}_*.pck")):
            pidd = launch.Pidd(
                pidFile=pck.name, pidPath=str(states), configPrefix=prefix
            )
            launch.shutdown_live_members(pidd, conf)
        left = group_scan.scan().get(prefix)
        if left:  # pid file lost or stale: signal what the scan still finds
            terminate(list(left.servers.values()))
            left = group_scan.scan().get(prefix)
    survivors = [pid for pid in monitors if _alive(pid)]
    if survivors:
        terminate(survivors)
    if left and left.servers:
        print(f"could not stop {sorted(left.servers)}", file=sys.stderr)
        return 1
    print(f"stopped {prefix}")
    return 0
