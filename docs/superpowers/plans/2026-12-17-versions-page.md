# Versions Page Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Reflex `/versions` page under Admin that shows which code every server in the running group loaded: launch record, per-server `hlo_version` and start time, server/driver module commits, and orchestrator library commits.

**Architecture:** One Reflex-free helper module (`helao/helpers/version_info.py`) computes file commits, repo HEADs and process start times. `launch.py` writes a launch record to `STATES/launch_<prefix>.json`. FastAPI servers answer a new private `POST /versions` (orchestrators add their libraries); Bokeh and Reflex servers write `STATES/versions_<key>.json` at startup. A Reflex-free collector (`helao/ui/shared/versions.py`) merges both sources; a thin Reflex page renders it on mount and on Refresh.

**Tech Stack:** Python 3.14, FastAPI (`TestClient` in tests), Reflex (`rx.moment` with `local=True`), psutil, git CLI, pytest.

**Spec:** `docs/superpowers/specs/2026-12-17-versions-page-design.md`

## Global Constraints

- All times are ISO 8601 with a UTC offset (`datetime.astimezone().isoformat()`); launch time and server start times render in the browser's local timezone via `rx.moment(..., local=True)`.
- Commit date is `%cI` of `git log -1 -- <file>`, run with cwd = the file's folder (nested deployment repos resolve against their own repo).
- `modified` is true when `git status --porcelain -- <file>` prints anything.
- Version helpers never raise; on any failure the fields are `None` (rendered `n/a`).
- Paths in any response or snapshot are relative to the repo that holds the file, forward slashes. Never absolute.
- `/versions` responses carry no config values and no environment.
- No polling on the page: fetch on mount and on the Refresh button only.
- `/versions` calls: `async_private_dispatcher(..., timeout=5, retries=1)`.
- Snapshot liveness: PID exists and `abs(psutil.Process(pid).create_time() - started_at) <= 2` s.
- Launch record written on a fresh launch and on `--force-relaunch`; never on `--reconnect` attaching to live members, never by a `liveonly`/`gpvis` launcher.
- Colours only from `helao/ui/shared/palette.py`. All file IO `encoding="utf-8"`.
- `black` on changed files before each commit. Commit on `unstable` (parent repo only; no nested deployment repo is touched).
- Subagents: no `git push`; `git -C /mnt/STORAGE/repos/helao/helao-async` on every git call.

## Review Focus

1. A server module or library file with uncommitted edits: row must show `modified`, not a clean commit. (Task 1 test `test_file_commit_modified_and_untracked`.)
2. A Bokeh visualizer that crashed but left its snapshot, or whose PID was recycled: must read `offline`. (Task 5 tests `test_snapshot_dead_pid_offline`, `test_snapshot_recycled_pid_offline`.)
3. A station still on older code (no `/versions` route, 404): row reads "no /versions (older code)", page still renders. (Task 5 test `test_fast_server_404_older_code`.)
4. A `--reconnect` launch must not overwrite the original launch record, or drift detection silently resets. (Task 2 test `test_reconnect_keeps_launch_record`.)
5. A group started before this feature (no launch record): page renders with the note, no drift flags. (Task 5 test `test_missing_launch_record`.)

## Deviations from the spec, settled here

- **Code table instead of expandable orchestrator rows.** The page has a Servers table and a Code table. The Code table has one row per (server, kind, path) with kind in `server | driver | experiment | sequence`, sorted so each orchestrator's libraries sit under its key. This avoids nested `rx.foreach` with typed vars and lets every commit date render through one `rx.moment`. The information shown is exactly the spec's.
- **Separate snapshot writer.** `write_versions_snapshot` is called beside `write_loaded_modules_snapshot` in `bokeh_launcher.py` and `reflex_launcher.py` instead of inside it, because it needs the group and server module path, which the loaded-modules helper does not take. The `vis_subscriber.py` re-write is not needed (lazy vis imports do not change the server module).
- **Shared layer returns dicts, not a frozen dataclass.** The Reflex module converts them to `list[list[str]]` for `rx.foreach`.
- **Route gate:** `helao/deploy/hte/tests/test_route_checklist.py` extracts routes from hte module source by AST, so an `ActionHost`-wide route is invisible to it. No `_param_additions.json` entry is needed.

## File Structure

- Create `helao/helpers/version_info.py` — `file_commit`, `repo_heads`, `discover_git_repos` (moved from `launch.py`), `process_started_at`, `write_launch_record`, `write_versions_snapshot`, `base_payload`.
- Create `helao/core/tests/test_version_info.py`.
- Modify `launch.py` — import `discover_git_repos` from the helper; write the launch record in `launcher()`.
- Create `helao/core/tests/test_launch_record.py`.
- Modify `helao/hexagon/app/action_host.py` — `server_module_file` attribute, `version_payload()`, `POST /versions`.
- Modify `helao/hexagon/app/orch_host.py` — `version_payload()` override adding `libraries`.
- Modify `fast_launcher.py` — set `app.server_module_file`, warm the payload.
- Create `helao/deploy/base/tests/test_versions_route.py`.
- Modify `bokeh_launcher.py`, `reflex_launcher.py` — call `write_versions_snapshot`.
- Create `helao/ui/shared/versions.py`, `helao/core/tests/test_shared_versions.py`.
- Create `helao/ui/reflex/versions.py`; modify `helao/ui/reflex/app.py`, `helao/ui/shared/palette.py`.
- Create `helao/core/tests/test_reflex_versions.py`.
- Modify `CLAUDE.md` (one paragraph under the Reflex section).

---

### Task 1: Version helpers

**Files:**
- Create: `helao/helpers/version_info.py`
- Modify: `launch.py` (the `discover_git_repos` definition near line 1951)
- Test: `helao/core/tests/test_version_info.py`

**Interfaces:**
- Produces:
  - `file_commit(path: str) -> dict` → `{"path": str|None, "hash": str|None, "date": str|None, "modified": bool|None}`; `path` repo-relative. Cached per absolute path.
  - `repo_heads(repo_root: str) -> dict[str, dict]` → `{repo_dir_name: {"head": str|None, "date": str|None, "dirty": bool|None}}` over `discover_git_repos(repo_root)`.
  - `discover_git_repos(helao_repo_root: str) -> list[str]` (moved verbatim).
  - `process_started_at(pid: int | None = None) -> str|None` → ISO with offset from `psutil.Process(pid).create_time()`.
  - `REPO_ROOT: str` (parent of the `helao` package dir).

- [ ] **Step 1: Write the failing tests**

