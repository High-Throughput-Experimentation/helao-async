"""launch.start_repo_fetch: on by default, off at 0 and for visualizer-only launchers."""

import logging

import pytest

import launch
from helao.helpers import version_info as vi


@pytest.fixture
def calls(monkeypatch):
    seen = []
    monkeypatch.setattr(
        launch,
        "fetch_loop",
        lambda repos, interval, stop, log: seen.append((repos, interval)),
    )
    return seen


def start(config, extraopt=""):
    t = launch.start_repo_fetch(
        config, extraopt, vi.REPO_ROOT, logging.getLogger("test_repo_fetch")
    )
    if t is not None:
        t.join(5)
    return t


def test_default_every_ten_minutes(calls):
    t = start({})
    assert t is not None and t.daemon
    assert calls == [(vi.discover_git_repos(vi.REPO_ROOT), 600.0)]


def test_configured_interval(calls):
    start({"version_check": {"fetch_minutes": 2}})
    assert calls[0][1] == 120.0


@pytest.mark.parametrize("extraopt", ["liveonly", "gpvis"])
def test_visualizer_only_launcher_does_not_fetch(calls, extraopt):
    assert start({}, extraopt) is None and calls == []


def test_zero_disables(calls):
    assert start({"version_check": {"fetch_minutes": 0}}) is None and calls == []


def test_bad_value_warns_and_uses_default(calls, caplog):
    with caplog.at_level(logging.WARNING):
        start({"version_check": {"fetch_minutes": "often"}})
    assert calls[0][1] == 600.0
    assert "fetch_minutes" in caplog.text


@pytest.mark.parametrize("block", [True, 5, "x", [1]])
def test_non_dict_block_uses_default(calls, block):
    assert start({"version_check": block}) is not None
    assert calls[0][1] == 600.0


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_non_finite_value_uses_default(calls, value):
    assert start({"version_check": {"fetch_minutes": value}}) is not None
    assert calls[0][1] == 600.0
