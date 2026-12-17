"""list, status, stop and logs."""

import contextlib
import io
import json
import os
import pickle
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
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
    try:
        recorded = recorded_configs()
    except Exception as exc:
        print(f"helao list: cannot read recorded prefixes: {exc}", file=sys.stderr)
        return 1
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


def _ago(seconds: float) -> str:
    m = int(seconds // 60)
    if m < 60:
        return f"{m} min ago"
    if m < 48 * 60:
        return f"{m // 60} h ago"
    return f"{m // 1440} d ago"


def checkout_block(root, fetch=False, now=None) -> str:
    """This checkout's repos against origin, for ``helao status``."""
    from helao.helpers import version_info as vi

    repos = vi.discover_git_repos(str(root))
    lines = []
    if fetch:
        for r in repos:
            err = vi.fetch_repo(r)
            if err:
                lines.append(f"  {Path(r).name}: fetch failed: {err}")
    states = {Path(r).name: vi.upstream_state(r) for r in repos}
    times = [s["fetched_at"] for s in states.values()]
    if not times or None in times:
        when = "never fetched"
    else:
        oldest = min(datetime.fromisoformat(t) for t in times).astimezone()
        now = now or datetime.now().astimezone()
        fmt = "%H:%M" if oldest.date() == now.date() else "%Y-%m-%d %H:%M"
        when = f"fetched {oldest:{fmt}}, {_ago((now - oldest).total_seconds())}"
    width = max((len(n) for n in states), default=0)
    rows = [
        f"  {n:<{width}}  {s['branch'] or '-':<12} {s['upstream'] or '-':<20} "
        f"{vi.upstream_text(s)}"
        for n, s in states.items()
    ]
    return "\n".join([f"checkout {root}  ({when})", *lines, *rows])


def status(ns):
    from helao.helpers import group_scan

    groups = group_scan.scan()
    if ns.prefix:
        groups = {k: v for k, v in groups.items() if k == Path(ns.prefix).stem}
    for g in groups.values():
        print(format_group(g, _conf(g.config)))
    if not groups:
        print("no running helao groups" + (f" for {ns.prefix}" if ns.prefix else ""))
    if not ns.no_repos:
        print(checkout_block(REPO_ROOT, fetch=ns.fetch))
    if ns.stale:
        if not ns.prefix:
            print("helao: --stale needs a prefix", file=sys.stderr)
            return 2
        _stale(ns.prefix)
    return 0 if groups else 1


def terminate(pids):
    """SIGTERM, then kill after a grace period. Returns the pids it was denied."""
    import psutil

    procs, denied = [], []
    for pid in pids:
        try:
            p = psutil.Process(pid)
            p.terminate()
            procs.append(p)
        except psutil.NoSuchProcess:
            pass
        except psutil.AccessDenied:
            denied.append(pid)
    _, alive = psutil.wait_procs(procs, timeout=7.0)  # Pidd.GRACEFUL_WAIT
    for p in alive:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass
        except psutil.AccessDenied:
            denied.append(p.pid)
    psutil.wait_procs(alive, timeout=3.0)  # Pidd.FORCE_WAIT
    return denied


# The launcher's worst-case teardown: two 30 s /shutdown sweeps plus Pidd.close.
STOP_WAIT_SECONDS = 180
IS_WINDOWS = os.name == "nt"
# pids_<prefix>_<extraopt>.pck, for every extraopt launch.py acts on
EXTRAOPTS = ("", "liveonly", "gpvis", "nolive", "actionvis")


def _procs(pids):
    import psutil

    out = []
    for pid in pids:
        try:
            out.append(psutil.Process(pid))
        except psutil.NoSuchProcess:
            pass
    return out


def _signal_term(proc):
    """True when the process was signalled or already gone, False when denied."""
    import psutil

    try:
        proc.terminate()
    except psutil.NoSuchProcess:
        pass
    except psutil.AccessDenied:
        return False
    return True


def _wait(procs, timeout):
    import psutil

    psutil.wait_procs(procs, timeout=timeout)


def stop(ns):
    from helao.helpers import group_scan

    prefix = Path(ns.prefix.replace("\\", "/")).stem
    g = group_scan.scan().get(prefix)
    if not g:
        print(f"no running group for {prefix} (helao status)", file=sys.stderr)
        return 1
    denied = []
    monitors = _procs(g.monitors)
    left = g
    # SIGTERM makes the launcher run its own ordered teardown (like CTRL-x). On
    # Windows terminate() is TerminateProcess: no handler runs and the Job Object
    # kills the servers without /shutdown, so there the pid-file teardown goes first.
    if monitors and not IS_WINDOWS:
        print(f"stopping {prefix} through its launcher (pid {g.monitors})")
        denied += [m.pid for m in monitors if not _signal_term(m)]
        _wait(monitors, STOP_WAIT_SECONDS)  # a monitor that exits has finished
        left = group_scan.scan().get(prefix)
    if left and left.servers:
        conf = _conf(g.config)
        states = config_dir(conf, "STATES")
        launch = import_launch()
        for name in EXTRAOPTS:
            pck = states / f"pids_{prefix}_{name}.pck"
            if pck.is_file():
                pidd = launch.Pidd(
                    pidFile=pck.name, pidPath=str(states), configPrefix=prefix
                )
                launch.shutdown_live_members(pidd, conf)
        left = group_scan.scan().get(prefix)
        if left:  # pid file lost or stale: signal what the scan still finds
            denied += terminate(list(left.servers.values()))
            left = group_scan.scan().get(prefix)
    survivors = [m.pid for m in monitors if m.is_running()]
    if survivors:
        denied += terminate(survivors)
    if denied or (left and left.servers):
        names = sorted(left.servers) if left else []
        msg = f"could not stop {names}"
        if denied:
            msg += f" (access denied for pid {sorted(set(denied))})"
        print(msg, file=sys.stderr)
        return 1
    print(f"stopped {prefix}")
    return 0


LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL", "ALERT"]
_SPAN = re.compile(r"^(\d+)([smhd])$")


def parse_since(text, now):
    m = _SPAN.match(text)
    if m:
        unit = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}[m[2]]
        return now - timedelta(**{unit: int(m[1])})
    t = datetime.fromisoformat(text)
    return (t if t.tzinfo else t.astimezone()).astimezone(timezone.utc)


