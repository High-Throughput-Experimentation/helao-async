"""pixi.toml and the conda env files list the same package names.

Spec: docs/superpowers/specs/2026-12-07-conda-default-pixi-optional-design.md
("Keeping the package lists in step"). Names only; pins and the conda/PyPI
side of a package may differ on purpose.
"""

import re
import tomllib
from pathlib import Path

from ruamel.yaml import YAML

REPO = Path(__file__).resolve().parents[3]

PIXI_ONLY = {
    "tomli-w": "helao_env.install_pixi writes the composed manifest with it",
}
CONDA_ONLY: dict[str, str] = {}


def _norm(spec: str) -> str:
    spec = spec.strip().rsplit("::", 1)[-1]  # conda-forge::jupyterlab
    name = re.split(r"[\s<>=!~\[;]", spec, maxsplit=1)[0]
    return name.lower().replace("_", "-")


def pixi_names() -> set[str]:
    t = tomllib.loads((REPO / "pixi.toml").read_text(encoding="utf-8"))
    out: set[str] = set()
    for sec in [t, *t.get("target", {}).values()]:
        for key in ("dependencies", "pypi-dependencies"):
            out |= {_norm(k) for k in sec.get(key, {})}
    return out


def conda_names() -> set[str]:
    out: set[str] = set()
    for plat in ("linux-64", "win-64"):
        text = (REPO / f"helao_dev_{plat}.yml").read_text(encoding="utf-8")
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


def test_pixi_and_conda_list_the_same_packages():
    pixi, conda = pixi_names(), conda_names()
    assert sorted(pixi - conda - set(PIXI_ONLY)) == []
    assert sorted(conda - pixi - set(CONDA_ONLY)) == []


def test_allow_lists_hold_no_stale_names():
    pixi, conda = pixi_names(), conda_names()
    assert [n for n in PIXI_ONLY if not (n in pixi and n not in conda)] == []
    assert [n for n in CONDA_ONLY if not (n in conda and n not in pixi)] == []


def test_norm_reads_conda_pip_and_extras_forms():
    assert _norm("python=3.14") == "python"
    assert _norm("xy[reflex]") == "xy"
    assert _norm("Typing_Extensions>=4") == "typing-extensions"
    assert _norm("pymodbus ; sys_platform == 'win32'") == "pymodbus"
    assert _norm("conda-forge::jupyterlab") == "jupyterlab"