```python
"""version_info helpers: file commits, repo heads, process start time."""

import os
import subprocess
from datetime import datetime

import pytest

from helao.helpers import version_info as vi


def _git(repo, *args):
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"},
    )


@pytest.fixture()
def repo(tmp_path):
    r = tmp_path / "repo"
    (r / "pkg").mkdir(parents=True)
    _git(r, "init", "-q")
    (r / "pkg" / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(r, "add", ".")
    _git(r, "commit", "-q", "-m", "init")
    vi.file_commit.cache_clear()
    return r


def test_file_commit_clean(repo):
    out = vi.file_commit(str(repo / "pkg" / "a.py"))
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
        capture_output=True, text=True,
    ).stdout.strip()
    assert out["hash"] == head
    assert out["path"] == "pkg/a.py"
    assert out["modified"] is False
    assert datetime.fromisoformat(out["date"]).tzinfo is not None


def test_file_commit_modified_and_untracked(repo):
    (repo / "pkg" / "a.py").write_text("x = 2\n", encoding="utf-8")
    (repo / "pkg" / "b.py").write_text("y = 1\n", encoding="utf-8")
    assert vi.file_commit(str(repo / "pkg" / "a.py"))["modified"] is True
    b = vi.file_commit(str(repo / "pkg" / "b.py"))
    assert b["modified"] is True
    assert b["hash"] is None  # never committed


def test_file_commit_outside_git(tmp_path):
    f = tmp_path / "loose.py"
    f.write_text("", encoding="utf-8")
    vi.file_commit.cache_clear()
    out = vi.file_commit(str(f))
    assert out == {"path": None, "hash": None, "date": None, "modified": None}


def test_repo_heads_includes_nested_deploy(repo):
    dep = repo / "helao" / "deploy" / "privdep"
    dep.mkdir(parents=True)
    _git(dep, "init", "-q")
    (dep / "m.py").write_text("", encoding="utf-8")
    _git(dep, "add", ".")
    _git(dep, "commit", "-q", "-m", "d")
    heads = vi.repo_heads(str(repo))
    assert set(heads) == {"repo", "privdep"}
    assert heads["repo"]["dirty"] is True  # nested repo dir is untracked in parent
    assert heads["privdep"]["dirty"] is False
    assert heads["privdep"]["head"]


def test_process_started_at_is_aware_iso():
    s = vi.process_started_at()
    assert datetime.fromisoformat(s).tzinfo is not None


def test_launch_reexports_discover_git_repos():
    import launch

    assert launch.discover_git_repos is vi.discover_git_repos
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `PYTHONPATH=. python -m pytest helao/core/tests/test_version_info.py -q`
Expected: FAIL, `ModuleNotFoundError: No module named 'helao.helpers.version_info'`.

- [ ] **Step 3: Implement**

```python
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
            ["git", *args], cwd=cwd, capture_output=True, text=True,
            encoding="utf-8", timeout=10,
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
    top = _git(cwd, "rev-parse", "--show-toplevel")
    if top is None:
        return dict(_NONE)
    rel = os.path.relpath(path, top.strip()).replace(os.sep, "/")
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
```

In `launch.py`, delete the `discover_git_repos` function body and add near the other imports:

```python
from helao.helpers.version_info import discover_git_repos
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `PYTHONPATH=. python -m pytest helao/core/tests/test_version_info.py helao/core/tests/test_reflex_bundle.py -q`
Expected: PASS (the bundle tests reference `discover_git_repos` by name and must still pass).

- [ ] **Step 5: Commit**

```bash
black helao/helpers/version_info.py helao/core/tests/test_version_info.py launch.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/helpers/version_info.py helao/core/tests/test_version_info.py launch.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(version): file commit, repo head and start-time helpers"
```

---

### Task 2: Launch record

**Files:**
- Modify: `helao/helpers/version_info.py`
- Modify: `launch.py` (`launcher()`, around the `resolve_existing_group` call, ~line 1649)
- Test: `helao/core/tests/test_launch_record.py`

**Interfaces:**
- Consumes: `repo_heads`, `REPO_ROOT` (Task 1).
- Produces: `write_launch_record(states_dir: str, config_prefix: str, repo_root: str = REPO_ROOT) -> Optional[str]`; file `<states_dir>/launch_<prefix>.json` with keys `config_prefix`, `launched_at`, `hlo_version`, `repos`. `launch_record_path(states_dir, prefix) -> str`.

- [ ] **Step 1: Write the failing tests**

```python
"""launch.py writes STATES/launch_<prefix>.json on fresh launches only."""

import json
import os
from datetime import datetime

import pytest

import launch
from helao.helpers import version_info as vi


def test_write_launch_record_shape(tmp_path):
    p = vi.write_launch_record(str(tmp_path), "goldenx")
    rec = json.loads(open(p, encoding="utf-8").read())
    assert os.path.basename(p) == "launch_goldenx.json"
    assert rec["config_prefix"] == "goldenx"
    assert datetime.fromisoformat(rec["launched_at"]).tzinfo is not None
    assert rec["hlo_version"]
    assert os.path.basename(vi.REPO_ROOT) in rec["repos"]


@pytest.fixture()
def stub_launch(monkeypatch, tmp_path):
    calls = {"members": []}
    monkeypatch.setattr(
        launch, "resolve_existing_group", lambda **kw: calls["members"]
    )
    monkeypatch.setattr(launch, "validateConfig", lambda **kw: True)
    monkeypatch.setattr(launch, "launch_server_groups", lambda **kw: None)
    conf = {"root": str(tmp_path), "servers": {}}
    return calls, conf, tmp_path / "STATES" / "launch_cfgx.json"


def test_fresh_launch_writes_record(stub_launch):
    calls, conf, rec = stub_launch
    launch.launcher("cfgx", conf, vi.REPO_ROOT)
    assert rec.exists()


def test_reconnect_keeps_launch_record(stub_launch):
    calls, conf, rec = stub_launch
    rec.parent.mkdir(parents=True, exist_ok=True)
    rec.write_text('{"sentinel": 1}', encoding="utf-8")
    calls["members"] = [("ORCH", "127.0.0.1", 8001, 123)]
    launch.launcher("cfgx", conf, vi.REPO_ROOT, reconnect=True)
    assert json.loads(rec.read_text(encoding="utf-8")) == {"sentinel": 1}


def test_force_relaunch_rewrites_record(stub_launch):
    calls, conf, rec = stub_launch
    rec.parent.mkdir(parents=True, exist_ok=True)
    rec.write_text('{"sentinel": 1}', encoding="utf-8")
    calls["members"] = [("ORCH", "127.0.0.1", 8001, 123)]
    launch.launcher("cfgx", conf, vi.REPO_ROOT, force_relaunch=True)
    assert "launched_at" in json.loads(rec.read_text(encoding="utf-8"))


def test_liveonly_launcher_does_not_write(stub_launch):
    calls, conf, rec = stub_launch
    launch.launcher("cfgx", conf, vi.REPO_ROOT, extraopt="liveonly")
    assert not rec.exists()
```