def _as_dt(ts):
    if isinstance(ts, str):
        ts = datetime.fromisoformat(ts)
    return ts.to_pydatetime() if hasattr(ts, "to_pydatetime") else ts


def make_filter(server, level, since, grep):
    floor = LEVELS.index(level.upper()) if level else 0
    pattern = re.compile(grep) if grep else None

    def keep(r):
        if server and r.get("server") != server:
            return False
        if (
            floor
            and (LEVELS.index(r["level"]) if r.get("level") in LEVELS else 0) < floor
        ):
            return False
        if since and _as_dt(r["ts"]) < since:
            return False
        return not pattern or bool(pattern.search(str(r.get("msg", ""))))

    return keep


def _ansi(hex_color):
    r, g, b = (int(hex_color[i : i + 2], 16) for i in (1, 3, 5))
    return f"\x1b[38;2;{r};{g};{b}m"


def format_record(r, color):
    ts = _as_dt(r["ts"]).astimezone()
    line = (
        f"{ts:%Y-%m-%d %H:%M:%S} {r.get('level', ''):<8} {r.get('server', ''):<12} "
        f"{r.get('logger', '')}: {r.get('msg', '')}"
    )
    if not color or r.get("level") == "INFO":  # INFO keeps the terminal's own colour
        return line
    from helao.ui.shared.palette import LOG_LEVEL_TEXT

    c = LOG_LEVEL_TEXT.get(r.get("level"))
    return f"{_ansi(c)}{line}\x1b[0m" if c else line


def find_pager():
    if os.environ.get("PAGER"):
        toks = shlex.split(os.environ["PAGER"], posix=os.name != "nt")
        return [t[1:-1] if len(t) > 1 and t[0] == t[-1] == '"' else t for t in toks]
    less = shutil.which("less")
    if not less and os.name == "nt":  # Git for Windows ships less.exe
        try:
            r = subprocess.run(["git", "--exec-path"], capture_output=True, text=True)
        except OSError:  # git not on PATH
            return None
        if r.returncode == 0:  # <git>/mingw64/libexec/git-core
            cand = Path(r.stdout.strip()).parents[2] / "usr" / "bin" / "less.exe"
            less = str(cand) if cand.is_file() else None
    return [less, "-R"] if less else None


def _live_files(log_dir):
    return [
        p
        for p in sorted(log_dir.glob("*.jsonl"))
        if not p.name.startswith("artifacts_")
    ]


