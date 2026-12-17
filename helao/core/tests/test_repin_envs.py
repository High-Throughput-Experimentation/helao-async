"""`repin_envs` rewrites pinned env and requirements files against solved versions."""

import pytest

import repin_envs as r
from repin_envs import read_dev, regenerate, regenerate_pip

PINNED = """name: helao
channels:
  - conda-forge
dependencies:
  - fastapi=0.141.1=h76d476e_0
  - gone=1.0=h0_0
  - python=3.14.7
"""

PINNED_PIP = """reflex==0.9.8
pyft232==0.12
https://github.com/meerstetter/pyMeCom/archive/master.zip
"""


def test_regenerate_updates_drops_and_keeps():
    new, report = regenerate(
        PINNED, conda={"fastapi": "0.142.2", "python": "3.14.7", "added": "1.0"}
    )
    lines = new.splitlines()
    assert "  - fastapi=0.142.2" in lines  # new version, build string gone
    assert "  - python=3.14.7" in lines
    assert not [ln for ln in lines if "gone" in ln]  # not in the solve: dropped
    assert not [ln for ln in lines if "added" in ln]  # new to the solve: not added
    assert any("drop gone" in r for r in report)


def test_regenerate_pip_updates_and_keeps():
    new, report = regenerate_pip(PINNED_PIP, pip={"reflex": "0.9.12"})
    lines = new.splitlines()
    assert "reflex==0.9.12" in lines
    assert "pyft232==0.12" in lines  # unresolved pip pin kept
    assert lines[-1].endswith("pyMeCom/archive/master.zip")  # URL never pinned
    assert any("pyft232" in r and "kept" in r for r in report)


def test_regenerate_keeps_crlf():
    new, _ = regenerate(PINNED.replace("\n", "\r\n"), {"python": "3.14.7"})
    assert new.count("\r\n") == new.count("\n")
    new, _ = regenerate_pip(PINNED_PIP.replace("\n", "\r\n"), {})
    assert new.count("\r\n") == new.count("\n")


def test_read_dev_splits_channels_conda_and_pip(tmp_path):
    dev = tmp_path / "x_dev_linux-64.yml"
    dev.write_text(
        "name: helao\nchannels:\n  - conda-forge\ndependencies:\n"
        "  - python=3.14\n  - sqlmodel>=0.0.42\n",
        encoding="utf-8",
    )
    req = tmp_path / "requirements.txt"
    req.write_text(
        "reflex\n\n# comment\nhttps://example.org/a.zip\nxy[reflex]\n",
        encoding="utf-8",
    )
    channels, conda, pip = read_dev(dev, req)
    assert channels == ["conda-forge"]
    assert conda == ["python=3.14", "sqlmodel>=0.0.42"]
    assert pip == ["reflex", "xy[reflex]"]


def test_pip_resolve_moves_an_sdist_only_spec_to_a_no_deps_pass(monkeypatch):
    calls = []

    def fake(specs, platform, python, deps):
        calls.append((list(specs), deps))
        if deps and "pyft232" in specs:
            return {"error": "ERROR: No matching distribution found for pyft232"}
        return {r.norm(s.split("[")[0]): "1" for s in specs}

    monkeypatch.setattr(r, "_pip_report", fake)
    got = r.pip_resolve(["uuid7", "pyft232", "xy[reflex]"], "linux-64", "3.14")
    assert got == {"uuid7": "1", "pyft232": "1", "xy": "1"}
    assert calls[-1] == (["pyft232"], False)  # sdist pass skips dependencies


def test_pip_resolve_still_fails_on_other_errors(monkeypatch):
    monkeypatch.setattr(r, "_pip_report", lambda *a, **k: {"error": "conflict"})
    with pytest.raises(SystemExit, match="conflict"):
        r.pip_resolve(["uuid7"], "linux-64", "3.14")


def test_new_failures_counts_only_files_that_passed_before():
    base = {"a.py": "PASS", "b.py": "FAIL", "c.py": "PASS", "d.py": "PASS"}
    new = {"a.py": "FAIL", "b.py": "FAIL", "c.py": "ENV", "d.py": "TIMEOUT"}
    assert r.new_failures(base, new) == ["a.py", "d.py"]


