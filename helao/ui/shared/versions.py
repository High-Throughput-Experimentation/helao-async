"""Reflex-free logic for the /versions page.

FastAPI servers answer POST /versions; Bokeh and Reflex servers left a
STATES/versions_<key>.json at startup. Spec:
docs/superpowers/specs/2026-12-17-versions-page-design.md and
docs/superpowers/specs/2026-12-17-repo-origin-check-design.md.
"""

import asyncio
import json
import os
import socket
import time
from datetime import datetime
from typing import Optional

import psutil

from helao.core.error import ErrorCodes
from helao.helpers.version_info import (
    launch_record_path,
    upstream_states,
    upstream_text,
    upstream_warn,
    versions_snapshot_path,
)

CODE_KEYS = ("fast", "bokeh", "reflex")
GROUP_ORDER = ("orchestrator", "action", "visualizer", "operator")
PID_TOLERANCE_S = 2.0
ASK_TIMEOUT_S = 15.0  # connect=5 s only; the read wait is unbounded
DEFAULT_FETCH_MINUTES = 10.0
STALE_FACTOR = 3  # "as of" warns past 3 missed fetch intervals


def fetch_minutes(world_cfg: dict) -> float:
    raw = (world_cfg.get("version_check") or {}).get(
        "fetch_minutes", DEFAULT_FETCH_MINUTES
    )
    try:
        return float(raw)
    except (TypeError, ValueError):
        return DEFAULT_FETCH_MINUTES


def is_local_host(host: str) -> bool:
    # ponytail: name/address match, no DNS; a host alias only DNS knows reads
    # as remote. Add a resolver if a config ever names one.
    h = (host or "").strip().lower()
    me = socket.gethostname().lower()
    if h in {"", "localhost", "127.0.0.1", "::1", "0.0.0.0", me}:
        return True
    if h.split(".")[0] == me.split(".")[0]:
        return True
    try:
        addrs = {a.address.lower() for n in psutil.net_if_addrs().values() for a in n}
    except Exception:
        return False
    return h in addrs


def config_prefix(world_cfg: dict) -> str:
    path = world_cfg.get("loaded_config_path") or ""
    return os.path.splitext(os.path.basename(path))[0]


def _states(world_cfg: dict) -> str:
    return os.path.join(world_cfg.get("root") or "", "STATES")


def _read_json(path: str) -> Optional[dict]:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _snapshot_alive(snap: dict) -> bool:
    """PID exists and is the same process that wrote the snapshot."""
    try:
        started = datetime.fromisoformat(snap["started_at"]).timestamp()
        created = psutil.Process(int(snap["pid"])).create_time()
    except Exception:
        return False
    return abs(created - started) <= PID_TOLERANCE_S


async def _ask(dispatch, key: str, cfg: dict) -> tuple[str, dict]:
    try:
        body, err = await asyncio.wait_for(
            dispatch(
                key,
                cfg["host"],
                cfg["port"],
                "versions",
                json_dict={},
                timeout=5,
                retries=1,
            ),
            ASK_TIMEOUT_S,
        )
    except Exception:
        return "unreachable", {}
    if err == ErrorCodes.none and isinstance(body, dict) and "server_key" in body:
        return "online", body
    if err == ErrorCodes.http:
        return "older code", {}  # the server answered, but has no /versions
    return "unreachable", {}


async def collect(world_cfg: dict, dispatch=None, upstream=None) -> dict:
    """Gather the launch record and one entry per configured server."""
    if dispatch is None:
        from helao.helpers.dispatcher import async_private_dispatcher as dispatch

    states = _states(world_cfg)
    launch = _read_json(launch_record_path(states, config_prefix(world_cfg)))
    servers = world_cfg.get("servers") or {}
    fast = [
        (k, c)
        for k, c in servers.items()
        if "fast" in c or not any(ck in c for ck in CODE_KEYS)
    ]
    answers = await asyncio.gather(*(_ask(dispatch, k, c) for k, c in fast))
    by_key = {k: a for (k, _), a in zip(fast, answers)}

    out = []
    for key, cfg in servers.items():
        external = not any(ck in cfg for ck in CODE_KEYS)
        if key in by_key:
            status, payload = by_key[key]
        else:
            snap = _read_json(versions_snapshot_path(states, key))
            alive = snap is not None and _snapshot_alive(snap)
            status, payload = ("online", snap) if alive else ("offline", {})
        drift = bool(
            launch
            and not external
            and payload
            and payload.get("hlo_version") != launch.get("hlo_version")
        )
        out.append(
            {
                "key": key,
                "host": cfg.get("host", ""),
                "port": cfg.get("port", ""),
                "group": cfg.get("group", ""),
                "status": status,
                "external": external,
                "drift": drift,
                "payload": payload or {},
            }
        )
    try:
        local = await asyncio.to_thread(upstream or upstream_states)
    except Exception:
        local = {}
    return {
        "launch": launch,
        "servers": out,
        "local_repos": local,
        "fetch_minutes": fetch_minutes(world_cfg),
    }


