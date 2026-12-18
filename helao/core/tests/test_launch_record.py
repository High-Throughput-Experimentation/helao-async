"""launch.py writes STATES/launch_<prefix>.json on fresh launches, and again once
the whole group has restarted (every server via CTRL-r/hot-reload, or a full relaunch)."""

import json
import logging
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
    monkeypatch.setattr(launch, "resolve_existing_group", lambda **kw: calls["members"])
    monkeypatch.setattr(launch, "validateConfig", lambda **kw: True)
    monkeypatch.setattr(launch, "launch_server_groups", lambda **kw: None)
    monkeypatch.setattr(
        launch, "LAUNCH_LOGGER", logging.getLogger("test_launch_record")
    )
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


def test_group_restart_complete_after_every_active_server():
    restarted = set()
    active = ["ORCH", "UI", "SYNC"]
    assert not launch.group_restart_complete(restarted, "UI", active)
    assert not launch.group_restart_complete(restarted, "UI", active)  # repeat
    assert not launch.group_restart_complete(restarted, "ORCH", active)
    assert launch.group_restart_complete(restarted, "SYNC", active)
    assert restarted == set()  # next round starts empty
    assert not launch.group_restart_complete(restarted, "ORCH", active)


def test_group_restart_complete_ignores_servers_no_longer_active():
    restarted = {"GONE"}
    assert launch.group_restart_complete(restarted, "ORCH", ["ORCH"])


def test_rewrite_names_the_new_head_after_a_pull(tmp_path):
    # get_branch_commithash is cached per process; a record rewritten after a
    # pull must still name the new HEAD (else every server keeps showing drift).
    import subprocess

    from helao.core.version import get_branch_commithash

    repo = tmp_path / "repo"
    repo.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

    def commit(msg):
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty",
                        "-m", msg], check=True, env=env)
        return subprocess.run(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
                              check=True, capture_output=True, text=True).stdout.strip()

    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    h0 = commit("a")
    assert get_branch_commithash(str(repo))[1] == h0  # warm the cache at h0
    states = tmp_path / "STATES"
    first = json.loads(open(vi.write_launch_record(str(states), "p", str(repo))).read())
    h1 = commit("b")
    second = json.loads(open(vi.write_launch_record(str(states), "p", str(repo))).read())
    assert (first["hlo_version"], second["hlo_version"]) == (h0, h1)
    assert get_branch_commithash(str(repo))[1] == h0  # shared cache left alone
