"""launch.py writes STATES/launch_<prefix>.json on fresh launches only."""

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
