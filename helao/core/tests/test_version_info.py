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
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        },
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
        capture_output=True,
        text=True,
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
    err = out.pop("error")
    assert out == {"path": str(f), "hash": None, "date": None, "modified": None}
    assert err.startswith("fatal:") and "not a git repository" in err


def test_file_commit_git_refuses_repo(repo, monkeypatch):
    # what a checkout owned by another account looks like: git exits non-zero
    real = vi._run

    def refuse(cwd, *args, **kw):
        if args[:1] == ("rev-parse",):
            return subprocess.CompletedProcess(
                args, 128, "", "fatal: detected dubious ownership in repository\n"
            )
        return real(cwd, *args, **kw)

    monkeypatch.setattr(vi, "_run", refuse)
    monkeypatch.setattr(vi, "REPO_ROOT", str(repo))
    vi.file_commit.cache_clear()
    out = vi.file_commit(str(repo / "pkg" / "a.py"))
    vi.file_commit.cache_clear()
    assert out == {
        "path": os.path.join("pkg", "a.py"),
        "hash": None,
        "date": None,
        "modified": None,
        "error": "fatal: detected dubious ownership in repository",
    }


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


def test_file_commit_through_symlinked_repo(repo, tmp_path):
    link = tmp_path / "link"
    os.symlink(repo, link)
    vi.file_commit.cache_clear()
    assert vi.file_commit(str(link / "pkg" / "a.py"))["path"] == "pkg/a.py"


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


def test_base_payload_caches_repo_heads(monkeypatch):
    vi._own_repo_heads.cache_clear()
    calls = []
    monkeypatch.setattr(vi, "_git", lambda *a: calls.append(a) or None)
    heads = lambda: [c for c in calls if c[1] in ("log", "status")]  # noqa: E731
    vi.base_payload("K", "action", None)
    n = len(heads())
    assert n > 0
    vi.base_payload("K", "action", None)
    assert len(heads()) == n  # upstream state is live per call; heads are cached
    vi._own_repo_heads.cache_clear()


def test_git_passes_no_optional_locks(monkeypatch):
    seen = []

    def fake(argv, **kw):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(vi.subprocess, "run", fake)
    vi._git(".", "status")
    assert seen[0][:2] == ["git", "--no-optional-locks"]


@pytest.mark.parametrize("block", [True, 5, "x", [1]])
def test_fetch_minutes_non_dict_block(block):
    assert vi.fetch_minutes({"version_check": block}) == 10.0


@pytest.mark.parametrize("value", [float("nan"), float("inf"), "x", None])
def test_fetch_minutes_bad_value(value):
    assert vi.fetch_minutes({"version_check": {"fetch_minutes": value}}) == 10.0


def test_fetch_minutes_configured():
    assert vi.fetch_minutes({"version_check": {"fetch_minutes": 2}}) == 2.0
    assert vi.fetch_minutes({}) == 10.0


def test_snapshot_skips_upstream_scan(tmp_path, monkeypatch):
    import json

    def boom(*a, **k):
        raise AssertionError("upstream scan")

    monkeypatch.setattr(vi, "upstream_states", boom)
    p = vi.write_versions_snapshot(str(tmp_path), "VIS", "visualizer", __file__)
    assert p
    repos = json.load(open(p, encoding="utf-8"))["repos"]
    assert repos and all("fetched_at" not in r for r in repos.values())


def test_base_payload_default_has_upstream():
    repos = vi.base_payload("K", "g", None)["repos"]
    assert repos and all("fetched_at" in r for r in repos.values())