def _repin_root(tmp_path):
    (tmp_path / "helao_dev_linux-64.yml").write_text(
        "channels:\n  - conda-forge\ndependencies:\n  - fastapi\n", encoding="utf-8"
    )
    (tmp_path / "requirements.txt").write_text("reflex\n", encoding="utf-8")
    (tmp_path / "helao_pinned_linux-64.yml").write_text(PINNED, encoding="utf-8")
    (tmp_path / "requirements_pinned_linux-64.txt").write_text(
        "reflex==0.9.8\n", encoding="utf-8"
    )
    return tmp_path


def _fake_repin(monkeypatch, new_sweep):
    solved = {"fastapi": "0.142.0", "python": "3.14.7"}
    monkeypatch.setattr(r, "conda_solve", lambda *a, **k: solved)
    monkeypatch.setattr(r, "pip_resolve", lambda *a, **k: {"reflex": "0.9.9"})
    monkeypatch.setattr(r, "host_platform", lambda: "linux-64")
    built = []
    monkeypatch.setattr(
        r,
        "build_conda",
        lambda yml, pip, prefix, solver: built.append((yml, pip)) or ["py"],
    )
    monkeypatch.setattr(r, "find_pixi", lambda: None)

    def sweep(cmd, out, filt):
        return {"a.py": "PASS"} if cmd == [r.sys.executable] else new_sweep

    monkeypatch.setattr(r, "sweep", sweep)
    return built


def test_test_write_skips_writing_when_a_file_newly_fails(tmp_path, monkeypatch):
    root = _repin_root(tmp_path)
    built = _fake_repin(monkeypatch, {"a.py": "FAIL"})
    argv = ["--root", str(root), "--platforms", "linux-64", "--write", "--test"]
    assert r.main(argv + ["--scratch", str(tmp_path / "s")]) == 1
    assert "fastapi=0.141.1" in (root / "helao_pinned_linux-64.yml").read_text()
    # the scratch env is built from the NEW pins, not the files on disk
    assert "fastapi=0.142.0" in built[0][0] and "reflex==0.9.9" in built[0][1]


def test_test_write_writes_when_nothing_newly_fails(tmp_path, monkeypatch):
    root = _repin_root(tmp_path)
    _fake_repin(monkeypatch, {"a.py": "PASS"})
    argv = ["--root", str(root), "--platforms", "linux-64", "--write", "--test"]
    assert r.main(argv + ["--scratch", str(tmp_path / "s")]) == 0
    assert "fastapi=0.142.0" in (root / "helao_pinned_linux-64.yml").read_text()
    assert (root / "requirements_pinned_linux-64.txt").read_text() == "reflex==0.9.9\n"
    assert not (tmp_path / "s").exists()  # scratch removed without --keep-env


def test_test_copies_the_updated_pixi_lock_back_only_with_write(tmp_path, monkeypatch):
    root = _repin_root(tmp_path)
    (root / "pixi.toml").write_text("[workspace]\n", encoding="utf-8")
    (root / "pixi.lock").write_text("old\n", encoding="utf-8")
    _fake_repin(monkeypatch, {"a.py": "PASS"})
    monkeypatch.setattr(r, "find_pixi", lambda: "pixi")

    def fake_pixi(pixi, root_, work):
        work.mkdir(parents=True, exist_ok=True)
        (work / "pixi.lock").write_text("new\n", encoding="utf-8")
        return ["pixi-py"]

    monkeypatch.setattr(r, "build_pixi", fake_pixi)
    monkeypatch.setattr(r, "clean_pixi", lambda pixi, work: None)
    base = ["--root", str(root), "--platforms", "linux-64", "--test"]
    base += ["--scratch", str(tmp_path / "s")]
    assert r.main(base) == 0
    assert (root / "pixi.lock").read_text() == "old\n"
    assert r.main(base + ["--write"]) == 0
    assert (root / "pixi.lock").read_text() == "new\n"
