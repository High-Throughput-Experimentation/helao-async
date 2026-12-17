"""`run_tests.py --json` writes each file's verdict, keyed by repo-relative path."""

import json

import run_tests as rt


def test_json_maps_each_file_to_its_verdict(tmp_path, monkeypatch):
    passing = tmp_path / "test_ok.py"
    passing.write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    script = tmp_path / "test_script.py"
    script.write_text("print('not a test')\n", encoding="utf-8")
    monkeypatch.setattr(rt, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(rt, "discover_files", lambda: [("g", passing), ("g", script)])
    out = tmp_path / "v.json"
    assert rt.main(["--json", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8")) == {
        "test_ok.py": "PASS",
        "test_script.py": "NOTESTS",
    }


def _sleepers(tmp_path, monkeypatch):
    seen = tmp_path / "seen"
    seen.mkdir()
    files = []
    for i in range(2):
        f = tmp_path / f"test_w{i}.py"
        f.write_text(
            "import os, pathlib, time\n"
            "def test_w():\n"
            "    w = os.environ['PYTEST_XDIST_WORKER']\n"
            f"    pathlib.Path({str(seen)!r}, w).write_text('x')\n"
            "    time.sleep(1.5)\n",
            encoding="utf-8",
        )
        files.append(("g", f))
    monkeypatch.setattr(rt, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(rt, "discover_files", lambda: files)
    return seen


def test_jobs_gives_each_concurrent_file_its_own_worker_band(tmp_path, monkeypatch):
    seen = _sleepers(tmp_path, monkeypatch)
    assert rt.main(["--jobs", "2"]) == 0
    assert sorted(p.name for p in seen.iterdir()) == ["gw0", "gw1"]


def test_jobs_defaults_to_the_logical_cpu_count(tmp_path, monkeypatch):
    seen = _sleepers(tmp_path, monkeypatch)
    monkeypatch.setattr(rt.os, "cpu_count", lambda: 2)
    assert rt.main([]) == 0
    assert sorted(p.name for p in seen.iterdir()) == ["gw0", "gw1"]


def _parallel_only_failure(tmp_path, monkeypatch):
    f = tmp_path / "test_load.py"
    f.write_text(
        "import os\n"
        "def test_load():\n"
        "    assert 'PYTEST_XDIST_WORKER' not in os.environ\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(rt, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(rt, "discover_files", lambda: [("g", f)])
    # the rerun must drop an inherited worker band (as under run_tests.py)
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw9")
    return tmp_path / "v.json"


def test_a_file_failing_only_in_parallel_is_rerun_alone_and_reported_flaky(
    tmp_path, monkeypatch
):
    out = _parallel_only_failure(tmp_path, monkeypatch)
    assert rt.main(["--jobs", "2", "--json", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8")) == {"test_load.py": "FLAKY"}


def test_a_file_still_failing_alone_stays_a_failure(tmp_path, monkeypatch):
    out = _parallel_only_failure(tmp_path, monkeypatch)
    (tmp_path / "test_load.py").write_text(
        "def test_load():\n    assert False\n", encoding="utf-8"
    )
    assert rt.main(["--jobs", "2", "--json", str(out)]) == 1
    assert json.loads(out.read_text(encoding="utf-8")) == {"test_load.py": "FAIL"}
