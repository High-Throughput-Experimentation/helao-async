import argparse
import json

import pytest

from helao.cli import group_ops
from helao.helpers.group_scan import Group


def states(tmp_path, monkeypatch, paths):
    f = tmp_path / "STATES" / "setup_env_prefixes.json"
    f.parent.mkdir(parents=True)
    f.write_text(json.dumps([str(p) for p in paths]), encoding="utf-8")
    monkeypatch.setenv("HELAO_STATION_PREFIXES", str(f))


@pytest.fixture(autouse=True)
def no_config_loading(monkeypatch):
    """list/status tests do not exercise config_loader."""
    monkeypatch.setattr(group_ops, "_conf", lambda token: {"root": "/data"})


def fake_repo(tmp_path):
    for dep, name in (("test", "sim"), ("test", "demo0"), ("other", "demo0")):
        p = tmp_path / "repo/helao/deploy" / dep / "configs" / f"{name}.yml"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("root: /data\nservers: {}\n", encoding="utf-8")
    return tmp_path / "repo"


def test_recorded_configs_marks_missing(tmp_path, monkeypatch):
    repo = fake_repo(tmp_path)
    sim = (repo / "helao/deploy/test/configs/sim.yml").resolve()
    gone = tmp_path / "gone.yml"
    states(tmp_path, monkeypatch, [sim, gone])
    assert group_ops.recorded_configs() == {sim: True, gone: False}
    assert group_ops.recorded_prefixes() == {"sim", "gone"}


def test_list_shows_recorded_and_disambiguates(tmp_path, monkeypatch, capsys):
    repo = fake_repo(tmp_path)
    states(
        tmp_path,
        monkeypatch,
        [(repo / "helao/deploy/other/configs/demo0.yml").resolve()],
    )
    assert group_ops.list_configs(argparse.Namespace(all=False), root=repo) == 0
    out = capsys.readouterr().out
    assert "other/demo0" in out and "sim" not in out


def test_list_all_stars_recorded(tmp_path, monkeypatch, capsys):
    repo = fake_repo(tmp_path)
    states(
        tmp_path, monkeypatch, [(repo / "helao/deploy/test/configs/sim.yml").resolve()]
    )
    group_ops.list_configs(argparse.Namespace(all=True), root=repo)
    lines = capsys.readouterr().out.splitlines()
    assert any(ln.startswith("*sim") for ln in lines)
    assert any(ln.startswith(" test/demo0") for ln in lines)


def test_list_with_nothing_recorded(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("HELAO_STATION_PREFIXES", raising=False)
    group_ops.list_configs(argparse.Namespace(all=False), root=fake_repo(tmp_path))
    assert "no station configs recorded" in capsys.readouterr().out


def test_format_group():
    g = Group("sim", "sim", {"SIM": 12, "ORCH": 11}, [])
    conf = {
        "root": "/d",
        "servers": {
            "ORCH": {"group": "orchestrator", "port": 8001},
            "SIM": {"group": "action", "port": 8002},
        },
    }
    out = group_ops.format_group(g, conf).splitlines()
    assert out[0].startswith("sim") and "detached" in out[0] and "--reconnect" in out[0]
    assert out[1].split()[:2] == ["ORCH", "orchestrator"] and ":8001" in out[1]


def test_status_exit_codes(monkeypatch, capsys):
    from helao.helpers import group_scan

    monkeypatch.setattr(group_scan, "scan", lambda: {})
    assert group_ops.status(argparse.Namespace(prefix=None, stale=False)) == 1
    assert "no running helao groups" in capsys.readouterr().out
    monkeypatch.setattr(
        group_scan, "scan", lambda: {"sim": Group("sim", "sim", {"A": 1}, [9])}
    )
    monkeypatch.setattr(group_ops, "_conf", lambda token: {})
    assert group_ops.status(argparse.Namespace(prefix=None, stale=False)) == 0
    assert "attached" in capsys.readouterr().out
