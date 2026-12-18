"""Code identity of a running HELAO process: file commits, repo HEADs, start time.

Read by the ``/versions`` route, the Bokeh/Reflex version snapshots and the
launcher's launch record. Every function here swallows its own failures and
returns ``None`` fields, because version reporting must never stop a server
from starting. Specs: docs/superpowers/specs/2026-12-17-versions-page-design.md,
docs/superpowers/specs/2026-12-17-repo-origin-check-design.md.
"""

import json
import math
import os
import subprocess
import sys
from datetime import datetime
from functools import lru_cache
from glob import glob
from typing import Optional

import psutil

import helao

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(helao.__file__)))
_NONE = {"path": None, "hash": None, "date": None, "modified": None}

FETCH_TIMEOUT_S = 60
DEFAULT_FETCH_MINUTES = 10.0
_UPSTREAM_KEYS = (
    "branch",
    "upstream",
    "ahead",
    "behind",
    "rewritten",
    "fetched_at",
    "error",
)


def _run(
    cwd: str, *args: str, input: Optional[str] = None
) -> Optional[subprocess.CompletedProcess]:
    """``git <args>`` run in ``cwd``, or None if it could not run (missing git,
    timeout, crash). A non-zero exit still returns the process.

    Never prompts: these calls run inside servers and the launcher."""
    try:
        return subprocess.run(
            ["git", "--no-optional-locks", *args],
            cwd=cwd,
            input=input,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except Exception:
        return None


def _stderr_reason(r: subprocess.CompletedProcess) -> str:
    """The line of a failed git's stderr worth showing: the first ``fatal:``
    line, else the first non-empty line, else the exit code."""
    lines = [ln for ln in r.stderr.splitlines() if ln.strip()]
    fatal = next((ln for ln in lines if ln.startswith("fatal:")), None)
    return fatal or (lines[0] if lines else f"exit {r.returncode}")


def _git(cwd: str, *args: str, input: Optional[str] = None) -> Optional[str]:
    """stdout of ``git <args>`` run in ``cwd``, or None on any failure."""
    p = _run(cwd, *args, input=input)
    return p.stdout if p is not None and p.returncode == 0 else None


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
    r = _run(cwd, "rev-parse", "--show-prefix")
    if r is None or r.returncode != 0:
        # keep the file's name and git's reason (e.g. "dubious ownership" on a
        # checkout owned by another account), so the row says what went wrong
        try:
            shown = os.path.relpath(path, REPO_ROOT)
        except ValueError:  # another drive on Windows
            shown = path
        if shown.startswith(".."):
            shown = path
        why = "git did not run" if r is None else _stderr_reason(r)
        return {**_NONE, "path": shown, "error": why}
    rel = r.stdout.strip() + os.path.basename(path)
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

    # Not get_hlo_version first: its git lookup is cached for the life of the
    # process, and a rewrite after a pull must name the new HEAD. Same command,
    # so the hash matches what servers report; _git has a timeout.
    commit = (_git(repo_root, "rev-parse", "--short", "HEAD") or "").strip()
    record = {
        "config_prefix": config_prefix,
        "launched_at": datetime.now().astimezone().isoformat(),
        "hlo_version": commit or get_hlo_version(repo_root),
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


def git_env(repo: Optional[str] = None) -> dict:
    """Environment for git network calls (fetch, pull) that must never wait on
    a prompt: a missing credential fails fast instead of hanging. Keeps the
    host's SSH command (env var, else the repo's ``core.sshCommand``), since
    ``GIT_SSH_COMMAND`` overrides that config."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    ssh = env.get("GIT_SSH_COMMAND")
    if not ssh and repo:
        ssh = (_git(repo, "config", "--get", "core.sshCommand") or "").strip()
    if not ssh and env.get("GIT_SSH"):
        return env  # git ranks GIT_SSH below GIT_SSH_COMMAND: do not mask it
    ssh = ssh or "ssh"
    if "BatchMode" not in ssh:
        ssh += " -o BatchMode=yes"
    env["GIT_SSH_COMMAND"] = ssh
    return env


def ref_hashes(repo: str, ref: str) -> list[str]:
    """Every hash ``ref`` has held per its reflog, plus its current value."""
    out = (_git(repo, "reflog", "show", "--format=%H", ref) or "").split()
    cur = (_git(repo, "rev-parse", "--verify", "--quiet", ref) or "").strip()
    return out + ([cur] if cur else [])


def unpushed_commits(
    repo: str, ref: str, upstream_ref: str, extra_hashes=()
) -> Optional[list[str]]:
    """Commits in ``ref`` that ``upstream_ref`` never held, or None if git fails.

    Every hash in the upstream's reflog counts as pushed: unstable is
    force-pushed, and a plain fetch moves the ref too. Pass full ref names
    (``refs/remotes/origin/x``) so a same-named tag cannot shadow them. The
    hashes go on stdin, ^-negated, because a long reflog overflows the 32k
    Windows command line."""
    pushed = dict.fromkeys([*extra_hashes, *ref_hashes(repo, upstream_ref)])
    out = _git(
        repo, "rev-list", ref, "--stdin", input="".join(f"^{h}\n" for h in pushed)
    )
    return None if out is None else out.split()


def _failed(st: dict, error: str) -> dict:
    """A git failure: only ``error`` is set, so no half-answer is shown."""
    st.update(dict.fromkeys(_UPSTREAM_KEYS), error=error)
    return st


def upstream_state(repo: str) -> dict:
    """How the checked-out branch stands against its upstream, from local refs
    only (no network, no index). ``fetched_at`` is the last fetch, so callers
    can say how old the answer is. Never raises."""
    st = dict.fromkeys(_UPSTREAM_KEYS)
    try:
        fh = _git(repo, "rev-parse", "--git-path", "FETCH_HEAD")
        if fh is None:
            return _failed(st, "git unavailable or not a repository")
        path = os.path.join(repo, fh.strip())
        if os.path.exists(path):
            st["fetched_at"] = (
                datetime.fromtimestamp(os.path.getmtime(path)).astimezone().isoformat()
            )
        p = _run(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
        if p is None or (p.returncode and (p.returncode != 1 or p.stderr.strip())):
            return _failed(st, "git symbolic-ref failed")
        st["branch"] = p.stdout.strip() or None  # --quiet: exit 1, no output = detached
        if st["branch"] is None:
            return st
        # for-each-ref, not rev-parse @{u}: no stderr parsing, so any locale works
        p = _run(
            repo,
            "for-each-ref",
            "--format=%(upstream)%00%(upstream:short)%00%(upstream:track)",
            f"refs/heads/{st['branch']}",
        )
        if p is None or p.returncode:
            return _failed(st, "git for-each-ref failed")
        full, short, track = (p.stdout.rstrip("\n").split("\0") + ["", ""])[:3]
        if not full:
            return st
        if track == "[gone]":
            # git also says [gone] for a ref that exists but is broken
            q = _run(repo, "for-each-ref", "--format=%(objectname)", full)
            if q is None or q.returncode:
                return _failed(st, "git for-each-ref failed")
            if q.stdout.strip() or q.stderr.strip():
                return _failed(st, "broken upstream ref")
            return st
        st["upstream"] = short or full
        behind = _git(repo, "rev-list", "--count", f"HEAD..{full}")
        not_on = _git(repo, "rev-list", "--count", f"{full}..HEAD")
        ahead = unpushed_commits(repo, "HEAD", full)
        if behind is None or not_on is None or ahead is None:
            return _failed(st, "git rev-list failed")
        st["behind"] = int(behind)
        st["ahead"] = len(ahead)
        st["rewritten"] = int(not_on) - len(ahead)
    except Exception as e:
        return _failed(st, type(e).__name__)
    return st


def upstream_text(st: dict) -> str:
    """One status string for an ``upstream_state`` dict (page and CLI)."""
    if st.get("error"):
        return f"unknown ({st['error']})"
    if not st.get("branch"):
        return "detached"
    if not st.get("upstream"):
        return "no upstream"
    if not st.get("fetched_at"):
        return "never fetched"
    if st.get("rewritten"):
        return "rewritten upstream: pull needed"
    a, b = st.get("ahead") or 0, st.get("behind") or 0
    parts = [f"{a} ahead"] * bool(a) + [f"{b} behind"] * bool(b)
    return ", ".join(parts) or "up to date"


def upstream_warn(st: dict) -> bool:
    """True for states that need action: something to pull, or no answer."""
    if st.get("error"):
        return True
    if not st.get("upstream"):
        return False
    return bool(not st.get("fetched_at") or st.get("rewritten") or st.get("behind"))


def upstream_states(repo_root: str = REPO_ROOT) -> dict:
    """``{repo dir name: upstream_state}``, keyed like ``repo_heads``."""
    return {
        os.path.basename(os.path.normpath(r)): upstream_state(r)
        for r in discover_git_repos(repo_root)
    }


def fetch_repo(repo: str, timeout: float = FETCH_TIMEOUT_S) -> Optional[str]:
    """``git fetch --quiet --prune``. None on success, else a one-line reason."""
    try:
        r = subprocess.run(
            ["git", "fetch", "--quiet", "--prune"],
            cwd=repo,
            env=git_env(repo),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            # no console window: ssh/GCM children must not attach to the launcher's
            creationflags=(
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                if sys.platform == "win32"
                else 0
            ),
        )
    except subprocess.TimeoutExpired:
        return f"timed out after {timeout:g} s"
    except Exception as e:
        return f"{type(e).__name__}: {e}"
    if r.returncode == 0:
        return None
    return _stderr_reason(r)


def fetch_minutes(cfg: dict, log=None) -> float:
    """``version_check.fetch_minutes`` from a world config; 10 when the block
    or value is malformed (warned via ``log``)."""
    vc = cfg.get("version_check")
    if not isinstance(vc, dict):
        if vc is not None and log:
            log.warning(f"version_check={vc!r} is not a mapping; using defaults.")
        vc = {}
    raw = vc.get("fetch_minutes", DEFAULT_FETCH_MINUTES)
    try:
        minutes = float(raw)
        if math.isfinite(minutes):
            return minutes
    except (TypeError, ValueError):
        pass
    if log:
        log.warning(f"version_check.fetch_minutes={raw!r} is not a number; using 10.")
    return DEFAULT_FETCH_MINUTES


def fetch_loop(repos, interval_s: float, stop, log, fetch=None) -> None:
    """Fetch every repo, then wait ``interval_s``, until ``stop`` is set.

    Logs once when a repo starts failing and once when it recovers. Fetch
    only: it never moves a working tree, so it cannot trigger a hot-reload."""
    fetch = fetch or fetch_repo
    failing = set()
    while True:
        for repo in repos:
            err = fetch(repo)
            name = os.path.basename(os.path.normpath(repo))
            if err and repo not in failing:
                failing.add(repo)
                log.warning(f"git fetch failed for {name}: {err}")
            elif not err and repo in failing:
                failing.discard(repo)
                log.info(f"git fetch for {name} recovered")
        if stop.wait(interval_s):
            return


def _repos_with_upstream() -> dict:
    """Cached HEADs (what this process loaded) plus live upstream state."""
    ups = upstream_states()
    return {n: {**h, **ups.get(n, {})} for n, h in _own_repo_heads().items()}


def base_payload(
    server_key: str,
    group: str,
    server_module_file: Optional[str],
    upstream: bool = True,
) -> dict:
    """Fields every server reports, over /versions or in its snapshot.
    ``upstream=False`` reports cached HEADs only (no upstream scan)."""
    from helao.core.version import hlo_version

    return {
        "server_key": server_key,
        "group": group,
        "hlo_version": hlo_version,
        "started_at": process_started_at(),
        "pid": os.getpid(),
        "repos": _repos_with_upstream() if upstream else _own_repo_heads(),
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
            json.dump(
                base_payload(server_key, group, server_module_file, upstream=False), f
            )
        return path
    except Exception:
        return None
