"""Code identity of a running HELAO process: file commits, repo HEADs, start time.

Read by the ``/versions`` route, the Bokeh/Reflex version snapshots and the
launcher's launch record. Every function here swallows its own failures and
returns ``None`` fields, because version reporting must never stop a server
from starting. Spec: docs/superpowers/specs/2026-12-17-versions-page-design.md.
"""

import json
import os
import subprocess
from datetime import datetime
from functools import lru_cache
from glob import glob
from typing import Optional

import psutil

import helao

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(helao.__file__)))
_NONE = {"path": None, "hash": None, "date": None, "modified": None}


def _git(cwd: str, *args: str) -> Optional[str]:
    """stdout of ``git <args>`` run in ``cwd``, or None on any failure."""
    try:
        out = subprocess.run(
            ["git", "--no-optional-locks", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
    except Exception:
        return None
    return out.stdout if out.returncode == 0 else None


def discover_git_repos(helao_repo_root):
    """Return git working-tree roots to watch: the parent helao-async repo plus
    each nested ``helao/deploy/*`` deployment that is its own git repo.

    ``exists``, not ``isdir``: in a linked worktree ``.git`` is a *file* naming
    the real git directory, so an isdir test skips the parent repo entirely and
    silently watches only the deployments."""
    repos = []
    if os.path.exists(os.path.join(helao_repo_root, ".git")):
        repos.append(helao_repo_root)
    for deploy_dir in sorted(
        glob(os.path.join(helao_repo_root, "helao", "deploy", "*"))
    ):
        if os.path.exists(os.path.join(deploy_dir, ".git")):
            repos.append(deploy_dir)
    return repos


@lru_cache(maxsize=None)
def file_commit(path: str) -> dict:
    """Last commit touching ``path`` (short hash, ``%cI`` date), and whether the
    working copy differs from it. Cached for the process life: the answer
    describes the code this process loaded."""
    path = os.path.abspath(path)
    cwd = os.path.dirname(path)
    prefix = _git(cwd, "rev-parse", "--show-prefix")
    if prefix is None:
        return dict(_NONE)
    rel = prefix.strip() + os.path.basename(path)
    log = (_git(cwd, "log", "-1", "--format=%h|%cI", "--", path) or "").strip()
    status = _git(cwd, "status", "--porcelain", "--", path)
    h, _, d = log.partition("|")
    return {
        "path": rel,
        "hash": h or None,
        "date": d or None,
        "modified": None if status is None else bool(status.strip()),
    }


def repo_heads(repo_root: str = REPO_ROOT) -> dict:
    """``{repo dir name: {head, date, dirty}}`` for the parent and each nested
    deployment repo."""
    out = {}
    for repo in discover_git_repos(repo_root):
        log = (_git(repo, "log", "-1", "--format=%h|%cI") or "").strip()
        status = _git(repo, "status", "--porcelain")
        h, _, d = log.partition("|")
        out[os.path.basename(os.path.normpath(repo))] = {
            "head": h or None,
            "date": d or None,
            "dirty": None if status is None else bool(status.strip()),
        }
    return out


def process_started_at(pid: Optional[int] = None) -> Optional[str]:
    """Start time of ``pid`` (default: this process), ISO with UTC offset."""
    try:
        ts = psutil.Process(pid).create_time()
    except Exception:
        return None
    return datetime.fromtimestamp(ts).astimezone().isoformat()


def launch_record_path(states_dir: str, config_prefix: str) -> str:
    return os.path.join(states_dir, f"launch_{config_prefix}.json")


def write_launch_record(
    states_dir: str, config_prefix: str, repo_root: str = REPO_ROOT
) -> Optional[str]:
    """Record when this group was launched and from which commits.

    Best-effort: returns the path, or None when it could not be written.
    """
    from helao.core.version import get_hlo_version

    record = {
        "config_prefix": config_prefix,
        "launched_at": datetime.now().astimezone().isoformat(),
        "hlo_version": get_hlo_version(repo_root),
        "repos": repo_heads(repo_root),
    }
    try:
        os.makedirs(states_dir, exist_ok=True)
        path = launch_record_path(states_dir, config_prefix)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(record, f, indent=2)
        return path
    except Exception:
        return None


@lru_cache(maxsize=None)
def _own_repo_heads() -> dict:
    """This server's repo HEADs, cached so /versions runs no git per request."""
    return repo_heads()


def base_payload(
    server_key: str, group: str, server_module_file: Optional[str]
) -> dict:
    """Fields every server reports, over /versions or in its snapshot."""
    from helao.core.version import hlo_version

    return {
        "server_key": server_key,
        "group": group,
        "hlo_version": hlo_version,
        "started_at": process_started_at(),
        "pid": os.getpid(),
        "repos": _own_repo_heads(),
        "server_module": (
            {**file_commit(server_module_file)} if server_module_file else dict(_NONE)
        ),
    }


def versions_snapshot_path(states_dir: str, server_key: str) -> str:
    return os.path.join(states_dir, f"versions_{server_key}.json")


def write_versions_snapshot(
    states_dir: str, server_key: str, group: str, server_module_file: Optional[str]
) -> Optional[str]:
    """Persist this process's /versions payload for servers with no FastAPI
    route (Bokeh, Reflex). Every such server is spawned locally by the
    launcher, so the Reflex /versions page can read it from the same STATES."""
    try:
        os.makedirs(states_dir, exist_ok=True)
        path = versions_snapshot_path(states_dir, server_key)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(base_payload(server_key, group, server_module_file), f)
        return path
    except Exception:
        return None
