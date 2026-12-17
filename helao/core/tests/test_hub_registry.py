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
                "ORCH": {
                    "host": "hte-x.htejcap.caltech.edu",
                    "port": 8001,
                    "group": "orchestrator",
                },
                "UI": {
                    "host": "hte-x.htejcap.caltech.edu",
                    "port": 5110,
                    "group": "visualizer",
                },
            },
        },
    )
    out = load_registry(reg)
    assert out["x"]["ORCH"] == Target("hte-x.htejcap.caltech.edu", 8001)
    assert out["x"]["UI"] == Target("hte-x.htejcap.caltech.edu", 5110, "ui")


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


def test_kinds_and_fast_servers_excluded(tmp_path):
    h = "hte-x.htejcap.caltech.edu"
    reg = _setup(
        tmp_path,
        {
            "tls": {},
            "servers": {
                "ORCH": {
                    "host": h,
                    "port": 8001,
                    "group": "orchestrator",
                    "fast": "async_orch2",
                },
                "UI": {
                    "host": h,
                    "port": 5110,
                    "group": "visualizer",
                    "reflex": "helao_ui",
                },
                "OPERATOR": {
                    "host": h,
                    "port": 5002,
                    "group": "operator",
                    "bokeh": "standalone_operator",
                },
                "VIS": {
                    "host": h,
                    "port": 5003,
                    "group": "visualizer",
                    "bokeh": "live_visualizer",
                },
                "PSTAT": {
                    "host": h,
                    "port": 8003,
                    "group": "action",
                    "fast": "gamry_server",
                },
                "FASTOP": {
                    "host": h,
                    "port": 8004,
                    "group": "operator",
                    "fast": "some_operator",
                },
                "LOOPVIS": {
                    "host": "127.0.0.1",
                    "port": 5004,
                    "bokeh": "live_visualizer",
                },
            },
        },
    )
    assert load_registry(reg)["x"] == {
        "ORCH": Target(h, 8001, "orch"),
        "UI": Target(h, 5110, "ui"),
        "OPERATOR": Target(h, 5002, "bokeh"),
        "VIS": Target(h, 5003, "bokeh"),
    }


def test_target_kind_defaults_to_orch():
    assert Target("h", 1).kind == "orch"
