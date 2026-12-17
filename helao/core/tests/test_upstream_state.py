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
    assert err.startswith("fatal:")  # not the trailing "and the repository exists."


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


@pytest.mark.parametrize("fail_on", ["symbolic-ref", "for-each-ref"])
def test_git_timeout_is_error_not_detached(pair, monkeypatch, fail_on):
    work, _ = pair
    real = vi._run

    def fake(cwd, *args, **kw):
        if fail_on in args:
            return None
        return real(cwd, *args, **kw)

    monkeypatch.setattr(vi, "_run", fake)
    s = state(work)
    assert s["error"] == f"git {fail_on} failed"
    assert all(v is None for k, v in s.items() if k != "error")
    assert vi.upstream_warn(s)


@pytest.mark.parametrize(
    "content", ["0123456789abcdef0123456789abcdef01234567\n", "garbage\n"]
)
def test_broken_tracking_ref_is_error_not_no_upstream(pair, content):
    work, _ = pair
    (work / ".git" / "refs" / "remotes" / "origin" / "main").write_text(
        content, encoding="utf-8"
    )
    s = state(work)
    assert s["error"] == "broken upstream ref"
    assert all(v is None for k, v in s.items() if k != "error")
    assert vi.upstream_warn(s)


def test_git_env_leaves_git_ssh_alone(monkeypatch, pair):
    work, _ = pair
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    monkeypatch.setenv("GIT_SSH", "plink")
    e = vi.git_env(str(work))
    assert "GIT_SSH_COMMAND" not in e and e["GIT_TERMINAL_PROMPT"] == "0"
    assert e["GCM_INTERACTIVE"] == "never"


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