If `helao_dirs(conf, "launcher")` needs more config keys than `root` and `servers`, add them to `conf` in the fixture; do not stub `helao_dirs` (the record path depends on its `states_root`).

- [ ] **Step 2: Run tests to verify they fail**

Run: `PYTHONPATH=. python -m pytest helao/core/tests/test_launch_record.py -q`
Expected: FAIL, `AttributeError: module 'helao.helpers.version_info' has no attribute 'write_launch_record'`.

- [ ] **Step 3: Implement**

Append to `helao/helpers/version_info.py`:

```python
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
```

In `launch.py` `launcher()`, capture the members and write the record after validation, before `launch_server_groups`:

```python
    members = resolve_existing_group(
        pidd=pidd,
        confDict=confDict,
        reconnect=reconnect,
        force_relaunch=force_relaunch,
    )
```

and, after the `validateConfig` block:

```python
    # The launch record anchors the /versions page's drift check. A reconnect
    # to live members is the same group run, and a visualizer-only launcher
    # shares the config with the full one: neither may overwrite it.
    if not (reconnect and members) and extraopt not in ("liveonly", "gpvis"):
        from helao.helpers.version_info import write_launch_record

        if write_launch_record(str(helaodirs.states_root), confPrefix) is None:
            LAUNCH_LOGGER.warning("could not write the launch record")
```

- [ ] **Step 4: Run tests**

Run: `PYTHONPATH=. python -m pytest helao/core/tests/test_launch_record.py helao/core/tests/test_launch_stale_group.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
black helao/helpers/version_info.py helao/core/tests/test_launch_record.py launch.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/helpers/version_info.py helao/core/tests/test_launch_record.py launch.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(launch): write STATES/launch_<prefix>.json on fresh launches"
```

---

### Task 3: `POST /versions` on ActionHost and OrchHost

**Files:**
- Modify: `helao/helpers/version_info.py` (add `base_payload`)
- Modify: `helao/hexagon/app/action_host.py` (`__init__` attributes ~line 176; `_register_utility_routes` ~line 1273)
- Modify: `helao/hexagon/app/orch_host.py` (after the `import_autolibs` block ~line 146; new method)
- Modify: `fast_launcher.py` (after `app = makeApp(server_key)`)
- Test: `helao/deploy/base/tests/test_versions_route.py`

**Interfaces:**
- Consumes: `file_commit`, `repo_heads`, `process_started_at` (Task 1).
- Produces:
  - `base_payload(server_key: str, group: str, server_module_file: Optional[str]) -> dict` with keys `server_key, group, hlo_version, started_at, pid, repos, server_module` (`server_module` is a `file_commit` dict or `_NONE` copy when the file is None).
  - `ActionHost.server_module_file: Optional[str]` (default None; set by `fast_launcher.py`).
  - `ActionHost.version_payload() -> dict` = `base_payload(...)` + `"drivers": [{"class": name, **file_commit(file)}]`.
  - `OrchHost.version_payload()` adds `"libraries": {"experiment": [...], "sequence": [...]}`, one `file_commit` dict per unique module file, sorted by path.
  - Route: `POST /versions` (tags `["private"]`) returns `self.version_payload()`.

- [ ] **Step 1: Write the failing tests**

```python
"""/versions on action servers and orchestrators."""

import os

import pytest
from fastapi.testclient import TestClient

import helao

REPO = os.path.dirname(os.path.dirname(os.path.abspath(helao.__file__)))
EXP_DIR = os.path.join(REPO, "helao", "deploy", "test", "experiments")
SEQ_DIR = os.path.join(REPO, "helao", "deploy", "test", "sequences")


class DummyDriver:
    """Driver class whose module file is this test file."""


@pytest.fixture()
def installed_config(tmp_path, monkeypatch):
    from helao.helpers import config_loader

    world = {
        "root": str(tmp_path),
        "dummy": True,
        "simulation": True,
        "experiment_libraries": ["TEST_exp"],
        "experiment_path": EXP_DIR,
        "sequence_libraries": ["TEST_seq"],
        "sequence_path": SEQ_DIR,
        "servers": {
            "ORCH": {"host": "127.0.0.1", "port": 8901, "group": "orchestrator",
                     "fast": "async_orch2", "params": {}},
            "SIM": {"host": "127.0.0.1", "port": 8902, "group": "action",
                    "fast": "ws_simulator", "params": {}},
        },
    }
    (tmp_path / "LOGS").mkdir()
    monkeypatch.setattr(config_loader, "CONFIG", world)
    return world


def test_action_versions_payload(installed_config):
    from helao.hexagon.app.action_host import ActionHost

    app = ActionHost("SIM", "SIM", "", 1, driver_classes=[DummyDriver])
    app.server_module_file = __file__
    body = TestClient(app).post("/versions").json()
    assert body["server_key"] == "SIM"
    assert body["group"] == "action"
    assert body["pid"] == os.getpid()
    assert body["hlo_version"]
    assert body["started_at"]
    assert body["server_module"]["path"].endswith("test_versions_route.py")
    assert not os.path.isabs(body["server_module"]["path"])
    assert [d["class"] for d in body["drivers"]] == ["DummyDriver"]
    assert body["drivers"][0]["path"] == body["server_module"]["path"]
    assert "libraries" not in body
    assert os.path.basename(REPO) in body["repos"]


def test_action_versions_without_module_or_drivers(installed_config):
    from helao.hexagon.app.action_host import ActionHost

    app = ActionHost("SIM", "SIM", "", 1)
    body = TestClient(app).post("/versions").json()
    assert body["drivers"] == []
    assert body["server_module"]["hash"] is None


def test_orch_versions_lists_library_files(installed_config):
    from helao.deploy.base.servers.orchestrator.async_orch2 import makeApp

    app = makeApp("ORCH")
    assert [r.path for r in app.routes].count("/versions") == 1  # type: ignore[attr-defined]
    body = TestClient(app).post("/versions").json()
    exp = [e["path"] for e in body["libraries"]["experiment"]]
    seq = [e["path"] for e in body["libraries"]["sequence"]]
    # helao/deploy/test is tracked in the parent repo: paths are parent-relative.
    assert exp == ["helao/deploy/test/experiments/TEST_exp.py"]
    assert seq == ["helao/deploy/test/sequences/TEST_seq.py"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `PYTHONPATH=. python -m pytest helao/deploy/base/tests/test_versions_route.py -q`
Expected: FAIL with 404 on `/versions` / `KeyError`.

- [ ] **Step 3: Implement**

Append to `helao/helpers/version_info.py`:

```python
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
        "repos": repo_heads(),
        "server_module": (
            file_commit(server_module_file) if server_module_file else dict(_NONE)
        ),
    }
