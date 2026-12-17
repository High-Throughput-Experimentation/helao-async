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
            "ORCH": {
                "host": "127.0.0.1",
                "port": 8901,
                "group": "orchestrator",
                "fast": "async_orch2",
                "params": {},
            },
            "SIM": {
                "host": "127.0.0.1",
                "port": 8902,
                "group": "action",
                "fast": "ws_simulator",
                "params": {},
            },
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
