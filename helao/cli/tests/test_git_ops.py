import argparse
import subprocess
from pathlib import Path

import pytest

from helao.cli import git_ops


def sh(cwd, *args):
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    for k in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{k}_NAME", "t")
        monkeypatch.setenv(f"GIT_{k}_EMAIL", "t@example.invalid")


def make_origin(tmp, name, files):
    work = tmp / f"{name}-seed"
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    for rel, text in files.items():
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text(text, encoding="utf-8")
    sh(work, "add", "-A")
    sh(work, "commit", "-qm", "seed")
    bare = tmp / f"{name}.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(bare)], check=True)
    return bare, work


def push_change(work, bare, rel, text, branch="main"):
    (
        sh(work, "remote", "add", "o", str(bare))
        if "o" not in sh(work, "remote").split()
        else None
    )
    sh(work, "checkout", "-q", branch)
    sh(work, "pull", "-q", "o", branch)
    (work / rel).write_text(text, encoding="utf-8")
    sh(work, "add", "-A")
    sh(work, "commit", "-qm", f"change {rel}")
    sh(work, "push", "-q", "o", branch)


@pytest.fixture
def station(tmp_path):
    """Parent checkout with base/ and test/ tracked, one nested deploy repo, one plain dir."""
    pbare, pwork = make_origin(
        tmp_path,
        "parent",
        {
            "a.txt": "a\n",
            "requirements.txt": "x\n",
            "helao/deploy/base/b.txt": "b\n",
            "helao/deploy/test/t.txt": "t\n",
        },
    )
    root = tmp_path / "helao-async"
    subprocess.run(["git", "clone", "-q", str(pbare), str(root)], check=True)
    dbare, dwork = make_origin(tmp_path, "priv", {"d.txt": "d\n"})
    subprocess.run(
        ["git", "clone", "-q", str(dbare), str(root / "helao/deploy/priv")], check=True
    )
    (root / "helao/deploy/plain").mkdir()
    return {
        "root": root,
        "pbare": pbare,
        "pwork": pwork,
        "dbare": dbare,
        "dwork": dwork,
    }


def ns(**kw):
    return argparse.Namespace(**{"force": False, **kw})


def test_repos_lists_parent_and_nested_only(station, capsys):
    root = station["root"]
    assert git_ops.repos(root) == [root, root / "helao/deploy/priv"]
    out = capsys.readouterr().out
    assert "skipping plain: not a git repo (run helao env update)" in out
    assert "base" not in out and "test" not in out


def test_update_pulls_every_repo(station):
    push_change(station["pwork"], station["pbare"], "a.txt", "a2\n")
    push_change(station["dwork"], station["dbare"], "d.txt", "d2\n")
    assert git_ops.update(ns(), root=station["root"]) == 0
    assert (station["root"] / "a.txt").read_text() == "a2\n"
    assert (station["root"] / "helao/deploy/priv/d.txt").read_text() == "d2\n"


def test_dirty_repo_refuses_and_changes_nothing(station, capsys):
    root = station["root"]
    push_change(station["pwork"], station["pbare"], "a.txt", "a2\n")
    (root / "helao/deploy/priv/d.txt").write_text("local\n", encoding="utf-8")
    before = sh(root, "rev-parse", "HEAD")
    assert git_ops.update(ns(), root=root) == 1
    assert sh(root, "rev-parse", "HEAD") == before
    assert (root / "helao/deploy/priv/d.txt").read_text() == "local\n"
    err = capsys.readouterr().err
    assert "priv" in err and "d.txt" in err and "--force" in err


def test_force_discards_and_pulls(station):
    root = station["root"]
    (root / "a.txt").write_text("local\n", encoding="utf-8")
    push_change(station["pwork"], station["pbare"], "a.txt", "a2\n")
    assert git_ops.update(ns(force=True), root=root) == 0
    assert (root / "a.txt").read_text() == "a2\n"


def test_untracked_files_are_not_dirty(station):
    (station["root"] / "new.txt").write_text("u\n", encoding="utf-8")
    assert git_ops.update(ns(), root=station["root"]) == 0
    assert (station["root"] / "new.txt").exists()


def test_diverged_repo_fails_others_still_update(station, capsys):
    root = station["root"]
    (root / "a.txt").write_text("mine\n", encoding="utf-8")
    sh(root, "commit", "-qam", "local commit")
    push_change(station["pwork"], station["pbare"], "a.txt", "theirs\n")
    push_change(station["dwork"], station["dbare"], "d.txt", "d2\n")
    assert git_ops.update(ns(), root=root) == 1
    assert (root / "helao/deploy/priv/d.txt").read_text() == "d2\n"
    out = capsys.readouterr()
    assert "FAIL" in out.out and "pull --ff-only" in out.err


def test_update_reports_repo_without_upstream(station, capsys):
    priv = station["root"] / "helao/deploy/priv"
    sh(priv, "checkout", "-q", "--detach")
    push_change(station["pwork"], station["pbare"], "a.txt", "a2\n")
    assert git_ops.update(ns(), root=station["root"]) == 1
    assert (station["root"] / "a.txt").read_text() == "a2\n"
    assert "FAIL" in capsys.readouterr().out


def test_env_file_change_prints_hint(station, capsys):
    push_change(station["pwork"], station["pbare"], "requirements.txt", "y\n")
    git_ops.update(ns(), root=station["root"])
    assert "env files changed: run helao env update" in capsys.readouterr().out


def test_no_hint_without_env_change(station, capsys):
    push_change(station["pwork"], station["pbare"], "a.txt", "a2\n")
    git_ops.update(ns(), root=station["root"])
    assert "env files changed" not in capsys.readouterr().out