def tail_new(log_dir, offsets, start_at_end=False):
    """Complete records appended to the live .jsonl files since the last call.

    Offsets are keyed by (device, inode) so a rotated file, renamed in place,
    keeps its offset and only its unread tail is returned.
    """
    out = []
    for p in _live_files(log_dir):
        try:
            st = p.stat()
            # st_ino is 0 on some network filesystems: fall back to the path
            key = (st.st_dev, st.st_ino) if st.st_ino else p
            if key not in offsets:
                offsets[key] = st.st_size if start_at_end else 0
            if st.st_size < offsets[key]:  # truncated
                offsets[key] = 0
            with open(p, "rb") as f:
                f.seek(offsets[key])
                data = f.read()
        except OSError:  # gzipped away or deleted meanwhile
            continue
        complete = data[: data.rfind(b"\n") + 1]
        offsets[key] += len(complete)
        for ln in complete.splitlines():
            try:
                out.append(json.loads(ln))
            except ValueError:
                continue
    return out


def _pick_prefix(prefix):
    from helao.helpers import group_scan

    if prefix:
        return Path(prefix.replace("\\", "/")).stem
    choices = sorted(set(group_scan.scan()) | recorded_prefixes())
    if len(choices) == 1:
        return choices[0]
    print(
        "helao logs: name a prefix: "
        + (", ".join(choices) or "none running or recorded"),
        file=sys.stderr,
    )
    return None


def _rec_key(r):
    return (
        r.get("server"),
        r.get("logger", ""),
        r.get("pid"),
        r.get("seq"),
        _as_dt(r["ts"]).timestamp(),
    )


def _parse_args(ns):
    """(keep filter, since) or None after a usage error on stderr."""
    try:
        if ns.level and ns.level.upper() not in LEVELS:
            raise ValueError(
                f"unknown level {ns.level}; use one of {', '.join(LEVELS)}"
            )
        since = parse_since(ns.since, datetime.now(timezone.utc)) if ns.since else None
        return make_filter(ns.server, ns.level, since, ns.grep), since
    except (ValueError, re.error) as exc:
        print(f"helao logs: {exc}", file=sys.stderr)
        return None


def logs(ns):
    from helao.helpers import group_scan
    from helao.helpers.log_jsonl import read_logs

    parsed = _parse_args(ns)
    if not parsed:
        return 2
    keep, since = parsed
    try:
        prefix = _pick_prefix(ns.prefix)
    except Exception as exc:
        print(f"helao logs: cannot read recorded prefixes: {exc}", file=sys.stderr)
        return 1
    if not prefix:
        return 2
    g = group_scan.scan().get(prefix)
    log_dir = config_dir(_conf(g.config if g else prefix), "LOGS")
    if not log_dir.is_dir():
        print(f"helao logs: no log directory {log_dir}", file=sys.stderr)
        return 1
    color = sys.stdout.isatty()
    offsets = {}
    if ns.follow:  # snapshot first: records written while history loads are tailed
        tail_new(log_dir, offsets, start_at_end=True)
    df = read_logs(log_dir, min_mtime=since.timestamp() if since else None)
    shown = {_rec_key(r) for r in df.tail(2000).to_dict("records")}
    pager_ok = color and not ns.no_pager
    lines = [format_record(r, color) for r in df.to_dict("records") if keep(r)]
    pager = find_pager() if pager_ok else None
    proc = None
    if pager:
        if ns.follow and Path(pager[0]).stem == "less":
            pager = [*pager, "+F"]
        env = dict(os.environ)
        env.setdefault("LESS", "R")
        try:
            proc = subprocess.Popen(
                pager, stdin=subprocess.PIPE, text=True, encoding="utf-8", env=env
            )
        except OSError as exc:
            print(f"helao logs: cannot run pager {pager[0]}: {exc}", file=sys.stderr)
    if proc:
        out = proc.stdin
    elif pager_ok and not ns.follow:
        import pydoc

        pydoc.pager("\n".join(lines))
        return 0
    else:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(errors="replace")
        out = sys.stdout
    old_sigint = signal.signal(signal.SIGINT, signal.SIG_IGN) if proc else None
    try:
        out.write("\n".join(lines) + ("\n" if lines else ""))
        out.flush()
        while ns.follow and (proc is None or proc.poll() is None):
            new = [
                format_record(r, color)
                for r in tail_new(log_dir, offsets)
                if _rec_key(r) not in shown and keep(r)
            ]
            if new:
                out.write("\n".join(new) + "\n")
                out.flush()
            time.sleep(1.0)
    except (OSError, KeyboardInterrupt):  # OSError: the user quit the pager
        pass
    finally:
        if proc:
            try:
                proc.stdin.close()
            except OSError:
                pass
            proc.wait()
            signal.signal(signal.SIGINT, old_sigint)
    return 0