```

`repo_heads()` is not cached: it runs two git calls per repo per request, which is fine for a page fetched on demand.

In `ActionHost.__init__`, beside `self._driver_classes = driver_classes`:

```python
        #: Module file of the server's makeApp; set by fast_launcher.py.
        self.server_module_file: Optional[str] = None
```

Add the method to `ActionHost`:

```python
    def version_payload(self) -> dict:
        """Code identity of this process for the /versions route."""
        import inspect

        from helao.helpers.version_info import base_payload, file_commit

        drivers = []
        for cls in self._driver_classes or []:
            try:
                f = inspect.getfile(cls)
            except (TypeError, OSError):
                continue
            drivers.append({"class": cls.__name__, **file_commit(f)})
        return {
            **base_payload(
                self.server_key, self.server_cfg.get("group", ""),
                self.server_module_file,
            ),
            "drivers": drivers,
        }
```

In `_register_utility_routes`, after `loaded_modules`:

```python
        @self.post("/versions", tags=["private"])
        def versions():
            """Return this server's code identity for the Reflex /versions page.

            hlo_version, process start time, repo HEADs on this host, and
            commit hash/date/modified for the server module and each driver
            module (orchestrators add their experiment/sequence libraries).
            Paths are repo-relative; no config or environment is returned.
            """
            return self.version_payload()
```

In `OrchHost`, add:

```python
    def version_payload(self) -> dict:
        """ActionHost's payload plus one entry per loaded library module file."""
        from helao.helpers.version_info import file_commit

        out = super().version_payload()
        out["libraries"] = {
            kind: sorted(
                (file_commit(p) for p in set(paths.values())),
                key=lambda e: e["path"] or "",
            )
            for kind, paths in (
                ("experiment", self.experiment_codepath_lib),
                ("sequence", self.sequence_codepath_lib),
            )
        }
        return out
```

In `fast_launcher.py`, replace

```python
    makeApp = import_module(app_module_path(deployment, server_config["fast"])).makeApp
    app = makeApp(server_key)
```

with

```python
    app_module = import_module(app_module_path(deployment, server_config["fast"]))
    app = app_module.makeApp(server_key)
    # /versions reports the module that built this app. Warm the payload now so
    # the commits describe the code loaded at startup, not a later checkout.
    if hasattr(app, "version_payload"):
        app.server_module_file = app_module.__file__
        app.version_payload()
```

- [ ] **Step 4: Run tests**

Run: `PYTHONPATH=. python -m pytest helao/deploy/base/tests/test_versions_route.py helao/deploy/base/tests/test_factory.py helao/hexagon/tests/test_orch_host_surface.py -q`
Expected: PASS. If `test_orch_host_surface.py` pins the route set, add `/versions` to its expected set with a one-line comment naming this plan.

- [ ] **Step 5: Commit**

```bash
black helao/helpers/version_info.py helao/hexagon/app/action_host.py helao/hexagon/app/orch_host.py fast_launcher.py helao/deploy/base/tests/test_versions_route.py
git -C /mnt/STORAGE/repos/helao/helao-async add -A helao/helpers/version_info.py helao/hexagon/app/action_host.py helao/hexagon/app/orch_host.py fast_launcher.py helao/deploy/base/tests/test_versions_route.py helao/hexagon/tests/test_orch_host_surface.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(host): POST /versions with server, driver and library commits"
```

---

### Task 4: Version snapshot for Bokeh and Reflex servers

**Files:**
- Modify: `helao/helpers/version_info.py`
- Modify: `bokeh_launcher.py` (~line 115 and ~line 126), `reflex_launcher.py` (~line 1017)
- Test: `helao/core/tests/test_version_info.py` (append)

**Interfaces:**
- Consumes: `base_payload` (Task 3).
- Produces: `write_versions_snapshot(states_dir: str, server_key: str, group: str, server_module_file: Optional[str]) -> Optional[str]`, writing `<states_dir>/versions_<key>.json` = `base_payload(...)`. `versions_snapshot_path(states_dir, key) -> str`.

- [ ] **Step 1: Write the failing test** (append to `test_version_info.py`)

```python
def test_write_versions_snapshot(tmp_path):
    import json

    p = vi.write_versions_snapshot(str(tmp_path), "VIS", "visualizer", __file__)
    assert os.path.basename(p) == "versions_VIS.json"
    snap = json.loads(open(p, encoding="utf-8").read())
    assert snap["server_key"] == "VIS"
    assert snap["group"] == "visualizer"
    assert snap["pid"] == os.getpid()
    assert snap["server_module"]["path"].endswith("test_version_info.py")
    assert "drivers" not in snap


