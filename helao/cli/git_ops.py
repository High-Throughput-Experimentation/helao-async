"""update and switch over the parent repo and nested helao/deploy/* repos.

Imports nothing after git has run, so a pull cannot mix old and new CLI code."""

import fnmatch
import subprocess
import sys
from pathlib import Path

from helao.cli import REPO_ROOT

TRACKED_DEPLOYS = {"base", "test", "__pycache__"}
ENV_FILE_PATTERNS = (
    "pixi.toml",
    "pixi.lock",
    "requirements*.txt",
    "helao_dev_*.yml",
    "environment*.yml",
    "helao_pinned_*.yml",
    "pip_env_*.yml",
)


def git(repo, *args, input=None):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        input=input,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def repos(root):
    out = [root]
    deploy = root / "helao" / "deploy"
    for d in sorted(p for p in deploy.iterdir() if p.is_dir()):
        if d.name in TRACKED_DEPLOYS:
            continue
        if (d / ".git").exists():
            out.append(d)
        else:
            print(f"skipping {d.name}: not a git repo (run helao env update)")
    return out


def label(repo, root):
    return root.name if repo == root else f"helao/deploy/{repo.name}"


def dirty_files(repo):
    r = git(repo, "status", "--porcelain", "--untracked-files=no")
    if r.returncode:
        return None  # cannot tell what is dirty
    return [ln for ln in r.stdout.splitlines() if ln.strip()]


def refuse_dirty(paths, force, root):
    """True means refused. A repo whose status fails is refused even with force."""
    states = {p: dirty_files(p) for p in paths}
    broken = [p for p, f in states.items() if f is None]
    dirty = {p: f for p, f in states.items() if f}
    for p in broken:
        err = git(p, "status", "--porcelain", "--untracked-files=no").stderr.strip()
        print(f"{label(p, root)}: git status failed:\n{err}", file=sys.stderr)
    if broken:
        print("nothing changed; cannot tell what would be lost", file=sys.stderr)
        return True
    if not dirty or force:
        return False
    for p, files in dirty.items():
        print(
            f"{label(p, root)}: uncommitted changes to tracked files:", file=sys.stderr
        )
        for f in files:
            print(f"  {f}", file=sys.stderr)
    print(
        "nothing changed; commit them, or rerun with --force to discard them",
        file=sys.stderr,
    )
    return True


def head(repo):
    return git(repo, "rev-parse", "--short", "HEAD").stdout.strip()


def env_files_changed(repo, old, new):
    if not old or not new or old == new:
        return False
    names = git(repo, "diff", "--name-only", old, new).stdout.splitlines()
    return any(
        fnmatch.fnmatch(Path(n).name, pat) for n in names for pat in ENV_FILE_PATTERNS
    )


def update(ns, root=REPO_ROOT):
    paths = repos(root)
    if refuse_dirty(paths, ns.force, root):
        return 1
    rows, failed, env_changed = [], False, False
    for p in paths:
        old = head(p)
        steps = [("fetch", "--prune", "--all"), ("pull", "--ff-only")]
        if ns.force:
            steps.insert(1, ("reset", "--hard"))
        for args in steps:
            r = git(p, *args)
            if r.returncode:
                print(
                    f"{label(p, root)}: git {' '.join(args)} failed:\n{r.stderr.strip()}",
                    file=sys.stderr,
                )
                break
        new = head(p)
        failed |= r.returncode != 0
        env_changed |= env_files_changed(p, old, new)
        rows.append((label(p, root), old, new, "ok" if r.returncode == 0 else "FAIL"))
    width = max(len(r[0]) for r in rows)
    for name, old, new, state in rows:
        print(f"{name:<{width}}  {old:>9} -> {new:<9}  {state}")
    if env_changed:
        print("env files changed: run helao env update")
    return 1 if failed else 0


def has_ref(repo, ref):
    return git(repo, "show-ref", "--verify", "--quiet", ref).returncode == 0


