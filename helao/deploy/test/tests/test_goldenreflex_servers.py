"""The goldenreflex config's servers import, and CPSIM stays off the GP stack.

Moved from ``helao/core/tests/test_reflex_routes_e2e.py``: both checks are about
this deployment's servers and config, not the Reflex framework.
"""

import ast
import inspect
from importlib import import_module
from pathlib import Path

import pytest

from helao.helpers import config_loader


@pytest.fixture
def reflex_cfg():
    """Load goldenreflex.yml and install it as the global config."""
    saved = config_loader.CONFIG
    cfg, _ = config_loader.read_validated_config("goldenreflex")
    config_loader.install_global_config(cfg)
    yield config_loader.CONFIG
    config_loader.CONFIG = saved


def _declared_by(folder: Path, package: str) -> bool:
    """Whether a server folder's env files name ``package``.

    Such a package is a station package that ``setup_env goldenreflex``
    installs: missing here means this host's env was not built for the config,
    not that the server is broken.
    """
    files = [*folder.glob("environment*.yml"), *folder.glob("requirements*.txt")]
    return any(package.lower() in f.read_text(encoding="utf-8").lower() for f in files)


def test_every_server_in_this_config_can_actually_be_imported(reflex_cfg):
    """A config naming a server that cannot import aborts the group at launch.

    This is not hypothetical: GPSIM had to be pulled from this config when its
    driver's module-level ``import gpflow`` (which needs tensorflow, with no
    Python 3.14 build) made the server unimportable, and it is back only
    because the surrogate now runs on gpytorch. Route composition and
    ``validateConfig`` both pass for such a config -- only launching it fails --
    so nothing else would notice.

    A third-party module the server's own folder declares is skipped when not
    installed (``run_tests.py``'s ENV); an undeclared one still fails.
    """
    from helao.helpers.server_modules import import_path, locate, module_file

    failures, missing = [], []
    for key, server in reflex_cfg["servers"].items():
        for code in ("fast", "bokeh", "reflex"):
            module = server.get(code)
            if not module:
                continue
            if code == "reflex":
                candidates = [("helao.ui.reflex.app", None)]
            else:
                _, found = locate(module, "app")  # as the launcher does
                files = (module_file(d, module, "app") for d in found)
                candidates = [(import_path(f), f.parent) for f in files if f]
            assert candidates, f"{key}: no module found for {code}: {module}"
            last = None
            for candidate, folder in candidates:
                try:
                    import_module(candidate)
                    last = None
                    break
                except Exception as exc:  # noqa: BLE001 - reported below
                    last = exc
            if last is None:
                continue
            top = (getattr(last, "name", None) or "").split(".")[0]
            if (
                isinstance(last, ModuleNotFoundError)
                and top
                and folder is not None
                and _declared_by(folder, top)
            ):
                missing.append(f"{key} needs {top}")
            else:
                failures.append(f"{key} ({module}): {type(last).__name__}: {last}")
    assert not failures, "unimportable servers in goldenreflex:\n" + "\n".join(failures)
    if missing:
        pytest.skip(f"station packages not installed: {', '.join(missing)}")


def test_calc_eta_does_not_drag_in_the_gp_stack():
    """cpsim must not transitively import a GP stack for four lines of maths.

    calc_eta lived in gpsim_driver, whose module-level GP import made every
    consumer carry it. That stack is gpytorch now rather than gpflow, so this
    is no longer a launch-blocker for CPSIM -- but importing torch to average
    six floats is still wrong, and the coupling is what made a single
    unavailable dependency take down an unrelated server.
    """
    from helao.deploy.test.servers.cpsim import oer_metrics

    def _imported_roots(module):
        """Module names actually imported, ignoring prose in docstrings."""
        tree = ast.parse(inspect.getsource(module))
        roots = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                roots.add(node.module.split(".")[0])
        return roots

    # Substring-matching the source would trip on this module's own docstring,
    # which names these to explain why the extraction exists.
    heavy = {"gpflow", "tensorflow", "gpytorch", "torch"}
    assert not (_imported_roots(oer_metrics) & heavy)

    assert oer_metrics.calc_eta({"t_s": [0, 1, 2, 3, 4, 5], "erhe_v": [1.5] * 6}) == (
        1.5 - 1.23
    )

    cpsim = __import__("helao.deploy.test.servers.cpsim.cpsim_driver", fromlist=["x"])
    assert "gpsim_driver" not in inspect.getsource(cpsim).split('"""')[-1]