def test_write_versions_snapshot_never_raises(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    assert vi.write_versions_snapshot(str(blocker), "VIS", "visualizer", None) is None
```

- [ ] **Step 2: Run to verify failure**

Run: `PYTHONPATH=. python -m pytest helao/core/tests/test_version_info.py -q`
Expected: FAIL, no attribute `write_versions_snapshot`.

- [ ] **Step 3: Implement**

```python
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
```

`bokeh_launcher.py`: keep the module object.

```python
    app_module = import_module(app_module_path(app_deployment, server_config["bokeh"]))
    makeApp = app_module.makeBokehApp
```

and inside the existing `if root is not None:` snapshot block, after the loaded-modules write:

```python
        from helao.helpers.version_info import write_versions_snapshot

        if write_versions_snapshot(
            os.path.join(root, "STATES"), server_key,
            server_config.get("group", ""), app_module.__file__,
        ) is None:
            LOGGER.warning("failed to write versions snapshot")
```

`reflex_launcher.py`, same block after the loaded-modules write. The Reflex server's code is `helao/ui/reflex/app.py`:

```python
        from helao.helpers.version_info import REPO_ROOT, write_versions_snapshot

        reflex_app_file = os.path.join(REPO_ROOT, "helao", "ui", "reflex", "app.py")
        if write_versions_snapshot(
            os.path.join(root, "STATES"), server_key,
            CONFIG["servers"][server_key].get("group", ""), reflex_app_file,
        ) is None:
            LOGGER.warning("failed to write versions snapshot")
```

Use whatever name `reflex_launcher.py` already binds for the server's config dict at that point if it has one; do not re-read the config.

- [ ] **Step 4: Run tests**

Run: `PYTHONPATH=. python -m pytest helao/core/tests/test_version_info.py helao/core/tests/test_reflex_launcher.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
black helao/helpers/version_info.py helao/core/tests/test_version_info.py bokeh_launcher.py reflex_launcher.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/helpers/version_info.py helao/core/tests/test_version_info.py bokeh_launcher.py reflex_launcher.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(version): STATES/versions_<key>.json for Bokeh and Reflex servers"
```

---

### Task 5: Shared collector

**Files:**
- Create: `helao/ui/shared/versions.py`
- Test: `helao/core/tests/test_shared_versions.py`

**Interfaces:**
- Consumes: `launch_record_path`, `versions_snapshot_path` (Tasks 2, 4); `async_private_dispatcher` (`helao/helpers/dispatcher.py`), which returns `(body, ErrorCodes)`.
- Produces:
  - `CODE_KEYS = ("fast", "bokeh", "reflex")`
  - `async def collect(world_cfg: dict, dispatch=None) -> dict` → `{"launch": dict|None, "servers": list[dict]}`. Each server dict: `key, host, port, group, status, external, drift, payload` where `status` ∈ `"online" | "offline" | "unreachable" | "older code"`, `payload` the `/versions` body or snapshot (or `{}`).
  - `server_rows(view) -> list[list[str]]` columns: key, host:port, group, status, hlo_version, drift ("drift"/""), started_at (ISO or "").
  - `code_rows(view) -> list[list[str]]` columns: server key, kind, name, path, hash, date (ISO or ""), modified ("modified"/"").
  - `repo_rows(view) -> list[list[str]]` columns: repo, head, date, dirty.
  - `config_prefix(world_cfg) -> str` (basename of `loaded_config_path` without extension).

- [ ] **Step 1: Write the failing tests**

```python
"""Shared /versions collector: merges /versions responses and snapshots."""

import asyncio
import json
import os

import psutil
import pytest

from helao.core.error import ErrorCodes
from helao.helpers import version_info as vi
from helao.ui.shared import versions as V


def _world(tmp_path):
    return {
        "root": str(tmp_path),
        "loaded_config_path": str(tmp_path / "goldenx.yml"),
        "servers": {
            "ORCH": {"host": "h", "port": 1, "group": "orchestrator", "fast": "async_orch2"},
            "SIM": {"host": "h", "port": 2, "group": "action", "fast": "ws_simulator"},
            "VIS": {"host": "h", "port": 3, "group": "visualizer", "bokeh": "live_visualizer"},
            "EXT": {"host": "r", "port": 4, "group": "action"},
        },
    }


def _payload(key, group, hlo="abc1234"):
    return {"server_key": key, "group": group, "hlo_version": hlo,
            "started_at": "2026-12-17T09:00:00-08:00", "pid": 1, "repos": {},
            "server_module": {"path": f"{key}.py", "hash": "h1", "date": "2026-12-01T00:00:00-08:00", "modified": False},
            "drivers": []}


def _states(tmp_path):
    d = tmp_path / "STATES"
    d.mkdir(exist_ok=True)
    return d


def _launch(tmp_path, hlo="abc1234"):
    (_states(tmp_path) / "launch_goldenx.json").write_text(json.dumps(
        {"config_prefix": "goldenx", "launched_at": "2026-12-17T09:00:00-08:00",
         "hlo_version": hlo, "repos": {"helao-async": {"head": hlo, "date": "d", "dirty": False}}}),
        encoding="utf-8")


def _snapshot(tmp_path, key, pid, started_at):
    p = {**_payload(key, "visualizer"), "pid": pid, "started_at": started_at}
    p.pop("drivers")
    (_states(tmp_path) / f"versions_{key}.json").write_text(json.dumps(p), encoding="utf-8")


def _fake_dispatch(answers):
    async def dispatch(server_key, host, port, private_action, **kw):
        assert private_action == "versions"
        return answers[server_key]
    return dispatch


def _live_snapshot(tmp_path, key="VIS"):
    _snapshot(tmp_path, key, os.getpid(), vi.process_started_at())


def _run(world, answers):
    return asyncio.run(V.collect(world, dispatch=_fake_dispatch(answers)))


def _by_key(view):
    return {s["key"]: s for s in view["servers"]}


OK = ErrorCodes.none


def test_online_and_drift(tmp_path):
    w = _world(tmp_path); _launch(tmp_path); _live_snapshot(tmp_path)
    view = _run(w, {"ORCH": (_payload("ORCH", "orchestrator"), OK),
                    "SIM": (_payload("SIM", "action", hlo="def5678"), OK),
                    "EXT": (_payload("EXT", "action", hlo="zzz"), OK)})
    s = _by_key(view)
    assert s["ORCH"]["status"] == "online" and not s["ORCH"]["drift"]
    assert s["SIM"]["drift"] is True
    assert s["VIS"]["status"] == "online"
    assert s["EXT"]["external"] is True and s["EXT"]["drift"] is False


def test_fast_server_unreachable(tmp_path):
    w = _world(tmp_path); _launch(tmp_path)
    view = _run(w, {"ORCH": ({}, ErrorCodes.unspecified),
                    "SIM": (_payload("SIM", "action"), OK),
                    "EXT": (_payload("EXT", "action"), OK)})
    assert _by_key(view)["ORCH"]["status"] == "unreachable"
    assert _by_key(view)["SIM"]["status"] == "online"


def test_fast_server_404_older_code(tmp_path):
    w = _world(tmp_path); _launch(tmp_path)
    view = _run(w, {"ORCH": ({"detail": "Not Found"}, ErrorCodes.http),
                    "SIM": (_payload("SIM", "action"), OK),
                    "EXT": (_payload("EXT", "action"), OK)})
    assert _by_key(view)["ORCH"]["status"] == "older code"


def test_snapshot_dead_pid_offline(tmp_path):
    w = _world(tmp_path); _launch(tmp_path)
    dead = max(psutil.pids()) + 100000
    _snapshot(tmp_path, "VIS", dead, "2026-12-17T09:00:00-08:00")
    view = _run(w, {k: (_payload(k, "action"), OK) for k in ("ORCH", "SIM", "EXT")})
    assert _by_key(view)["VIS"]["status"] == "offline"


def test_snapshot_recycled_pid_offline(tmp_path):
    w = _world(tmp_path); _launch(tmp_path)
    _snapshot(tmp_path, "VIS", os.getpid(), "2020-01-01T00:00:00+00:00")
    view = _run(w, {k: (_payload(k, "action"), OK) for k in ("ORCH", "SIM", "EXT")})
    assert _by_key(view)["VIS"]["status"] == "offline"


def test_missing_snapshot_offline(tmp_path):
    w = _world(tmp_path); _launch(tmp_path)
    view = _run(w, {k: (_payload(k, "action"), OK) for k in ("ORCH", "SIM", "EXT")})
    assert _by_key(view)["VIS"]["status"] == "offline"


def test_missing_launch_record(tmp_path):
    w = _world(tmp_path); _live_snapshot(tmp_path)
    view = _run(w, {"ORCH": (_payload("ORCH", "orchestrator"), OK),
                    "SIM": (_payload("SIM", "action", hlo="other"), OK),
                    "EXT": (_payload("EXT", "action"), OK)})
    assert view["launch"] is None
    assert not any(s["drift"] for s in view["servers"])


def test_rows(tmp_path):
    w = _world(tmp_path); _launch(tmp_path); _live_snapshot(tmp_path)
    orch = {**_payload("ORCH", "orchestrator"), "libraries": {
        "experiment": [{"path": "e/A_exp.py", "hash": "e1", "date": "2026-11-01T00:00:00+00:00", "modified": True}],
        "sequence": [{"path": "s/A_seq.py", "hash": "s1", "date": None, "modified": False}]}}
    sim = {**_payload("SIM", "action"), "drivers": [
        {"class": "Drv", "path": "d/drv.py", "hash": "d1", "date": "2026-10-01T00:00:00+00:00", "modified": False}]}
    view = _run(w, {"ORCH": (orch, OK), "SIM": (sim, OK), "EXT": (_payload("EXT", "action"), OK)})
    srows = V.server_rows(view)
    assert [r[0] for r in srows] == ["ORCH", "SIM", "EXT", "VIS"]  # orchestrator, action, visualizer, operator
    code = V.code_rows(view)
    assert ["ORCH", "experiment", "A_exp.py", "e/A_exp.py", "e1", "2026-11-01T00:00:00+00:00", "modified"] in code
    assert ["ORCH", "sequence", "A_seq.py", "s/A_seq.py", "s1", "", ""] in code
    assert ["SIM", "driver", "Drv", "d/drv.py", "d1", "2026-10-01T00:00:00+00:00", ""] in code
    assert V.repo_rows(view) == [["helao-async", "abc1234", "d", ""]]
    assert all(isinstance(c, str) for r in srows + code for c in r)
```

- [ ] **Step 2: Run to verify failure**

Run: `PYTHONPATH=. python -m pytest helao/core/tests/test_shared_versions.py -q`
Expected: FAIL, `ImportError` for `helao.ui.shared.versions`.

- [ ] **Step 3: Implement**

```python
"""Reflex-free logic for the /versions page.

FastAPI servers answer POST /versions; Bokeh and Reflex servers left a
STATES/versions_<key>.json at startup. Spec:
docs/superpowers/specs/2026-12-17-versions-page-design.md.
"""

import asyncio
import json
import os
from datetime import datetime
from typing import Optional

import psutil

from helao.core.error import ErrorCodes
from helao.helpers.version_info import launch_record_path, versions_snapshot_path

CODE_KEYS = ("fast", "bokeh", "reflex")
GROUP_ORDER = ("orchestrator", "action", "visualizer", "operator")
PID_TOLERANCE_S = 2.0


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
        body, err = await dispatch(
            key, cfg["host"], cfg["port"], "versions",
            json_dict={}, timeout=5, retries=1,
        )
    except Exception:
        return "unreachable", {}
    if err == ErrorCodes.none and isinstance(body, dict) and "server_key" in body:
        return "online", body
    if err == ErrorCodes.http:
        return "older code", {}  # the server answered, but has no /versions
    return "unreachable", {}


async def collect(world_cfg: dict, dispatch=None) -> dict:
    """Gather the launch record and one entry per configured server."""
    if dispatch is None:
        from helao.helpers.dispatcher import async_private_dispatcher as dispatch

    states = _states(world_cfg)
    launch = _read_json(launch_record_path(states, config_prefix(world_cfg)))
    servers = world_cfg.get("servers") or {}
    fast = [
        (k, c) for k, c in servers.items()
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
            launch and not external and payload
            and payload.get("hlo_version") != launch.get("hlo_version")
        )
        out.append({
            "key": key, "host": cfg.get("host", ""), "port": cfg.get("port", ""),
            "group": cfg.get("group", ""), "status": status,
            "external": external, "drift": drift, "payload": payload or {},
        })
    return {"launch": launch, "servers": out}


def _order(s: dict) -> tuple:
    g = s["group"]
    return (GROUP_ORDER.index(g) if g in GROUP_ORDER else len(GROUP_ORDER),)


def _s(v) -> str:
    return "" if v is None else str(v)


def server_rows(view: dict) -> list[list[str]]:
    rows = []
    for s in sorted(view["servers"], key=_order):
        p = s["payload"]
        status = "external" if s["external"] and s["status"] == "online" else s["status"]
        rows.append([
            s["key"], f"{s['host']}:{s['port']}", s["group"], status,
            _s(p.get("hlo_version")), "drift" if s["drift"] else "",
            _s(p.get("started_at")),
        ])
    return rows


def _code(key: str, kind: str, name: str, e: dict) -> list[str]:
    return [key, kind, name, _s(e.get("path")), _s(e.get("hash")),
            _s(e.get("date")), "modified" if e.get("modified") else ""]


def code_rows(view: dict) -> list[list[str]]:
    rows = []
    for s in sorted(view["servers"], key=_order):
        p, key = s["payload"], s["key"]
        if p.get("server_module"):
            m = p["server_module"]
            rows.append(_code(key, "server", os.path.basename(m.get("path") or "") or "n/a", m))
        for d in p.get("drivers") or []:
            rows.append(_code(key, "driver", d.get("class", ""), d))
        for kind in ("experiment", "sequence"):
            for e in (p.get("libraries") or {}).get(kind, []):
                rows.append(_code(key, kind, os.path.basename(e.get("path") or ""), e))
    return rows


def repo_rows(view: dict) -> list[list[str]]:
    repos = (view["launch"] or {}).get("repos") or {}
    return [
        [name, _s(r.get("head")), _s(r.get("date")), "dirty" if r.get("dirty") else ""]
        for name, r in repos.items()
    ]
```

`ErrorCodes.none`, `.http` and `.unspecified` exist (`helao/core/error.py:40,53,60`). Before implementing, read `async_private_dispatcher`'s HTTP branch (`helao/helpers/dispatcher.py:433`) and confirm a 404 returns `ErrorCodes.http`. If it returns another code, stop and report it: whether "older code" can be told apart from "unreachable" is then a decision for the user, not the implementer.

- [ ] **Step 4: Run tests**

Run: `PYTHONPATH=. python -m pytest helao/core/tests/test_shared_versions.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
black helao/ui/shared/versions.py helao/core/tests/test_shared_versions.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/ui/shared/versions.py helao/core/tests/test_shared_versions.py
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(ui): shared /versions collector over routes and snapshots"
```

---

### Task 6: Reflex page and registration

**Files:**
- Create: `helao/ui/reflex/versions.py`
- Modify: `helao/ui/reflex/app.py` (`SHELL_ROUTES` ~173, `NAV_MENUS` Admin ~503, `NAV_ICONS` ~524, `build_app` asserts ~751 and configure calls ~771, `add_page` ~896)
- Modify: `helao/ui/shared/palette.py` (`REFLEX_PAGE_TINTS` ~194)
- Modify: `CLAUDE.md` (Reflex UI stack section)
- Test: `helao/core/tests/test_reflex_versions.py`

**Interfaces:**
- Consumes: `collect`, `server_rows`, `code_rows`, `repo_rows`, `config_prefix` (Task 5).
- Produces: `configure_versions(world_cfg: dict) -> None`, `VersionsState`, `versions_page() -> rx.Component`.

- [ ] **Step 1: Write the failing test**

```python
"""The /versions page builds, is registered under Admin, and binds Refresh."""


def test_versions_registered_under_admin():
    from helao.ui.reflex import app

    assert "/versions" in app.SHELL_ROUTES
    admin = dict((m[0], m) for m in app.NAV_MENUS)["Admin"]
    assert ("Versions", "/versions") in admin[1]
    assert "Versions" in app.NAV_ICONS


def test_versions_tint_exists():
    from helao.ui.shared.palette import REFLEX_PAGE_TINTS

    assert "/versions" in REFLEX_PAGE_TINTS


def test_versions_page_renders():
    # Rendering, not importing, is what surfaces event-binding errors
    # (EventHandlerArgTypeMismatchError) -- see helao/ui/reflex/CLAUDE.md.
    from helao.ui.reflex.versions import configure_versions, versions_page

    configure_versions({"root": "/nonexistent", "servers": {}})
    versions_page().render()
```

- [ ] **Step 2: Run to verify failure**

Run: `PYTHONPATH=. python -m pytest helao/core/tests/test_reflex_versions.py -q`
Expected: FAIL, `/versions` not in `SHELL_ROUTES` / import error.

- [ ] **Step 3: Implement the page**

`helao/ui/reflex/versions.py`:

```python
"""The /versions page: which code every server in this group loaded.

Fetches on mount and on Refresh only; there is no timer. Logic lives in
``helao/ui/shared/versions.py``. Spec:
docs/superpowers/specs/2026-12-17-versions-page-design.md.
"""

from datetime import datetime

import reflex as rx

from helao.ui.shared import versions as V
from helao.ui.shared.palette import reflex_muted_text_class

_CONFIG: dict = {"world_cfg": {}}
TIME_FMT = "YYYY-MM-DD HH:mm:ss"
NO_RECORD = "launch record not found (group started before this feature)"


def configure_versions(world_cfg: dict) -> None:
    """Bind the page to the loaded world config. Never raises."""
    _CONFIG["world_cfg"] = world_cfg if isinstance(world_cfg, dict) else {}


class VersionsState(rx.State):
    servers: list[list[str]] = []
    code: list[list[str]] = []
    repos: list[list[str]] = []
    prefix: str = ""
    launched_at: str = ""
    launch_hlo: str = ""
    note: str = ""
    fetched_at: str = ""
    busy: bool = False

    @rx.event(background=True)
    async def refresh(self, _tick: str = ""):
        async with self:
            if self.busy:
                return
            self.busy = True
        world = _CONFIG["world_cfg"]
        try:
            view = await V.collect(world)
        finally:
            async with self:
                self.busy = False
        launch = view["launch"] or {}
        async with self:
            self.servers = V.server_rows(view)
            self.code = V.code_rows(view)
            self.repos = V.repo_rows(view)
            self.prefix = V.config_prefix(world)
            self.launched_at = launch.get("launched_at") or ""
            self.launch_hlo = launch.get("hlo_version") or ""
            self.note = "" if view["launch"] else NO_RECORD
            self.fetched_at = datetime.now().astimezone().isoformat()


def _when(value) -> rx.Component:
    """An ISO time in the browser's local timezone, or n/a."""
    return rx.cond(
        value != "",
        rx.moment(value, format=TIME_FMT, local=True),
        rx.text("n/a"),
    )


def _table(headers: tuple, rows, cell) -> rx.Component:
    return rx.table.root(
        rx.table.header(
            rx.table.row(*(rx.table.column_header_cell(h) for h in headers))
        ),
        rx.table.body(rx.foreach(rows, cell)),
    )


def _repo_row(r) -> rx.Component:
    return rx.table.row(*(rx.table.cell(r[i]) for i in range(4)))


def _server_row(r) -> rx.Component:
    return rx.table.row(
        *(rx.table.cell(r[i]) for i in range(5)),
        rx.table.cell(rx.cond(r[5] != "", rx.badge("drift", color_scheme="red"), "")),
        rx.table.cell(_when(r[6])),
    )


def _code_row(r) -> rx.Component:
    return rx.table.row(
        *(rx.table.cell(r[i]) for i in range(5)),
        rx.table.cell(_when(r[5])),
        rx.table.cell(rx.cond(r[6] != "", rx.badge("modified", color_scheme="amber"), "")),
    )


def versions_page() -> rx.Component:
    return rx.vstack(
        rx.hstack(
            rx.button("Refresh", on_click=VersionsState.refresh(""),
                      loading=VersionsState.busy),
            rx.text("fetched ", class_name=reflex_muted_text_class()),
            _when(VersionsState.fetched_at),
            align="center",
        ),
        rx.heading("Launch", size="4"),
        rx.text(VersionsState.note, weight="bold"),
        rx.hstack(
            rx.text("config ", VersionsState.prefix),
            rx.text("launched "), _when(VersionsState.launched_at),
            rx.text("hlo_version ", VersionsState.launch_hlo),
            spacing="3",
        ),
        _table(("repo", "HEAD", "date", "dirty"), VersionsState.repos, _repo_row),
        rx.heading("Servers", size="4"),
        _table(("server", "host:port", "group", "status", "hlo_version", "", "started"),
               VersionsState.servers, _server_row),
        rx.heading("Code", size="4"),
        _table(("server", "kind", "name", "path", "commit", "date", ""),
               VersionsState.code, _code_row),
        on_mount=VersionsState.refresh(""),
        padding="1em",
        spacing="3",
    )
```

`rx.badge(color_scheme=...)` uses Radix theme colours, not literals; if `test_palette.py`'s sweep flags the `color_scheme` strings, replace both badges with `rx.text(..., class_name=...)` using a class helper from `palette.py` (add a named constant there if none fits) and re-run the palette test.

Commit dates are rendered with `local=True` too; the spec's local-time rule covers every displayed time.

- [ ] **Step 4: Register in `app.py` and `palette.py`**

- `SHELL_ROUTES`: add `"/versions",` after `"/logs",`.
- `NAV_MENUS` Admin always-shown tuple: add `("Versions", "/versions"),` after `("Logs", "/logs"),`.
- `NAV_ICONS`: add `"Versions": "git-commit-horizontal",`.
- `palette.py`: every `*-50` shade in `TW` is already taken by a page tint. Add `"purple-50": "#faf5ff",` (stock Tailwind purple-50) to the `TW` table beside the other 50-level entries, then add `"/versions": "purple-50",` to `REFLEX_PAGE_TINTS`. `test_palette.py` then measures it in the contrast matrix.
- Imports at the top of `app.py` beside the other page imports:

```python
from helao.ui.reflex.versions import VersionsState, configure_versions, versions_page
```

- In `build_app`, beside `assert LogsState is not None`: `assert VersionsState is not None`; beside `configure_logs(...)`: `configure_versions(world_cfg)`.
- After the `/logs` `add_page`:

```python
    application.add_page(
        lambda: _page("Versions", versions_page(), "/versions"),
        route="/versions",
        title="HELAO versions",
    )
```

- [ ] **Step 5: Document in `CLAUDE.md`**

Add under "### Reflex UI stack", after the `/runners` paragraph:

```markdown
`/versions` (Admin) shows which code each server loaded: the launch record `launch.py` writes to `STATES/launch_<prefix>.json` (launch time, parent `hlo_version`, each repo's HEAD), then per server its `hlo_version`, start time, and commit/date/modified for its module, drivers and (orchestrators) experiment/sequence library files. FastAPI servers answer `POST /versions`; Bokeh and Reflex servers write `STATES/versions_<key>.json`, read only while its PID is the process that wrote it. It fetches on mount and Refresh only. A server whose `hlo_version` differs from the launch record's is flagged `drift`. Spec: `docs/superpowers/specs/2026-12-17-versions-page-design.md`.
```

- [ ] **Step 6: Run tests**

Run: `PYTHONPATH=. python -m pytest helao/core/tests/test_reflex_versions.py helao/core/tests/test_reflex_credentials_gate.py helao/core/tests/test_palette.py helao/core/tests/test_reflex_relay_routes.py -q`
Expected: PASS. (`test_reflex_routes_e2e.py` is a live check; run it in Task 7.)

- [ ] **Step 7: Commit**

```bash
black helao/ui/reflex/versions.py helao/ui/reflex/app.py helao/ui/shared/palette.py helao/core/tests/test_reflex_versions.py
git -C /mnt/STORAGE/repos/helao/helao-async add helao/ui/reflex/versions.py helao/ui/reflex/app.py helao/ui/shared/palette.py helao/core/tests/test_reflex_versions.py CLAUDE.md
git -C /mnt/STORAGE/repos/helao/helao-async commit -m "feat(reflex): /versions page under Admin"
```

---

### Task 7: Live verification on goldenreflex

**Files:** none changed unless a defect is found (then fix in the owning task's files and re-run that task's tests).

- [ ] **Step 1: Sweep**

Run: `PYTHONPATH=. python run_tests.py --filter version` then `PYTHONPATH=. python run_tests.py --filter reflex`
Expected: no FAIL beyond the baseline recorded before Task 1 (record the baseline first with the same two commands on the starting commit, into `$CLAUDE_JOB_DIR`).

- [ ] **Step 2: Launch and measure startup cost**

Run `./helao.sh goldenreflex` (background, log to `$CLAUDE_JOB_DIR/golden.log`). Check `<root>/STATES/launch_goldenreflex.json` exists with every repo; check `versions_<key>.json` exists for each Bokeh/Reflex server. Compare the time from "starting ORCH" to "Application startup complete" against the same group on the pre-change commit; report the difference (expected: under 1 s).

- [ ] **Step 3: Page check (headless Playwright, scratch venv per the repo's Playwright practice)**

Open `http://<reflex host>:<port>/versions`. Assert: header shows config `goldenreflex`, a launch time, one repo row per repo; every configured server appears with status `online`; the orchestrator's `experiment`/`sequence` rows appear in the Code table; no `drift` badge.

- [ ] **Step 4: Hot-reload check**

Hot-reload watches HEAD of the live checkout, so a scratch branch cannot trigger it. Make a one-line comment change in the `test` deployment's sim action server module, commit it on `unstable` locally (do not push), wait for the watcher to restart that server (`poll_seconds`, default 30), click Refresh. Assert: that server's started time is newer, its module commit equals the new commit, its `hlo_version` differs from the launch record and shows `drift`. Then `git -C /mnt/STORAGE/repos/helao/helao-async revert --no-edit HEAD` to drop the test change (a revert commit is fine; both stay local until the user approves a push).

- [ ] **Step 5: Stop the group** by SIGTERM to the launcher PID (graceful), confirm no `helao` server PIDs remain.

---

## Self-review notes

- Spec coverage: launch record (Task 2), `/versions` + orch libraries (Task 3), snapshots (Task 4), collector incl. external/404/stale/recycled/missing-record/drift (Task 5), page + Admin + local times + no polling (Task 6), manual hot-reload proof and startup cost (Task 7), route-gate check settled above.
- Names used across tasks: `file_commit`, `repo_heads`, `process_started_at`, `base_payload`, `write_launch_record`, `launch_record_path`, `write_versions_snapshot`, `versions_snapshot_path`, `collect`, `server_rows`, `code_rows`, `repo_rows`, `config_prefix`, `configure_versions`, `VersionsState`, `versions_page`.