def default_branch(repo):
    def origin_head():
        r = git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
        return r.stdout.strip().removeprefix("origin/") if r.returncode == 0 else ""

    name = origin_head()
    if not name:
        git(repo, "remote", "set-head", "origin", "-a")
        name = origin_head()
    for candidate in ("main", "master"):
        if not name and has_ref(repo, f"refs/remotes/origin/{candidate}"):
            name = candidate
    if not name:
        refs = git(
            repo, "for-each-ref", "--format=%(refname:strip=3)", "refs/remotes/origin/"
        ).stdout.split()
        name = next((r for r in refs if r != "HEAD"), "")
    return name or None


def switch_repo(repo, branch, force, fallback, root):
    name = label(repo, root)
    remote = f"refs/remotes/origin/{branch}"
    local = f"refs/heads/{branch}"

    # Every hash origin/<branch> ever held counts as pushed: unstable is
    # force-pushed, and a plain fetch (e.g. helao update) moves the ref too.
    def origin_hashes():
        out = git(repo, "reflog", "show", "--format=%H", remote).stdout.split()
        cur = git(repo, "rev-parse", "--verify", "--quiet", remote).stdout.strip()
        return out + ([cur] if cur else [])

    seen = origin_hashes()
    f = git(repo, "fetch", "--all", "--quiet")
    if f.returncode:
        print(
            f"{name}: fetch failed, using the last known origin state: "
            f"{f.stderr.strip()}",
            file=sys.stderr,
        )
    discard = ["--discard-changes"] if force else []
    if has_ref(repo, remote):
        if has_ref(repo, local):
            pushed = list(dict.fromkeys(seen + origin_hashes()))
            # hashes go on stdin (^-negated): many reflog entries overflow the
            # 32k Windows command line
            r = git(
                repo,
                "rev-list",
                local,
                "--stdin",
                input="".join(f"^{h}\n" for h in pushed),
            )
            if r.returncode:
                print(
                    f"{name}: cannot tell which commits are unpushed:\n"
                    f"{r.stderr.strip()}",
                    file=sys.stderr,
                )
                return False
            ahead = r.stdout.split()
            if ahead and not force:
                print(
                    f"{name}: {len(ahead)} local commit(s) on {branch} are not on origin; "
                    "push them, or rerun with --force to drop them",
                    file=sys.stderr,
                )
                return False
        r = git(repo, "switch", *discard, "-C", branch, remote)
    elif has_ref(repo, local):
        r = git(repo, "switch", *discard, branch)
    elif fallback:
        default = default_branch(repo)
        if not default:
            print(f"{name}: cannot resolve default branch; leaving as-is")
            return True
        print(f"{name}: '{branch}' not found; switching to default '{default}'")
        return switch_repo(repo, default, force, False, root)
    else:
        print(f"{name}: no branch '{branch}' locally or on origin", file=sys.stderr)
        return False
    if r.returncode:
        print(f"{name}: git switch failed:\n{r.stderr.strip()}", file=sys.stderr)
        return False
    print(f"{name}: on {branch}")
    return True


def switch(ns, root=REPO_ROOT):
    if len(ns.names) > 2:
        print("usage: helao switch [<deploy>] <branch>", file=sys.stderr)
        return 2
    if len(ns.names) == 2:
        deploy, branch = ns.names
        repo = root / "helao" / "deploy" / deploy
        if deploy not in {p.name for p in repos(root)[1:]}:
            print(f"no nested repo at helao/deploy/{deploy}", file=sys.stderr)
            return 1
        targets = [(repo, True)]
    else:
        branch = ns.names[0]
        targets = [(root, False)] + [(p, True) for p in repos(root)[1:]]
    if refuse_dirty([p for p, _ in targets], ns.force, root):
        return 1
    results = [switch_repo(p, branch, ns.force, fb, root) for p, fb in targets]
    return 0 if all(results) else 1
