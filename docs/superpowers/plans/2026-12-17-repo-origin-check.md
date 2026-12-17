# Repo Origin Check Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show, for the parent repo and each nested `helao/deploy/*` repo, how the checked-out branch stands against its upstream on origin, on the Reflex `/versions` page and in `helao status`.

**Architecture:** Pure-git helpers in `helao/helpers/version_info.py` (`upstream_state`, `upstream_text`, `fetch_repo`, `fetch_loop`) feed three consumers: the FastAPI `/versions` payload (`base_payload`), the shared `/versions` collector and its Reflex page, and `helao status`. The launcher keeps refs fresh with a daemon thread that only fetches. `helao switch` reuses the same reflog-aware unpushed count.

**Tech Stack:** Python 3.14, git CLI via `subprocess`, Reflex, argparse, pytest.

**Spec:** `docs/superpowers/specs/2026-12-17-repo-origin-check-design.md`

## Global Constraints

- `upstream_state` never raises; a git failure fills `error` and leaves the other fields `None`.
- Local git calls run with `GIT_TERMINAL_PROMPT=0`. Network calls (`fetch`, `pull`) run with `git_env(repo)`: also `GCM_INTERACTIVE=never` and `GIT_SSH_COMMAND` = the existing command (env var, else the repo's `core.sshCommand`, else `ssh`) plus ` -o BatchMode=yes`.
- The background fetch runs `git fetch --quiet --prune`, never pull, every `version_check.fetch_minutes` minutes (absent: 10; 0: off), 60 s timeout per repo; not in a `liveonly`/`gpvis` launcher.
- Fetch logging: one WARNING when a repo starts failing, one INFO when it recovers, nothing on success.
- Status text strings, exactly: `unknown (<error>)`, `detached`, `no upstream`, `never fetched`, `rewritten upstream: pull needed`, `up to date`, `N ahead`, `N behind`, `N ahead, M behind`.
- Page: `behind`, `rewritten`, `never fetched`, `unknown` use `REFLEX_WARNING_TEXT_CLASS`; `ahead` alone is plain. `as of` warns when older than 3 x `fetch_minutes` (no warning when 0).
- Never hardcode a colour (palette AST sweep). Reflex `rx.foreach` vars are `list[list[str]]`. Bind buttons as `State.handler("")`.
- `helao switch` refusals and output unchanged (one ruling below).
- Never name private deployments in tracked files. All text IO `encoding="utf-8"`.
- Every git call in a subagent shell uses `git -C <worktree>`. Subagents never `git add/commit/push/stash`; the controller commits.
- Test interpreter on this host: `PY=/home/dan/.cache/rattler/cache/envs/helao-16016719435092422782/envs/default/bin/python`, run as `PYTHONPATH=<worktree> $PY -m pytest <file> -q` from the worktree.
- `black` on changed files before each commit.

## Deviations from the spec (rulings)

- **SSH env on network calls only.** The spec put `GIT_SSH_COMMAND` in `_git`. Setting it there would override a repo's `core.sshCommand`, which some hosts use for a deploy key. Local calls get `GIT_TERMINAL_PROMPT=0` only; `git_env(repo)` folds `core.sshCommand` in for fetch/pull. Cost if wrong: none for local calls (they never use SSH).
- **Error display.** The spec said the page shows `n/a` with the reason as a tooltip. The page shows `unknown (<reason>)` as the CLI does: one string, no tooltip component. Cost if wrong: cosmetic.
- **`switch` failure message.** When the unpushed count fails, `switch` prints `cannot tell which commits are unpushed` without git's stderr (the shared helper returns `None`). That path needs a failing `rev-list` after both refs were verified to exist. Cost if wrong: a less detailed message in a near-impossible case.
- **Snapshots** carry the startup upstream state (they reuse `base_payload`). The page never reads repos from snapshots, so this is harmless and saves a parameter.

## Review Focus

1. A repo whose origin needs SSH and no key/agent is available: fetch must fail fast with one WARNING, never hang on a prompt. Pinned by `test_git_env` and `test_fetch_repo_failure_is_one_line` (Task 1).
2. A repo with `core.sshCommand` set (deploy key): background fetch must still use that key. Pinned by `test_git_env` (Task 1).
3. A fresh clone right after `setup_env` has no `FETCH_HEAD` (verified): it reads `never fetched` until the launcher's first fetch, never an error. Pinned by `test_fresh_clone_never_fetched_then_up_to_date` (Task 1).
4. An upstream branch deleted on origin and pruned: reads `no upstream`, not `unknown`. Pinned by `test_no_upstream_and_gone_upstream` (Task 1).
5. `helao status` on a host where git is missing: rows read `unknown (...)`, no traceback, exit code unchanged. Pinned by `test_checkout_block_without_git` (Task 6).

---

### Task 1: upstream helpers in `version_info`

**Files:**
- Modify: `helao/helpers/version_info.py`
- Create: `helao/core/tests/test_upstream_state.py`

**Interfaces:**
- Produces:
  - `git_env(repo: Optional[str] = None) -> dict`
  - `_git(cwd: str, *args: str, input: Optional[str] = None) -> Optional[str]` (now passes `GIT_TERMINAL_PROMPT=0`)
  - `ref_hashes(repo: str, ref: str) -> list[str]`
  - `unpushed_commits(repo: str, ref: str, upstream_ref: str, extra_hashes=()) -> Optional[list[str]]`
  - `upstream_state(repo: str) -> dict` with keys `branch, upstream, ahead, behind, rewritten, fetched_at, error`
  - `upstream_text(state: dict) -> str`, `upstream_warn(state: dict) -> bool`
  - `upstream_states(repo_root: str = REPO_ROOT) -> dict[str, dict]` keyed by repo dir basename (same keys as `repo_heads`)
  - `fetch_repo(repo: str, timeout: float = FETCH_TIMEOUT_S) -> Optional[str]` (None = success)
  - `fetch_loop(repos, interval_s: float, stop: threading.Event, log, fetch=None) -> None`
  - `base_payload(...)["repos"][name]` = repo_heads fields merged with `upstream_state` fields

- [ ] **Step 1: Write the failing tests** — create `helao/core/tests/test_upstream_state.py`:

```python
"""upstream_state, unpushed_commits and the fetch helpers, against a local bare origin."""

import os
import subprocess
import threading
from datetime import datetime

import pytest

from helao.helpers import version_info as vi


def sh(cwd, *args):
    r = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8"
    )
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def commit(repo, name):
    (repo / name).write_text(name, encoding="utf-8")
    sh(repo, "add", name)
    sh(repo, "commit", "-qm", name)


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    for k in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{k}_NAME", "t")
        monkeypatch.setenv(f"GIT_{k}_EMAIL", "t@example.invalid")


@pytest.fixture
def pair(tmp_path):
    """(work, other): two clones of one bare origin; ``other`` pushes upstream changes."""
    seed = tmp_path / "seed"
    subprocess.run(["git", "init", "-q", "-b", "main", str(seed)], check=True)
    commit(seed, "a")
    bare = tmp_path / "origin.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(bare)], check=True)
    work, other = tmp_path / "work", tmp_path / "other"
    for d in (work, other):
        subprocess.run(["git", "clone", "-q", str(bare), str(d)], check=True)
    return work, other


def state(repo):
    return vi.upstream_state(str(repo))


def test_fresh_clone_never_fetched_then_up_to_date(pair):
    work, _ = pair
    s = state(work)
    assert (s["branch"], s["upstream"], s["ahead"], s["behind"]) == (
        "main",
        "origin/main",
        0,
        0,
    )
    assert s["fetched_at"] is None and vi.upstream_text(s) == "never fetched"
    assert vi.upstream_warn(s)
    assert vi.fetch_repo(str(work)) is None
    s = state(work)
    assert datetime.fromisoformat(s["fetched_at"]).tzinfo is not None
    assert vi.upstream_text(s) == "up to date" and not vi.upstream_warn(s)


def test_ahead(pair):
    work, _ = pair
    vi.fetch_repo(str(work))
    commit(work, "b")
    s = state(work)
    assert (s["ahead"], s["behind"], s["rewritten"]) == (1, 0, 0)
    assert vi.upstream_text(s) == "1 ahead" and not vi.upstream_warn(s)


def test_behind(pair):
    work, other = pair
    commit(other, "b")
    sh(other, "push", "-q")
    vi.fetch_repo(str(work))
    s = state(work)
    assert (s["ahead"], s["behind"]) == (0, 1)
    assert vi.upstream_text(s) == "1 behind" and vi.upstream_warn(s)


def test_ahead_and_behind(pair):
    work, other = pair
    commit(other, "b")
    sh(other, "push", "-q")
    commit(work, "c")
    vi.fetch_repo(str(work))
    assert vi.upstream_text(state(work)) == "1 ahead, 1 behind"


def test_rewritten_upstream(pair):
    work, other = pair
    commit(other, "b")
    sh(other, "push", "-q")
    sh(work, "pull", "-q", "--ff-only")  # work now holds b
    sh(other, "reset", "-q", "--hard", "HEAD~1")
    commit(other, "c")
    sh(other, "push", "-qf")
    vi.fetch_repo(str(work))
    s = state(work)
    assert (s["ahead"], s["rewritten"], s["behind"]) == (0, 1, 1)
    assert vi.upstream_text(s) == "rewritten upstream: pull needed"
    assert vi.upstream_warn(s)


def test_no_upstream_and_gone_upstream(pair):
    work, other = pair
    sh(work, "checkout", "-qb", "loose")
    assert vi.upstream_text(state(work)) == "no upstream"
    sh(work, "push", "-qu", "origin", "loose")
    assert state(work)["upstream"] == "origin/loose"
    sh(other, "push", "-q", "origin", "--delete", "loose")
    vi.fetch_repo(str(work))
    s = state(work)
    assert s["upstream"] is None and s["error"] is None
    assert vi.upstream_text(s) == "no upstream"


def test_detached(pair):
    work, _ = pair
    sh(work, "checkout", "-q", "--detach")
    s = state(work)
    assert s["branch"] is None and vi.upstream_text(s) == "detached"
    assert not vi.upstream_warn(s)


def test_git_missing_or_not_a_repo(tmp_path, monkeypatch):
    s = vi.upstream_state(str(tmp_path))
    assert s["error"] and vi.upstream_text(s).startswith("unknown (")
    assert vi.upstream_warn(s)
    monkeypatch.setenv("PATH", "")
    assert vi.upstream_state(str(tmp_path))["error"]


def test_unpushed_commits_extra_hashes(pair):
    work, _ = pair
    commit(work, "b")
    head = sh(work, "rev-parse", "HEAD")
    ref = "refs/remotes/origin/main"
    assert vi.unpushed_commits(str(work), "HEAD", ref) == [head]
    assert vi.unpushed_commits(str(work), "HEAD", ref, extra_hashes=[head]) == []


def test_fetch_repo_failure_is_one_line(pair):
    work, _ = pair
    sh(work, "remote", "set-url", "origin", str(work.parent / "missing.git"))
    err = vi.fetch_repo(str(work))
    assert err and "\n" not in err


def test_git_env(monkeypatch, pair):
    work, _ = pair
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    e = vi.git_env()
    assert e["GIT_TERMINAL_PROMPT"] == "0" and e["GCM_INTERACTIVE"] == "never"
    assert e["GIT_SSH_COMMAND"] == "ssh -o BatchMode=yes"
    sh(work, "config", "core.sshCommand", "ssh -i /k")
    assert vi.git_env(str(work))["GIT_SSH_COMMAND"] == "ssh -i /k -o BatchMode=yes"
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -i /j")
    assert vi.git_env(str(work))["GIT_SSH_COMMAND"] == "ssh -o BatchMode=yes -i /j"


def test_local_git_calls_never_prompt(monkeypatch):
    seen = {}

    def fake(cmd, **kw):
        seen.update(kw["env"])
        raise OSError

    monkeypatch.setattr(vi.subprocess, "run", fake)
    assert vi._git(".", "status") is None
    assert seen["GIT_TERMINAL_PROMPT"] == "0"


class _Rec:
    def __init__(self):
        self.warnings, self.infos = [], []

    def warning(self, msg):
        self.warnings.append(msg)

    def info(self, msg):
        self.infos.append(msg)


def test_fetch_loop_logs_failure_streak_edges():
    results = iter(["boom", "boom", None, None])
    stop, calls, log = threading.Event(), [], _Rec()

    def fake(repo):
        calls.append(repo)
        if len(calls) == 4:
            stop.set()
        return next(results)

    vi.fetch_loop([os.path.join("x", "hte")], 0, stop, log, fetch=fake)
    assert len(calls) == 4
    assert log.warnings == ["git fetch failed for hte: boom"]
    assert log.infos == ["git fetch for hte recovered"]


B = {
    "branch": "m",
    "upstream": "o/m",
    "fetched_at": "2026-01-01T00:00:00+00:00",
    "ahead": 0,
    "behind": 0,
    "rewritten": 0,
    "error": None,
}


@pytest.mark.parametrize(
    "st,text",
    [
        ({"error": "boom"}, "unknown (boom)"),
        ({"branch": None}, "detached"),
        ({"branch": "m", "upstream": None}, "no upstream"),
        ({"branch": "m", "upstream": "o/m", "fetched_at": None}, "never fetched"),
        (dict(B, rewritten=2), "rewritten upstream: pull needed"),
        (dict(B), "up to date"),
        (dict(B, ahead=2), "2 ahead"),
        (dict(B, behind=3), "3 behind"),
        (dict(B, ahead=2, behind=3), "2 ahead, 3 behind"),
    ],
)
def test_upstream_text(st, text):
    assert vi.upstream_text(st) == text


def test_base_payload_repos_carry_upstream():
    p = vi.base_payload("K", "action", None)
    r = p["repos"][os.path.basename(vi.REPO_ROOT)]
    assert {"head", "dirty", "ahead", "behind", "fetched_at", "error"} <= set(r)
```

- [ ] **Step 2: Run to verify failure**

Run: `PYTHONPATH=$PWD $PY -m pytest helao/core/tests/test_upstream_state.py -q`
Expected: FAIL (`AttributeError: module ... has no attribute 'upstream_state'`).

- [ ] **Step 3: Implement** — in `helao/helpers/version_info.py`:

Add after `_NONE`:

```python
FETCH_TIMEOUT_S = 60
_UPSTREAM_KEYS = (
    "branch",
    "upstream",
    "ahead",
    "behind",
    "rewritten",
    "fetched_at",
    "error",
)
```

Replace `_git` with:

```python
def _git(cwd: str, *args: str, input: Optional[str] = None) -> Optional[str]:
    """stdout of ``git <args>`` run in ``cwd``, or None on any failure.

    Never prompts: these calls run inside servers and the launcher."""
    try:
        out = subprocess.run(
            ["git", "--no-optional-locks", *args],
            cwd=cwd,
            input=input,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except Exception:
        return None
    return out.stdout if out.returncode == 0 else None
```

Add after `_own_repo_heads` (before `base_payload`):

```python
def git_env(repo: Optional[str] = None) -> dict:
    """Environment for git network calls (fetch, pull) that must never wait on
    a prompt: a missing credential fails fast instead of hanging. Keeps the
    host's SSH command (env var, else the repo's ``core.sshCommand``), since
    ``GIT_SSH_COMMAND`` overrides that config."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    ssh = env.get("GIT_SSH_COMMAND")
    if not ssh and repo:
        ssh = (_git(repo, "config", "--get", "core.sshCommand") or "").strip()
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


def upstream_state(repo: str) -> dict:
    """How the checked-out branch stands against its upstream, from local refs
    only (no network, no index). ``fetched_at`` is the last fetch, so callers
    can say how old the answer is. Never raises."""
    st = dict.fromkeys(_UPSTREAM_KEYS)
    try:
        fh = _git(repo, "rev-parse", "--git-path", "FETCH_HEAD")
        if fh is None:
            st["error"] = "git unavailable or not a repository"
            return st
        path = os.path.join(repo, fh.strip())
        if os.path.exists(path):
            st["fetched_at"] = (
                datetime.fromtimestamp(os.path.getmtime(path)).astimezone().isoformat()
            )
        branch = _git(repo, "symbolic-ref", "--quiet", "--short", "HEAD")
        st["branch"] = (branch or "").strip() or None
        if st["branch"] is None:
            return st
        full = (_git(repo, "rev-parse", "--symbolic-full-name", "@{u}") or "").strip()
        if not full:
            return st
        short = _git(repo, "rev-parse", "--abbrev-ref", "@{u}")
        st["upstream"] = (short or full).strip()
        behind = _git(repo, "rev-list", "--count", f"HEAD..{full}")
        not_on = _git(repo, "rev-list", "--count", f"{full}..HEAD")
        ahead = unpushed_commits(repo, "HEAD", full)
        if behind is None or not_on is None or ahead is None:
            st["error"] = "git rev-list failed"
            return st
        st["behind"] = int(behind)
        st["ahead"] = len(ahead)
        st["rewritten"] = int(not_on) - len(ahead)
    except Exception as e:
        st["error"] = type(e).__name__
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
        )
    except subprocess.TimeoutExpired:
        return f"timed out after {timeout:g} s"
    except Exception as e:
        return f"{type(e).__name__}: {e}"
    if r.returncode == 0:
        return None
    lines = r.stderr.strip().splitlines()
    return lines[-1] if lines else f"exit {r.returncode}"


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
```

In `base_payload`, replace the `"repos": _own_repo_heads(),` line with:

```python
        "repos": _repos_with_upstream(),
```

and add above `base_payload`:

```python
def _repos_with_upstream() -> dict:
    """Cached HEADs (what this process loaded) plus live upstream state."""
    ups = upstream_states()
    return {n: {**h, **ups.get(n, {})} for n, h in _own_repo_heads().items()}
```

Update the module docstring's last sentence to also name `docs/superpowers/specs/2026-12-17-repo-origin-check-design.md`.

- [ ] **Step 4: Run to verify pass**

Run: `PYTHONPATH=$PWD $PY -m pytest helao/core/tests/test_upstream_state.py helao/core/tests/test_version_info.py helao/core/tests/test_launch_record.py -q`
Expected: all pass.

- [ ] **Step 5: Commit** (controller)

```bash
black helao/helpers/version_info.py helao/core/tests/test_upstream_state.py
git -C <wt> add helao/helpers/version_info.py helao/core/tests/test_upstream_state.py
git -C <wt> commit -m "feat(version): upstream state, non-interactive git, fetch loop"
```

---

### Task 2: `helao switch`/`update` share the helpers

**Files:**
- Modify: `helao/cli/git_ops.py:1-35` (imports, `git()`), `helao/cli/git_ops.py:152-200` (`switch_repo`)
- Test: `helao/cli/tests/test_git_ops.py`

**Interfaces:**
- Consumes: `git_env`, `ref_hashes`, `unpushed_commits` from Task 1.
- Produces: `git_ops.git(repo, *args, input=None)` now runs with `git_env(str(repo))`.

- [ ] **Step 1: Write the failing test** — append to `helao/cli/tests/test_git_ops.py`:

```python
def test_git_runs_noninteractive(monkeypatch, tmp_path):
    seen = {}
    real = subprocess.run

    def spy(cmd, **kw):
        if cmd[:2] == ["git", "-C"]:
            seen.update(kw.get("env") or {})
        return real(cmd, **kw)

    monkeypatch.setattr(git_ops.subprocess, "run", spy)
    git_ops.git(tmp_path, "--version")
    assert seen["GIT_TERMINAL_PROMPT"] == "0"
    assert "BatchMode=yes" in seen["GIT_SSH_COMMAND"]
```

- [ ] **Step 2: Run to verify failure**

Run: `PYTHONPATH=$PWD $PY -m pytest helao/cli/tests/test_git_ops.py::test_git_runs_noninteractive -q`
Expected: FAIL with `KeyError: 'GIT_TERMINAL_PROMPT'`.

- [ ] **Step 3: Implement**

Imports (top of module, so nothing is imported after git runs):

```python
from helao.cli import REPO_ROOT
from helao.helpers.version_info import git_env, ref_hashes, unpushed_commits
```

`git()`:

```python
def git(repo, *args, input=None):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        input=input,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=git_env(str(repo)),
    )
```

In `switch_repo`, delete the inner `origin_hashes` function and its comment; replace:

```python
    seen = origin_hashes()
```
with
```python
    # Every hash origin/<branch> ever held counts as pushed: unstable is
    # force-pushed, and a plain fetch (e.g. helao update) moves the ref too.
    seen = ref_hashes(str(repo), remote)
```

and replace the block from `pushed = list(dict.fromkeys(seen + origin_hashes()))` through `ahead = r.stdout.split()` with:

```python
            ahead = unpushed_commits(str(repo), local, remote, extra_hashes=seen)
            if ahead is None:
                print(
                    f"{name}: cannot tell which commits are unpushed",
                    file=sys.stderr,
                )
                return False
```

(`local`/`remote` are already full ref names `refs/heads/<b>` / `refs/remotes/origin/<b>`; keep them so the ambiguous-tag test still holds.) Check with `grep -n "cannot tell" helao/cli/tests/test_git_ops.py` that no test asserts on the dropped stderr text.

- [ ] **Step 4: Run to verify pass**

Run: `PYTHONPATH=$PWD $PY -m pytest helao/cli/tests/test_git_ops.py -q`
Expected: all pass, including every pre-existing `switch`/`update` test unchanged.

- [ ] **Step 5: Commit** (controller)

```bash
black helao/cli/git_ops.py helao/cli/tests/test_git_ops.py
git -C <wt> commit -am "refactor(cli): switch shares unpushed count; git never prompts"
```

---

### Task 3: launcher background fetch

**Files:**
- Modify: `launch.py` (import line 79; new function beside `wants_collector` ~line 2147; call after `hr.start()` ~line 3083)
- Create: `helao/core/tests/test_repo_fetch_start.py`

**Interfaces:**
- Consumes: `discover_git_repos`, `fetch_loop` (Task 1).
- Produces: `launch.start_repo_fetch(config: dict, extraopt: str, helao_repo_root: str, log) -> Optional[threading.Thread]`.

- [ ] **Step 1: Write the failing tests** — `helao/core/tests/test_repo_fetch_start.py`:

```python
"""launch.start_repo_fetch: on by default, off at 0 and for visualizer-only launchers."""

import logging

import pytest

import launch
from helao.helpers import version_info as vi


@pytest.fixture
def calls(monkeypatch):
    seen = []
    monkeypatch.setattr(
        launch,
        "fetch_loop",
        lambda repos, interval, stop, log: seen.append((repos, interval)),
    )
    return seen


def start(config, extraopt=""):
    t = launch.start_repo_fetch(
        config, extraopt, vi.REPO_ROOT, logging.getLogger("test_repo_fetch")
    )
    if t is not None:
        t.join(5)
    return t


def test_default_every_ten_minutes(calls):
    t = start({})
    assert t is not None and t.daemon
    assert calls == [(vi.discover_git_repos(vi.REPO_ROOT), 600.0)]


def test_configured_interval(calls):
    start({"version_check": {"fetch_minutes": 2}})
    assert calls[0][1] == 120.0


@pytest.mark.parametrize("extraopt", ["liveonly", "gpvis"])
def test_visualizer_only_launcher_does_not_fetch(calls, extraopt):
    assert start({}, extraopt) is None and calls == []


def test_zero_disables(calls):
    assert start({"version_check": {"fetch_minutes": 0}}) is None and calls == []


def test_bad_value_warns_and_uses_default(calls, caplog):
    with caplog.at_level(logging.WARNING):
        start({"version_check": {"fetch_minutes": "often"}})
    assert calls[0][1] == 600.0
    assert "fetch_minutes" in caplog.text
```

- [ ] **Step 2: Run to verify failure**

Run: `PYTHONPATH=$PWD $PY -m pytest helao/core/tests/test_repo_fetch_start.py -q`
Expected: FAIL (`AttributeError: ... 'start_repo_fetch'`).

- [ ] **Step 3: Implement**

Line 79 becomes:

```python
from helao.helpers.version_info import discover_git_repos, fetch_loop
```

After `wants_collector`:

```python
def start_repo_fetch(config, extraopt, helao_repo_root, log):
    """Fetch every repo in the background, so /versions and ``helao status``
    can say how far this checkout is from origin. Fetch only: it never pulls,
    so it cannot trigger a hot-reload restart. None when off (fetch_minutes 0,
    or a visualizer-only launcher, whose group's full launcher already fetches
    the same checkout)."""
    raw = (config.get("version_check") or {}).get("fetch_minutes", 10)
    try:
        minutes = float(raw)
    except (TypeError, ValueError):
        log.warning(f"version_check.fetch_minutes={raw!r} is not a number; using 10.")
        minutes = 10.0
    if minutes <= 0 or not wants_collector(extraopt):
        return None
    t = threading.Thread(
        target=fetch_loop,
        args=(
            discover_git_repos(helao_repo_root),
            minutes * 60,
            threading.Event(),
            log,
        ),
        daemon=True,
        name="repo-fetch",
    )
    t.start()
    return t
```

In `main()`, directly after `hr.start()`:

```python
    start_repo_fetch(config, extraopt, helao_repo_root, LAUNCH_LOGGER)
```

Confirm by reading `main()` that a `--reconnect` launch reaches this line (the hot-reload thread start is on the same path); if it does not, report it rather than moving the call. Confirm `validateConfig` does not reject an unknown top-level `version_check:` key (grep for a top-level key whitelist); report if it does.

- [ ] **Step 4: Run to verify pass**

Run: `PYTHONPATH=$PWD $PY -m pytest helao/core/tests/test_repo_fetch_start.py helao/core/tests/test_launch_record.py -q`
Expected: all pass.

- [ ] **Step 5: Commit** (controller)

```bash
black launch.py helao/core/tests/test_repo_fetch_start.py
git -C <wt> add launch.py helao/core/tests/test_repo_fetch_start.py
git -C <wt> commit -m "feat(launch): background git fetch for the origin check"
```

---

### Task 4: shared collector and rows

**Files:**
- Modify: `helao/ui/shared/versions.py`
- Test: `helao/core/tests/test_shared_versions.py`

**Interfaces:**
- Consumes: `upstream_states`, `upstream_text`, `upstream_warn` (Task 1).
- Produces:
  - `collect(world_cfg, dispatch=None, upstream=None)` returns `{"launch", "servers", "local_repos", "fetch_minutes"}`; `upstream` defaults to `version_info.upstream_states` and runs in `asyncio.to_thread`; an exception yields `{}`.
  - `repo_rows(view) -> list[list[str]]`, 10 columns: `repo, HEAD, date, dirty, branch, upstream, status, as_of, warn("warn"|""), stale("stale"|"")`.
  - `remote_rows(view) -> list[list[str]]`, 8 columns: `host, repo, branch, upstream, status, as_of, warn, stale`.
  - `is_local_host(host: str) -> bool`, `fetch_minutes(world_cfg) -> float`.

- [ ] **Step 1: Write the failing tests**

In `helao/core/tests/test_shared_versions.py`, change `_run` so existing tests do not run git on the real checkout:

```python
def _run(world, answers):
    return asyncio.run(
        V.collect(world, dispatch=_fake_dispatch(answers), upstream=lambda: {})
    )
```

and the two `collect` calls in `test_hung_server_unreachable` / `test_raising_dispatch_unreachable` gain `upstream=lambda: {}`.

Update the two existing `repo_rows` assertions:

```python
    assert V.repo_rows(view) == [
        ["helao-async", "abc1234", "d", "", "n/a", "n/a", "n/a", "", "", ""]
    ]
```
```python
    assert V.repo_rows(view) == [["r", "n/a", "", "", "n/a", "n/a", "n/a", "", "", ""]]
```

Append:

```python
from datetime import timedelta


def _ups(**kw):
    base = {
        "branch": "main",
        "upstream": "origin/main",
        "ahead": 0,
        "behind": 0,
        "rewritten": 0,
        "fetched_at": datetime.now().astimezone().isoformat(),
        "error": None,
    }
    return {**base, **kw}


def test_collect_attaches_local_upstream(tmp_path):
    w = {**_world(tmp_path), "version_check": {"fetch_minutes": 5}}
    view = asyncio.run(
        V.collect(w, dispatch=_fake_dispatch({}), upstream=lambda: {"x": _ups()})
    )
    assert view["local_repos"]["x"]["branch"] == "main"
    assert view["fetch_minutes"] == 5.0


def test_collect_survives_upstream_failure(tmp_path):
    def boom():
        raise RuntimeError("x")

    view = asyncio.run(V.collect(_world(tmp_path), dispatch=_fake_dispatch({}), upstream=boom))
    assert view["local_repos"] == {}


def test_repo_rows_merge_local_upstream():
    old = (datetime.now().astimezone() - timedelta(hours=1)).isoformat()
    view = {
        "launch": {"repos": {"a": {"head": "h1", "date": "d", "dirty": True}}},
        "servers": [],
        "local_repos": {"a": _ups(behind=2), "b": _ups(ahead=1, fetched_at=old)},
        "fetch_minutes": 10.0,
    }
    rows = V.repo_rows(view)
    assert rows[0][:8] == ["a", "h1", "d", "dirty", "main", "origin/main", "2 behind", view["local_repos"]["a"]["fetched_at"]]
    assert rows[0][8:] == ["warn", ""]
    assert rows[1][0:2] == ["b", "n/a"] and rows[1][6] == "1 ahead"
    assert rows[1][8:] == ["", "stale"]
    view["fetch_minutes"] = 0.0
    assert V.repo_rows(view)[1][9] == ""


def _srv(key, host, status="online", payload=None, external=False):
    return {
        "key": key,
        "host": host,
        "port": 1,
        "group": "action",
        "status": status,
        "external": external,
        "drift": False,
        "payload": payload or {},
    }


def test_remote_rows():
    repos = {"helao-async": _ups(behind=1)}
    view = {
        "launch": None,
        "servers": [
            _srv("L", "localhost", payload={"repos": repos}),
            _srv("R1", "192.0.2.10", payload={"repos": repos}),
            _srv("R2", "192.0.2.10", payload={"repos": repos}),
            _srv("OLD", "192.0.2.11", payload={"repos": {"helao-async": {"head": "x"}}}),
            _srv("OFF", "192.0.2.12", status="offline"),
        ],
        "fetch_minutes": 10.0,
    }
    rows = V.remote_rows(view)
    assert [r[:2] for r in rows] == [
        ["192.0.2.10", "helao-async"],
        ["192.0.2.11", "helao-async"],
    ]
    assert rows[0][4] == "1 behind" and rows[0][6] == "warn"
    assert rows[1][2:] == ["n/a", "n/a", "n/a", "", "", ""]


def test_is_local_host():
    import socket

    for h in ("localhost", "127.0.0.1", "::1", socket.gethostname()):
        assert V.is_local_host(h)
    assert not V.is_local_host("192.0.2.55")
```

Add `from datetime import datetime, timedelta` to the module's imports (not yet imported there) and drop the inline `from datetime import timedelta` above.

- [ ] **Step 2: Run to verify failure**

Run: `PYTHONPATH=$PWD $PY -m pytest helao/core/tests/test_shared_versions.py -q`
Expected: FAIL (`TypeError: collect() got an unexpected keyword argument 'upstream'`).

- [ ] **Step 3: Implement** — in `helao/ui/shared/versions.py`:

Imports:

```python
import socket
import time

from helao.helpers.version_info import (
    launch_record_path,
    upstream_states,
    upstream_text,
    upstream_warn,
    versions_snapshot_path,
)
```

Constants after `ASK_TIMEOUT_S`:

```python
DEFAULT_FETCH_MINUTES = 10.0
STALE_FACTOR = 3  # "as of" warns past 3 missed fetch intervals
```

Helpers:

```python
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
```

`collect` signature and end:

```python
async def collect(world_cfg: dict, dispatch=None, upstream=None) -> dict:
```

and before `return`:

```python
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
```

Replace `repo_rows` and add the cell helper and `remote_rows`:

```python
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
```

Update the module docstring to also cite the origin-check spec.

- [ ] **Step 4: Run to verify pass**

Run: `PYTHONPATH=$PWD $PY -m pytest helao/core/tests/test_shared_versions.py -q`
Expected: all pass.

- [ ] **Step 5: Commit** (controller)

```bash
black helao/ui/shared/versions.py helao/core/tests/test_shared_versions.py
git -C <wt> commit -am "feat(ui): /versions collector adds upstream state and remote repos"
```

---

### Task 5: Reflex page columns and remote table

**Files:**
- Modify: `helao/ui/reflex/versions.py`
- Test: `helao/core/tests/test_reflex_versions.py`

**Interfaces:**
- Consumes: `V.repo_rows` (10 cols), `V.remote_rows` (8 cols) from Task 4.
- Produces: `VersionsState.remote: list[list[str]]`, `_repo_row`, `_remote_row`.

- [ ] **Step 1: Write the failing test** — replace `test_versions_rows_render_with_data` in `helao/core/tests/test_reflex_versions.py`:

```python
def test_versions_rows_render_with_data():
    from helao.ui.reflex.versions import _remote_row, _repo_row, _server_row

    import reflex as rx

    t = "2026-01-01T00:00:00+00:00"
    rx.vstack(
        _repo_row(["r", "abc", t, "", "main", "origin/main", "1 behind", t, "warn", "stale"]),
        _repo_row(["r", "abc", t, "", "main", "origin/main", "up to date", t, "", ""]),
        _remote_row(["h", "r", "main", "origin/main", "1 ahead", t, "", ""]),
        _server_row(["k", "h:1", "action", "online", "abc", "drift", ""]),
    ).render()


def test_versions_state_has_remote():
    from helao.ui.reflex.versions import VersionsState

    assert "remote" in VersionsState.get_fields()
```

- [ ] **Step 2: Run to verify failure**

Run: `PYTHONPATH=$PWD $PY -m pytest helao/core/tests/test_reflex_versions.py -q`
Expected: FAIL (`ImportError: cannot import name '_remote_row'`).

- [ ] **Step 3: Implement** — in `helao/ui/reflex/versions.py`:

State var after `repos`:

```python
    remote: list[list[str]] = []
```

In `refresh`, after `self.repos = V.repo_rows(view)`:

```python
            self.remote = V.remote_rows(view)
```

Replace `_repo_row` and add helpers:

```python
def _status(text, warn) -> rx.Component:
    """Upstream status, amber when it needs action."""
    return rx.cond(
        warn != "",
        rx.text(text, class_name=REFLEX_WARNING_TEXT_CLASS),
        rx.text(text),
    )


def _as_of(value, stale) -> rx.Component:
    """Last fetch time, amber when the fetch thread is overdue."""
    return rx.cond(
        stale != "",
        rx.box(_when(value), class_name=REFLEX_WARNING_TEXT_CLASS),
        _when(value),
    )


def _repo_row(r: list[str]) -> rx.Component:
    # repo, HEAD, date, dirty, branch, upstream, status, as of, warn, stale
    return rx.table.row(
        rx.table.cell(r[0]),
        rx.table.cell(r[1]),
        rx.table.cell(_when(r[2])),
        rx.table.cell(r[3]),
        rx.table.cell(r[4]),
        rx.table.cell(r[5]),
        rx.table.cell(_status(r[6], r[8])),
        rx.table.cell(_as_of(r[7], r[9])),
    )


def _remote_row(r: list[str]) -> rx.Component:
    # host, repo, branch, upstream, status, as of, warn, stale
    return rx.table.row(
        rx.table.cell(r[0]),
        rx.table.cell(r[1]),
        rx.table.cell(r[2]),
        rx.table.cell(_status(r[4], r[6])),
        rx.table.cell(_as_of(r[5], r[7])),
    )
```

In `versions_page`, replace the repos `_table(...)` line with:

```python
        _table(
            ("repo", "HEAD", "date", "dirty", "branch", "upstream", "status", "as of"),
            VersionsState.repos,
            _repo_row,
        ),
        rx.cond(
            VersionsState.remote.length() > 0,
            rx.vstack(
                rx.heading("Remote hosts", size="4"),
                _table(
                    ("host", "repo", "branch", "status", "as of"),
                    VersionsState.remote,
                    _remote_row,
                ),
            ),
        ),
```

Update the module docstring to cite the origin-check spec too.

- [ ] **Step 4: Run to verify pass**

Run: `PYTHONPATH=$PWD $PY -m pytest helao/core/tests/test_reflex_versions.py helao/core/tests/test_palette.py -q`
Expected: all pass.

- [ ] **Step 5: Commit** (controller)

```bash
black helao/ui/reflex/versions.py helao/core/tests/test_reflex_versions.py
git -C <wt> commit -am "feat(reflex): /versions shows upstream status and remote hosts"
```

---

### Task 6: `helao status` checkout block, docs

**Files:**
- Modify: `helao/cli/group_ops.py` (`status`, new `checkout_block`, `_ago`), `helao/cli/__main__.py:62-68` (help row) and `:156-158` (parser), `CLAUDE.md` (the `/versions` paragraph and the CLI verbs list)
- Test: `helao/cli/tests/test_group_ops.py`, `helao/cli/tests/test_main.py`

**Interfaces:**
- Consumes: `discover_git_repos`, `upstream_state`, `upstream_text`, `fetch_repo` (Task 1).
- Produces: `group_ops.checkout_block(root, fetch=False, now=None) -> str`; `status` flags `--fetch`, `--no-repos`.

- [ ] **Step 1: Write the failing tests**

In `helao/cli/tests/test_group_ops.py`, the two `argparse.Namespace(prefix=None, stale=False)` calls in `test_status_exit_codes` become `argparse.Namespace(prefix=None, stale=False, fetch=False, no_repos=True)`. Append:

```python
import subprocess
from datetime import datetime, timedelta

from helao.cli.tests.test_git_ops import git_identity, make_origin, sh  # noqa: F401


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
```

Append to `helao/cli/tests/test_main.py`:

```python
def test_status_flags_parse():
    from helao.cli.__main__ import build_parser

    ns = build_parser().parse_args(["status", "--fetch", "--no-repos"])
    assert ns.fetch and ns.no_repos
    ns = build_parser().parse_args(["status"])
    assert not ns.fetch and not ns.no_repos
```

- [ ] **Step 2: Run to verify failure**

Run: `PYTHONPATH=$PWD $PY -m pytest helao/cli/tests/test_group_ops.py helao/cli/tests/test_main.py -q`
Expected: FAIL (`AttributeError: ... 'checkout_block'`, unrecognized `--fetch`).

- [ ] **Step 3: Implement**

`helao/cli/group_ops.py` (already imports `REPO_ROOT`, `datetime`, `Path`) — add before `status`:

```python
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
```

In `status`, after the `if not groups:` print and before `if ns.stale:`:

```python
    if not ns.no_repos:
        print(checkout_block(REPO_ROOT, fetch=ns.fetch))
```

`helao/cli/__main__.py` — the `status` COMMANDS row:

```python
    (
        "status",
        "status [<prefix>] [--stale] [--fetch] [--no-repos]",
        "running groups, their servers, and the checkout against origin",
        "",
        "helao.cli.group_ops:status",
    ),
```

parser:

```python
    s = add("status")
    s.add_argument("prefix", nargs="?")
    s.add_argument("--stale", action="store_true")
    s.add_argument("--fetch", action="store_true", help="git fetch each repo first")
    s.add_argument("--no-repos", action="store_true", help="omit the checkout block")
```

`CLAUDE.md`:
- In the `/versions` paragraph, after the drift sentence, add: "The repos table also shows each launch-host repo's branch against its upstream (`ahead`/`behind`/`rewritten upstream`), as of the repo's last fetch; the launcher fetches (never pulls) every `version_check.fetch_minutes` (default 10, 0 = off), and a remote host's repos come from its servers' `/versions`. Spec: `docs/superpowers/specs/2026-12-17-repo-origin-check-design.md`."
- In "### The `helao` CLI", the `list, status, stop, logs` bullet: after "running groups," add "plus the checkout's repos against origin (`--fetch` to fetch first, `--no-repos` to omit)".

Run `grep -n "status \[<prefix>\]" -r helao/cli/tests` and update any help-text expectation.

- [ ] **Step 4: Run to verify pass**

Run: `PYTHONPATH=$PWD $PY -m pytest helao/cli/tests -q`
Expected: all pass.

- [ ] **Step 5: Commit** (controller)

```bash
black helao/cli/group_ops.py helao/cli/__main__.py helao/cli/tests/test_group_ops.py helao/cli/tests/test_main.py
git -C <wt> commit -am "feat(cli): helao status shows the checkout against origin"
```

---

### Task 7 (controller): sweep and live check

- [ ] `PYTHONPATH=$PWD $PY run_tests.py --filter versions`, `--filter upstream`, `--filter cli`, `--filter launch_record`, `--filter repo_fetch` — all PASS.
- [ ] `pyright` on changed files: no new errors.
- [ ] Live on `goldenreflex` with a scratch config copy setting `version_check: {fetch_minutes: 1}`:
  - Admin → Versions: repos table shows branch/upstream/status/as of.
  - Commit locally in the worktree: Refresh shows `1 ahead`.
  - `git reset --hard HEAD~1` past origin (in a scratch clone): `1 behind`, amber.
  - `as of` advances after one minute.
  - `helao status` (and `--fetch`, `--no-repos`) prints the checkout block.
- [ ] Update memory `repo-origin-version-check.md` to done.
