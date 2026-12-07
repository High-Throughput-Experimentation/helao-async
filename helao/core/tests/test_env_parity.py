"""pixi.toml and the conda env files list the same package names, per platform.

Spec: docs/superpowers/specs/2026-12-07-conda-default-pixi-optional-design.md
("Keeping the package lists in step"). Names only; pins and the conda/PyPI
side of a package may differ on purpose.
"""

import re
import tomllib
from pathlib import Path

import pytest
from ruamel.yaml import YAML

REPO = Path(__file__).resolve().parents[3]

PIXI_ONLY = {
    "tomli-w": "helao_env.install_pixi writes the composed manifest with it",
}
CONDA_ONLY: dict[str, str] = {}
PLATFORMS = ("linux-64", "win-64")


def _norm(spec: str) -> str:
    spec = spec.strip().rsplit("::", 1)[-1]  # conda-forge::jupyterlab
    name = re.split(r"[\s<>=!~\[;]", spec, maxsplit=1)[0]
    return name.lower().replace("_", "-")


def pixi_names(plat: str, manifest: dict | None = None) -> set[str]:
    """Top-level deps plus the [target.<plat>] ones (pixi also accepts the
    family selectors linux/win/unix)."""
    t = (
        manifest
        if manifest is not None
        else tomllib.loads((REPO / "pixi.toml").read_text(encoding="utf-8"))
    )
    family = {plat, plat.split("-")[0], *(("unix",) if plat != "win-64" else ())}
    targets = [v for k, v in t.get("target", {}).items() if k in family]
    out: set[str] = set()
    for sec in [t, *targets]:
        for key in ("dependencies", "pypi-dependencies"):
            out |= {_norm(k) for k in sec.get(key, {})}
    return out


def conda_names(plat: str, yml_text: str | None = None) -> set[str]:
    """helao_dev_<plat>.yml (pip sub-list included) plus requirements.txt."""
    text = (
        yml_text
        if yml_text is not None
        else (REPO / f"helao_dev_{plat}.yml").read_text(encoding="utf-8")
    )
    out: set[str] = set()
    for dep in YAML(typ="safe").load(text)["dependencies"]:
        if isinstance(dep, dict):
            out |= {_norm(p) for p in dep.get("pip", [])}
        else:
            out.add(_norm(dep))
    for line in (REPO / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line and not line.startswith("-"):
            out.add(_norm(line))
    return out


@pytest.mark.parametrize("plat", PLATFORMS)
def test_pixi_and_conda_list_the_same_packages(plat):
    pixi, conda = pixi_names(plat), conda_names(plat)
    assert sorted(pixi - conda - set(PIXI_ONLY)) == []
    assert sorted(conda - pixi - set(CONDA_ONLY)) == []


def test_allow_lists_hold_no_stale_names():
    for name, side, other in [(n, pixi_names, conda_names) for n in PIXI_ONLY] + [
        (n, conda_names, pixi_names) for n in CONDA_ONLY
    ]:
        assert any(name in side(p) and name not in other(p) for p in PLATFORMS), name


def test_a_win_only_target_does_not_count_for_linux():
    t = {
        "dependencies": {"python": "3.14"},
        "target": {"win-64": {"dependencies": {"comtypes": "*"}}},
    }
    assert pixi_names("linux-64", t) == {"python"}
    assert pixi_names("win-64", t) == {"python", "comtypes"}
    assert "comtypes" in conda_names("win-64", "dependencies:\n  - comtypes\n")
    assert "comtypes" not in conda_names("linux-64", "dependencies:\n  - python=3.14\n")


def test_norm_reads_conda_pip_and_extras_forms():
    assert _norm("python=3.14") == "python"
    assert _norm("xy[reflex]") == "xy"
    assert _norm("Typing_Extensions>=4") == "typing-extensions"
    assert _norm("pymodbus ; sys_platform == 'win32'") == "pymodbus"
    assert _norm("conda-forge::jupyterlab") == "jupyterlab"