def _order(s: dict) -> tuple:
    g = s["group"]
    return (GROUP_ORDER.index(g) if g in GROUP_ORDER else len(GROUP_ORDER),)


def _s(v) -> str:
    return "" if v is None else str(v)


def _na(v) -> str:
    """Non-date field: empty or missing shows n/a."""
    return _s(v) or "n/a"


def server_rows(view: dict) -> list[list[str]]:
    rows = []
    for s in sorted(view["servers"], key=_order):
        p = s["payload"]
        status = (
            "external" if s["external"] and s["status"] == "online" else s["status"]
        )
        if status == "older code":
            status = "no /versions (older code)"
        rows.append(
            [
                s["key"],
                f"{s['host']}:{s['port']}",
                s["group"],
                status,
                _na(p.get("hlo_version")),
                "drift" if s["drift"] else "",
                _s(p.get("started_at")),
            ]
        )
    return rows


def _code(key: str, kind: str, name: str, e: dict) -> list[str]:
    return [
        key,
        kind,
        _na(name),
        _na(e.get("path")),
        _na(e.get("hash")),
        _s(e.get("date")),
        "modified" if e.get("modified") else "",
    ]


def code_rows(view: dict) -> list[list[str]]:
    rows = []
    for s in sorted(view["servers"], key=_order):
        p, key = s["payload"], s["key"]
        if p.get("server_module"):
            m = p["server_module"]
            rows.append(
                _code(key, "server", os.path.basename(m.get("path") or "") or "n/a", m)
            )
        for d in p.get("drivers") or []:
            rows.append(_code(key, "driver", d.get("class", ""), d))
        for kind in ("experiment", "sequence"):
            for e in (p.get("libraries") or {}).get(kind, []):
                rows.append(_code(key, kind, os.path.basename(e.get("path") or ""), e))
    return rows


def _stale(fetched_at, minutes: float) -> bool:
    if not fetched_at or minutes <= 0:
        return False
    try:
        t = datetime.fromisoformat(fetched_at).timestamp()
    except ValueError:
        return False
    return time.time() - t > STALE_FACTOR * minutes * 60


def _upstream_cells(u, minutes: float) -> list[str]:
    """branch, upstream, status, as of, warn flag, stale flag."""
    if not u or "fetched_at" not in u:  # older server: no upstream fields
        return ["n/a", "n/a", "n/a", "", "", ""]
    return [
        _na(u.get("branch")),
        _na(u.get("upstream")),
        upstream_text(u),
        _s(u.get("fetched_at")),
        "warn" if upstream_warn(u) else "",
        "stale" if _stale(u.get("fetched_at"), minutes) else "",
    ]


def repo_rows(view: dict) -> list[list[str]]:
    """Launch-host repos: launched HEAD from the record, upstream state live."""
    launched = (view["launch"] or {}).get("repos") or {}
    local = view.get("local_repos") or {}
    minutes = view.get("fetch_minutes", DEFAULT_FETCH_MINUTES)
    rows = []
    for name in [*launched, *(n for n in local if n not in launched)]:
        r = launched.get(name) or {}
        rows.append(
            [
                name,
                _na(r.get("head")),
                _s(r.get("date")),
                "dirty" if r.get("dirty") else "",
                *_upstream_cells(local.get(name), minutes),
            ]
        )
    return rows


def remote_rows(view: dict) -> list[list[str]]:
    """Repos of hosts other than this one, from the first online server on each."""
    minutes = view.get("fetch_minutes", DEFAULT_FETCH_MINUTES)
    rows, seen = [], set()
    for s in view["servers"]:
        host = s["host"]
        if s["status"] != "online" or s["external"] or host in seen:
            continue
        repos = s["payload"].get("repos") or {}
        if not repos or is_local_host(host):
            continue
        seen.add(host)
        rows += [[host, n, *_upstream_cells(u, minutes)] for n, u in repos.items()]
    return rows
