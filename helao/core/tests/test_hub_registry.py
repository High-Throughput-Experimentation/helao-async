import pytest
import yaml

from helao.hub.registry import Target, load_registry


def _setup(tmp_path, cfg, name="x"):
    (tmp_path / f"{name}.yml").write_text(yaml.safe_dump(cfg))
    reg = tmp_path / "deployments.yml"
    reg.write_text(
        yaml.safe_dump(
            {"checkout": str(tmp_path), "deployments": {name: f"{name}.yml"}}
        )
    )
    return str(reg)


def test_loads_tls_config(tmp_path):
    reg = _setup(
        tmp_path,
        {
            "tls": {"ca": "ca.pem"},
            "servers": {
                "ORCH": {"host": "hte-x.htejcap.caltech.edu", "port": 8001, "group": "orchestrator"},
                "UI": {"host": "hte-x.htejcap.caltech.edu", "port": 5110, "group": "visualizer"},
            },
        },
    )
    out = load_registry(reg)
    assert out["x"]["ORCH"] == Target("hte-x.htejcap.caltech.edu", 8001)
    assert out["x"]["UI"] == Target("hte-x.htejcap.caltech.edu", 5110)


def test_rejects_config_without_tls(tmp_path):
    reg = _setup(tmp_path, {"servers": {"ORCH": {"host": "h", "port": 1}}})
    with pytest.raises(ValueError, match="x.yml"):
        load_registry(reg)


def test_skips_loopback_servers(tmp_path):
    reg = _setup(
        tmp_path,
        {
            "tls": {},
            "servers": {
                "A": {"host": "localhost", "port": 1},
                "B": {"host": "127.0.0.1", "port": 2},
                "C": {"host": "hte-x", "port": 3, "group": "orchestrator"},
            },
        },
    )
    assert load_registry(reg)["x"] == {"C": Target("hte-x", 3)}


def test_missing_config_file_names_deployment(tmp_path):
    reg = tmp_path / "deployments.yml"
    reg.write_text(
        yaml.safe_dump(
            {"checkout": str(tmp_path), "deployments": {"ghost": "ghost.yml"}}
        )
    )
    with pytest.raises(FileNotFoundError, match="ghost"):
        load_registry(str(reg))


def test_only_orchestrator_and_ui_are_proxied(tmp_path):
    """Action servers (and their Swagger) and Bokeh apps stay station-only."""
    reg = _setup(
        tmp_path,
        {
            "tls": {},
            "servers": {
                "ORCH": {"host": "h", "port": 8001, "group": "orchestrator"},
                "PSTAT": {"host": "h", "port": 8003, "group": "action"},
                "OPERATOR": {"host": "h", "port": 5002, "group": "operator", "bokeh": "standalone_operator"},
                "VIS": {"host": "h", "port": 5001, "group": "visualizer", "bokeh": "live_visualizer"},
                "UI": {"host": "h", "port": 5110, "group": "visualizer", "reflex": "helao_ui"},
            },
        },
    )
    assert set(load_registry(reg)["x"]) == {"ORCH", "UI"}
