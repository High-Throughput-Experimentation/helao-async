"""Shared /versions collector: merges /versions responses and snapshots."""

import asyncio
import json
import os

import psutil
import pytest

from helao.core.error import ErrorCodes
from helao.helpers import version_info as vi
from helao.ui.shared import versions as V


def _world(tmp_path):
    return {
        "root": str(tmp_path),
        "loaded_config_path": str(tmp_path / "goldenx.yml"),
        "servers": {
            "ORCH": {
                "host": "h",
                "port": 1,
                "group": "orchestrator",
                "fast": "async_orch2",
            },
            "SIM": {"host": "h", "port": 2, "group": "action", "fast": "ws_simulator"},
            "VIS": {
                "host": "h",
                "port": 3,
                "group": "visualizer",
                "bokeh": "live_visualizer",
            },
            "EXT": {"host": "r", "port": 4, "group": "action"},
        },
    }


def _payload(key, group, hlo="abc1234"):
    return {
        "server_key": key,
        "group": group,
        "hlo_version": hlo,
        "started_at": "2026-12-17T09:00:00-08:00",
        "pid": 1,
        "repos": {},
        "server_module": {
            "path": f"{key}.py",
            "hash": "h1",
            "date": "2026-12-01T00:00:00-08:00",
            "modified": False,
        },
        "drivers": [],
    }


def _states(tmp_path):
    d = tmp_path / "STATES"
    d.mkdir(exist_ok=True)
    return d


def _launch(tmp_path, hlo="abc1234"):
    (_states(tmp_path) / "launch_goldenx.json").write_text(
        json.dumps(
            {
                "config_prefix": "goldenx",
                "launched_at": "2026-12-17T09:00:00-08:00",
                "hlo_version": hlo,
                "repos": {"helao-async": {"head": hlo, "date": "d", "dirty": False}},
            }
        ),
        encoding="utf-8",
    )


def _snapshot(tmp_path, key, pid, started_at):
    p = {**_payload(key, "visualizer"), "pid": pid, "started_at": started_at}
    p.pop("drivers")
    (_states(tmp_path) / f"versions_{key}.json").write_text(
        json.dumps(p), encoding="utf-8"
    )


def _fake_dispatch(answers):
    async def dispatch(server_key, host, port, private_action, **kw):
        assert private_action == "versions"
        return answers[server_key]

    return dispatch


def _live_snapshot(tmp_path, key="VIS"):
    _snapshot(tmp_path, key, os.getpid(), vi.process_started_at())


def _run(world, answers):
    return asyncio.run(V.collect(world, dispatch=_fake_dispatch(answers)))


def _by_key(view):
    return {s["key"]: s for s in view["servers"]}


OK = ErrorCodes.none


def test_online_and_drift(tmp_path):
    w = _world(tmp_path)
    _launch(tmp_path)
    _live_snapshot(tmp_path)
    view = _run(
        w,
        {
            "ORCH": (_payload("ORCH", "orchestrator"), OK),
            "SIM": (_payload("SIM", "action", hlo="def5678"), OK),
            "EXT": (_payload("EXT", "action", hlo="zzz"), OK),
        },
    )
    s = _by_key(view)
    assert s["ORCH"]["status"] == "online" and not s["ORCH"]["drift"]
    assert s["SIM"]["drift"] is True
    assert s["VIS"]["status"] == "online"
    assert s["EXT"]["external"] is True and s["EXT"]["drift"] is False


def test_fast_server_unreachable(tmp_path):
    w = _world(tmp_path)
    _launch(tmp_path)
    view = _run(
        w,
        {
            "ORCH": ({}, ErrorCodes.unspecified),
            "SIM": (_payload("SIM", "action"), OK),
            "EXT": (_payload("EXT", "action"), OK),
        },
    )
    assert _by_key(view)["ORCH"]["status"] == "unreachable"
    assert _by_key(view)["SIM"]["status"] == "online"


def test_fast_server_404_older_code(tmp_path):
    w = _world(tmp_path)
    _launch(tmp_path)
    view = _run(
        w,
        {
            "ORCH": ({"detail": "Not Found"}, ErrorCodes.http),
            "SIM": (_payload("SIM", "action"), OK),
            "EXT": (_payload("EXT", "action"), OK),
        },
    )
    assert _by_key(view)["ORCH"]["status"] == "older code"


def test_snapshot_dead_pid_offline(tmp_path):
    w = _world(tmp_path)
    _launch(tmp_path)
    dead = max(psutil.pids()) + 100000
    _snapshot(tmp_path, "VIS", dead, "2026-12-17T09:00:00-08:00")
    view = _run(w, {k: (_payload(k, "action"), OK) for k in ("ORCH", "SIM", "EXT")})
    assert _by_key(view)["VIS"]["status"] == "offline"


