import argparse

from helao.cli import env_ops
from helao.helpers import group_scan
from helao.helpers.group_scan import Group


def ns(**kw):
    return argparse.Namespace(**{"prefixes": [], "force": False, "pixi": False, **kw})


def test_handoff_when_no_group_runs(monkeypatch):
    monkeypatch.setattr(group_scan, "scan", lambda: {})
    assert env_ops.update(ns()) == env_ops.HANDOFF == 100


def test_live_group_refuses_unless_force(monkeypatch, capsys):
    monkeypatch.setattr(
        group_scan, "scan", lambda: {"sim": Group("sim", "sim", {"A": 1}, [])}
    )
    assert env_ops.update(ns()) == 1
    assert "sim" in capsys.readouterr().err
    assert env_ops.update(ns(force=True)) == 100


def test_pixi_flag_is_refused():
    assert env_ops.update(ns(pixi=True)) == 1


def test_missing_psutil_refuses_without_traceback(monkeypatch, capsys):
    def boom():
        raise ImportError("psutil")

    monkeypatch.setattr(group_scan, "scan", boom)
    assert env_ops.update(ns()) == 1
    assert "psutil unavailable" in capsys.readouterr().err
    assert env_ops.update(ns(force=True)) == 100
