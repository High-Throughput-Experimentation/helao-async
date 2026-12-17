import argparse
import subprocess
from pathlib import Path

import pytest

from helao.cli import git_ops


def sh(cwd, *args):
    r = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True, encoding="utf-8"
    )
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
    dbare, dwork = make_origin(tmp_path, "nested", {"d.txt": "d\n"})
    subprocess.run(
        ["git", "clone", "-q", str(dbare), str(root / "helao/deploy/nested")],
        check=True,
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
    assert git_ops.repos(root) == [root, root / "helao/deploy/nested"]
    out = capsys.readouterr().out
    assert "skipping plain: not a git repo (run helao env update)" in out
    assert "base" not in out and "test" not in out


def test_update_pulls_every_repo(station):
    push_change(station["pwork"], station["pbare"], "a.txt", "a2\n")
    push_change(station["dwork"], station["dbare"], "d.txt", "d2\n")
    assert git_ops.update(ns(), root=station["root"]) == 0
    assert (station["root"] / "a.txt").read_text(encoding="utf-8") == "a2\n"
    assert (station["root"] / "helao/deploy/nested/d.txt").read_text(
        encoding="utf-8"
    ) == "d2\n"


def test_dirty_repo_refuses_and_changes_nothing(station, capsys):
    root = station["root"]
    push_change(station["pwork"], station["pbare"], "a.txt", "a2\n")
    (root / "helao/deploy/nested/d.txt").write_text("local\n", encoding="utf-8")
    before = sh(root, "rev-parse", "HEAD")
    assert git_ops.update(ns(), root=root) == 1
    assert sh(root, "rev-parse", "HEAD") == before
    assert (root / "helao/deploy/nested/d.txt").read_text(encoding="utf-8") == "local\n"
    err = capsys.readouterr().err
    assert "helao/deploy/nested" in err and "d.txt" in err and "--force" in err


def test_force_discards_and_pulls(station):
    root = station["root"]
    (root / "a.txt").write_text("local\n", encoding="utf-8")
    push_change(station["pwork"], station["pbare"], "a.txt", "a2\n")
    assert git_ops.update(ns(force=True), root=root) == 0
    assert (root / "a.txt").read_text(encoding="utf-8") == "a2\n"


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
    assert (root / "helao/deploy/nested/d.txt").read_text(encoding="utf-8") == "d2\n"
    out = capsys.readouterr()
    assert "FAIL" in out.out and "pull --ff-only" in out.err


def test_update_reports_repo_without_upstream(station, capsys):
    nested = station["root"] / "helao/deploy/nested"
    sh(nested, "checkout", "-q", "--detach")
    push_change(station["pwork"], station["pbare"], "a.txt", "a2\n")
    assert git_ops.update(ns(), root=station["root"]) == 1
    assert (station["root"] / "a.txt").read_text(encoding="utf-8") == "a2\n"
    assert "FAIL" in capsys.readouterr().out


def test_env_file_change_prints_hint(station, capsys):
    push_change(station["pwork"], station["pbare"], "requirements.txt", "y\n")
    assert git_ops.update(ns(), root=station["root"]) == 0
    assert "env files changed: run helao env update" in capsys.readouterr().out


def test_no_hint_without_env_change(station, capsys):
    push_change(station["pwork"], station["pbare"], "a.txt", "a2\n")
    assert git_ops.update(ns(), root=station["root"]) == 0
    assert "env files changed" not in capsys.readouterr().out


def test_pinned_file_change_prints_hint(station, capsys):
    push_change(station["pwork"], station["pbare"], "helao_pinned_linux-64.yml", "y\n")
    assert git_ops.update(ns(), root=station["root"]) == 0
    assert "env files changed: run helao env update" in capsys.readouterr().out


def test_no_reset_without_force(station, monkeypatch):
    root = station["root"]
    monkeypatch.setattr(git_ops, "refuse_dirty", lambda *a: False)
    (root / "a.txt").write_text("local\n", encoding="utf-8")
    git_ops.update(ns(), root=root)
    assert (root / "a.txt").read_text(encoding="utf-8") == "local\n"


def test_failing_git_status_refuses_even_with_force(station, monkeypatch, capsys):
    root = station["root"]
    (root / "a.txt").write_text("local\n", encoding="utf-8")
    real = git_ops.git

    def fake(repo, *args):
        if args[0] == "status":
            return subprocess.CompletedProcess(args, 128, "", "fatal: broken")
        return real(repo, *args)

    monkeypatch.setattr(git_ops, "git", fake)
    before = sh(root, "rev-parse", "HEAD")
    assert git_ops.update(ns(force=True), root=root) == 1
    assert sh(root, "rev-parse", "HEAD") == before
    assert (root / "a.txt").read_text(encoding="utf-8") == "local\n"
    assert "fatal: broken" in capsys.readouterr().err


def push_branch(work, bare, branch, rel, text):
    if "o" not in sh(work, "remote").split():
        sh(work, "remote", "add", "o", str(bare))
    sh(work, "checkout", "-q", "-B", branch)
    (work / rel).write_text(text, encoding="utf-8")
    sh(work, "add", "-A")
    sh(work, "commit", "-qm", f"{branch} {rel}")
    sh(work, "push", "-q", "-f", "o", branch)


def current(repo):
    return sh(repo, "branch", "--show-current")


def test_switch_moves_every_repo_and_resets_to_origin(station):
    root = station["root"]
    push_branch(station["pwork"], station["pbare"], "unstable", "a.txt", "u1\n")
    push_branch(station["dwork"], station["dbare"], "unstable", "d.txt", "du\n")
    assert git_ops.switch(ns(names=["unstable"]), root=root) == 0
    # upstream force-push: local unstable must follow it
    sh(station["pwork"], "reset", "-q", "--hard", "HEAD~1")
    push_branch(station["pwork"], station["pbare"], "unstable", "a.txt", "u2\n")
    assert git_ops.switch(ns(names=["unstable"]), root=root) == 0
    assert current(root) == "unstable"
    assert (root / "a.txt").read_text(encoding="utf-8") == "u2\n"
    assert current(root / "helao/deploy/nested") == "unstable"


def test_switch_refuses_to_drop_local_commits(station, capsys):
    root = station["root"]
    push_branch(station["pwork"], station["pbare"], "unstable", "a.txt", "u1\n")
    git_ops.switch(ns(names=["unstable"]), root=root)
    (root / "a.txt").write_text("mine\n", encoding="utf-8")
    sh(root, "commit", "-qam", "unpushed")
    assert git_ops.switch(ns(names=["unstable"]), root=root) == 1
    assert (root / "a.txt").read_text(encoding="utf-8") == "mine\n"
    assert "--force" in capsys.readouterr().err
    assert git_ops.switch(ns(names=["unstable"], force=True), root=root) == 0
    assert (root / "a.txt").read_text(encoding="utf-8") == "u1\n"


def test_missing_branch_nested_falls_back_parent_fails(station, capsys):
    root = station["root"]
    push_branch(station["pwork"], station["pbare"], "feature", "a.txt", "f\n")
    sh(root / "helao/deploy/nested", "checkout", "-q", "-b", "scratch")
    assert git_ops.switch(ns(names=["feature"]), root=root) == 0
    assert current(root) == "feature"
    assert current(root / "helao/deploy/nested") == "main"
    assert "'feature' not found; switching to default 'main'" in capsys.readouterr().out
    assert git_ops.switch(ns(names=["nowhere"]), root=root) == 1
    assert current(root) == "feature"


def test_local_only_branch_switches(station):
    root = station["root"]
    sh(root, "branch", "localonly")
    assert git_ops.switch(ns(names=["localonly"]), root=root) == 0
    assert current(root) == "localonly"


def test_two_names_touch_only_that_deploy_repo(station):
    root = station["root"]
    push_branch(station["dwork"], station["dbare"], "unstable", "d.txt", "du\n")
    assert git_ops.switch(ns(names=["nested", "unstable"]), root=root) == 0
    assert current(root / "helao/deploy/nested") == "unstable"
    assert current(root) == "main"


def test_two_names_unknown_deploy(station, capsys):
    assert git_ops.switch(ns(names=["nope", "main"]), root=station["root"]) == 1
    assert "no nested repo at helao/deploy/nope" in capsys.readouterr().err


def test_switch_dirty_refuses(station):
    root = station["root"]
    (root / "a.txt").write_text("local\n", encoding="utf-8")
    assert git_ops.switch(ns(names=["main"]), root=root) == 1
    assert (root / "a.txt").read_text(encoding="utf-8") == "local\n"


def test_ambiguous_tag_does_not_hide_unpushed_commit(station, capsys):
    root = station["root"]
    push_branch(station["pwork"], station["pbare"], "unstable", "a.txt", "u1\n")
    git_ops.switch(ns(names=["unstable"]), root=root)
    sh(root, "tag", "unstable", "origin/unstable")
    (root / "a.txt").write_text("mine\n", encoding="utf-8")
    sh(root, "commit", "-qam", "unpushed")
    assert git_ops.switch(ns(names=["unstable"]), root=root) == 1
    assert (root / "a.txt").read_text(encoding="utf-8") == "mine\n"
    assert "--force" in capsys.readouterr().err


def test_forcepush_then_plain_fetch_still_switches(station):
    root = station["root"]
    push_branch(station["pwork"], station["pbare"], "unstable", "a.txt", "u1\n")
    assert git_ops.switch(ns(names=["unstable"]), root=root) == 0
    sh(station["pwork"], "reset", "-q", "--hard", "HEAD~1")
    push_branch(station["pwork"], station["pbare"], "unstable", "a.txt", "u2\n")
    sh(root, "fetch", "--all", "-q")
    assert git_ops.switch(ns(names=["unstable"]), root=root) == 0
    assert (root / "a.txt").read_text(encoding="utf-8") == "u2\n"


def test_force_discards_dirty_tracked_file(station):
    root = station["root"]
    push_branch(station["pwork"], station["pbare"], "unstable", "a.txt", "u1\n")
    (root / "a.txt").write_text("local\n", encoding="utf-8")
    assert git_ops.switch(ns(names=["unstable"], force=True), root=root) == 0
    assert current(root) == "unstable"
    assert (root / "a.txt").read_text(encoding="utf-8") == "u1\n"


def test_force_discards_dirty_file_on_local_only_branch(station):
    root = station["root"]
    sh(root, "branch", "localonly")
    (root / "a.txt").write_text("local\n", encoding="utf-8")
    assert git_ops.switch(ns(names=["localonly"], force=True), root=root) == 0
    assert (root / "a.txt").read_text(encoding="utf-8") == "a\n"


def test_deploy_name_must_be_a_nested_repo(station, capsys):
    root = station["root"]
    assert git_ops.switch(ns(names=["../..", "main"]), root=root) == 1
    assert "no nested repo at helao/deploy/../.." in capsys.readouterr().err
    assert current(root) == "main"


def test_failed_fetch_warns_and_continues(station, capsys):
    root = station["root"]
    sh(root, "remote", "set-url", "origin", "/nonexistent")
    assert git_ops.switch(ns(names=["main"]), root=root) == 0
    err = capsys.readouterr().err
    assert f"{root.name}: fetch failed, using the last known origin state" in err


def test_git_runs_noninteractive(monkeypatch, tmp_path):
    monkeypatch.delenv("GIT_SSH", raising=False)
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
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