def test_snapshot_recycled_pid_offline(tmp_path):
    w = _world(tmp_path)
    _launch(tmp_path)
    _snapshot(tmp_path, "VIS", os.getpid(), "2020-01-01T00:00:00+00:00")
    view = _run(w, {k: (_payload(k, "action"), OK) for k in ("ORCH", "SIM", "EXT")})
    assert _by_key(view)["VIS"]["status"] == "offline"


def test_missing_snapshot_offline(tmp_path):
    w = _world(tmp_path)
    _launch(tmp_path)
    view = _run(w, {k: (_payload(k, "action"), OK) for k in ("ORCH", "SIM", "EXT")})
    assert _by_key(view)["VIS"]["status"] == "offline"


def test_missing_launch_record(tmp_path):
    w = _world(tmp_path)
    _live_snapshot(tmp_path)
    view = _run(
        w,
        {
            "ORCH": (_payload("ORCH", "orchestrator"), OK),
            "SIM": (_payload("SIM", "action", hlo="other"), OK),
            "EXT": (_payload("EXT", "action"), OK),
        },
    )
    assert view["launch"] is None
    assert not any(s["drift"] for s in view["servers"])


def test_rows(tmp_path):
    w = _world(tmp_path)
    _launch(tmp_path)
    _live_snapshot(tmp_path)
    orch = {
        **_payload("ORCH", "orchestrator"),
        "libraries": {
            "experiment": [
                {
                    "path": "e/A_exp.py",
                    "hash": "e1",
                    "date": "2026-11-01T00:00:00+00:00",
                    "modified": True,
                }
            ],
            "sequence": [
                {"path": "s/A_seq.py", "hash": "s1", "date": None, "modified": False}
            ],
        },
    }
    sim = {
        **_payload("SIM", "action"),
        "drivers": [
            {
                "class": "Drv",
                "path": "d/drv.py",
                "hash": "d1",
                "date": "2026-10-01T00:00:00+00:00",
                "modified": False,
            }
        ],
    }
    view = _run(
        w,
        {"ORCH": (orch, OK), "SIM": (sim, OK), "EXT": (_payload("EXT", "action"), OK)},
    )
    srows = V.server_rows(view)
    assert [r[0] for r in srows] == [
        "ORCH",
        "SIM",
        "EXT",
        "VIS",
    ]  # orchestrator, action, visualizer, operator
    code = V.code_rows(view)
    assert [
        "ORCH",
        "experiment",
        "A_exp.py",
        "e/A_exp.py",
        "e1",
        "2026-11-01T00:00:00+00:00",
        "modified",
    ] in code
    assert ["ORCH", "sequence", "A_seq.py", "s/A_seq.py", "s1", "", ""] in code
    assert [
        "SIM",
        "driver",
        "Drv",
        "d/drv.py",
        "d1",
        "2026-10-01T00:00:00+00:00",
        "",
    ] in code
    assert V.repo_rows(view) == [["helao-async", "abc1234", "d", ""]]
    assert all(isinstance(c, str) for r in srows + code for c in r)


def test_hung_server_unreachable(tmp_path, monkeypatch):
    monkeypatch.setattr(V, "ASK_TIMEOUT_S", 0.1)
    w = _world(tmp_path)
    _launch(tmp_path)
    answers = {
        "SIM": (_payload("SIM", "action"), OK),
        "EXT": (_payload("EXT", "action"), OK),
    }

    async def dispatch(server_key, host, port, private_action, **kw):
        if server_key == "ORCH":
            await asyncio.Event().wait()
        return answers[server_key]

    async def go():
        return await asyncio.wait_for(V.collect(w, dispatch=dispatch), 10)

    s = _by_key(asyncio.run(go()))
    assert s["ORCH"]["status"] == "unreachable"
    assert s["SIM"]["status"] == "online"


def test_raising_dispatch_unreachable(tmp_path):
    w = _world(tmp_path)

    async def dispatch(*a, **kw):
        raise RuntimeError("boom")

    s = _by_key(asyncio.run(V.collect(w, dispatch=dispatch)))
    assert s["ORCH"]["status"] == "unreachable"


def test_rows_na_and_older_code():
    view = {
        "launch": {"repos": {"r": {"head": None, "date": None, "dirty": False}}},
        "servers": [
            {
                "key": "OLD",
                "host": "h",
                "port": 1,
                "group": "action",
                "status": "older code",
                "external": False,
                "drift": False,
                "payload": {},
            },
            {
                "key": "NEW",
                "host": "h",
                "port": 2,
                "group": "action",
                "status": "online",
                "external": False,
                "drift": False,
                "payload": {
                    "server_module": {"path": None, "hash": None, "date": None},
                },
            },
        ],
    }
    srows = {r[0]: r for r in V.server_rows(view)}
    assert srows["OLD"][3] == "no /versions (older code)"
    assert srows["OLD"][4] == "n/a" and srows["OLD"][6] == ""
    code = V.code_rows(view)
    assert code == [["NEW", "server", "n/a", "n/a", "n/a", "", ""]]
    assert V.repo_rows(view) == [["r", "n/a", "", ""]]
