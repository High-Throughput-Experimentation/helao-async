"""Gate: no plaintext ``http://``/``ws://``/``tcp://`` URL is built outside the TLS helpers.

Spec: docs/superpowers/specs/2026-12-11-tls-encryption-design.md section 3,
"Regression guard". Modelled on test_palette.py's whole-tree sweep. Without it
a new call site would stay plaintext in TLS mode and nothing would say so: the
station refuses it at the handshake, which reads as "server down".

A finding is:

1. a ``str`` constant that starts with ``http://``, ``ws://`` or ``tcp://``; or
2. an f-string whose first literal part starts with one of them, or whose
   literal part ends with one right before a ``{...}`` (``href="http://{h}``).

``https://``/``wss://`` never match, and comments are not in the AST. Tests are
not swept: they start their own loopback servers in whichever mode they test.

Swept: top-level ``*.py`` and ``helao/**`` of this repo, plus the ``base``,
``test`` and ``hte`` deployments. Other ``helao/deploy/*`` directories are
separate repositories; their call sites are converted in their own repos.
"""

import ast
import re
from collections import Counter
from pathlib import Path
from typing import Final

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[3]
HTE_ROOT: Final[Path] = REPO_ROOT / "helao" / "deploy" / "hte"
SWEPT_DEPLOYMENTS: Final[tuple[str, ...]] = ("base", "test", "hte")

_STARTS: Final = re.compile(r"^(?:http|ws|tcp)://")
_ENDS: Final = re.compile(r"(?:http|ws|tcp)://$")

# Whole files allowed to build plaintext URLs. Exact paths, not basenames, so a
# file named tls.py elsewhere does not inherit the exemption.
EXEMPT_PATHS: Final[dict[str, str]] = {
    "helao/helpers/tls.py": "the one module that picks http/https and ws/wss",
    "helao/helpers/log_collector.py": "JSONL log collector, bound to 127.0.0.1 (spec section 2: no change)",
}

# path -> (number of findings, reason). A count, not line numbers: lines move
# with every edit, while a new site in an allowed file still changes the count.
ALLOWED: Final[dict[str, tuple[int, str]]] = {
    "helao/helpers/dispatcher.py": (
        2,
        "tcp:// ZMQ RPC endpoints (_get_rpc_client, _get_sync_rpc_client); removed in phase 3",
    ),
    "helao/core/rpc/zmq_rpc.py": (1, "tcp:// ZMQ ROUTER bind; removed in phase 3"),
    "helao/ui/reflex/runner_registry.py": (
        1,
        "tcp:// ZMQ RPC endpoint; removed in phase 3",
    ),
    "helao/core/runners/micro_orch.py": (
        2,
        "tcp:// ZMQ RPC endpoint (removed in phase 3) and the runner feed's "
        "Reflex backend URL (removed in phase 4)",
    ),
    "helao/ui/reflex/_app/rxconfig.py": (
        1,
        "Reflex api_url default; removed in phase 4",
    ),
    "reflex_launcher.py": (
        2,
        "Reflex deploy URL and backend relay target; removed in phase 4",
    ),
    "reflex_bundle.py": (
        1,
        "Reflex backend URL stamped into the bundle; removed in phase 4",
    ),
    "launch.py": (
        1,
        "/runners_busy on the Reflex backend (port + 1); removed in phase 4",
    ),
    "pixi_compose.py": (1, "parses requirement URLs; opens no connection"),
    "run_browser_parity.py": (
        3,
        "browser parity harness against loopback golden configs that run TLS off",
    ),
    "helao/deploy/hte/servers/cam/axiscam_driver.py": (
        1,
        "device link: Axis camera on the instrument network (spec non-goal)",
    ),
    "helao/deploy/hte/servers/pdu/driver.py": (
        1,
        "device link: NetBooter PDU on the instrument network (spec non-goal)",
    ),
    "helao/deploy/hte/servers/xafs/driver.py": (
        1,
        "XAFS sidecar, bound to 127.0.0.1 (spec non-goal: loopback-only)",
    ),
}


def _relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def sweep_targets() -> list[Path]:
    """Every swept source file: top-level ``*.py`` plus ``helao/**`` minus tests,
    hidden directories and deployments outside ``SWEPT_DEPLOYMENTS``."""
    found = set(REPO_ROOT.glob("*.py"))
    for path in REPO_ROOT.glob("helao/**/*.py"):
        parts = path.relative_to(REPO_ROOT).parts
        if any(p == "tests" or p == "__pycache__" or p.startswith(".") for p in parts):
            continue
        if (
            parts[1] == "deploy"
            and len(parts) > 3
            and parts[2] not in SWEPT_DEPLOYMENTS
        ):
            continue
        found.add(path)
    return sorted(found)


def _hits(tree: ast.AST) -> list[tuple[int, str]]:
    fstring_parts: set[int] = set()
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            values = node.values
            fstring_parts.update(id(v) for v in values)
            literal = [
                (i, v.value)
                for i, v in enumerate(values)
                if isinstance(v, ast.Constant) and isinstance(v.value, str)
            ]
            if any(
                (i == 0 and _STARTS.match(s))
                or (i + 1 < len(values) and _ENDS.search(s))
                for i, s in literal
            ):
                hits.append((node.lineno, ast.unparse(node)[:80]))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in fstring_parts
            and _STARTS.match(node.value)
        ):
            hits.append((node.lineno, node.value[:80]))
    return hits


def sweep_plaintext_urls(paths) -> list[tuple[str, int, str]]:
    """Return every plaintext-URL site in *paths* as ``(relative path, line, snippet)``."""
    findings: list[tuple[str, int, str]] = []
    for path in map(Path, paths):
        rel = _relative(path)
        if rel in EXEMPT_PATHS or not path.is_file():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        findings.extend((rel, line, text) for line, text in _hits(tree))
    return sorted(findings)


def test_no_unlisted_plaintext_url():
    findings = sweep_plaintext_urls(sweep_targets())
    counts = Counter(rel for rel, _, _ in findings)
    expected = {p: n for p, (n, _) in ALLOWED.items() if (REPO_ROOT / p).is_file()}
    off = {
        p for p in set(counts) | set(expected) if counts.get(p, 0) != expected.get(p, 0)
    }
    rendered = "\n".join(f"  {r}:{line}  {t}" for r, line, t in findings if r in off)
    assert not off, (
        "Plaintext URL built outside helao.helpers.tls. Build it with "
        "http_url/ws_url (and pass client_context()/requests_kwargs()), or add "
        "the file to ALLOWED with a reason. Found vs allowed per file: "
        f"{ {p: (counts.get(p, 0), expected.get(p, 0)) for p in sorted(off)} }\n{rendered}"
    )


def test_every_allowed_entry_has_a_reason_and_exists():
    for path, (count, reason) in ALLOWED.items():
        assert count > 0 and reason.strip(), path
        assert (REPO_ROOT / path).is_file() or (
            path.startswith("helao/deploy/hte/") and not HTE_ROOT.is_dir()
        ), f"stale ALLOWED entry: {path}"
    for path, reason in EXEMPT_PATHS.items():
        assert reason.strip(), path


def test_lists_name_no_deployment_outside_the_swept_ones():
    for path in [*ALLOWED, *EXEMPT_PATHS]:
        parts = Path(path).parts
        if parts[:2] == ("helao", "deploy"):
            assert parts[2] in SWEPT_DEPLOYMENTS, path


def test_sweep_reaches_helpers_and_deployments():
    rels = {_relative(p) for p in sweep_targets()}
    assert "helao/helpers/dispatcher.py" in rels
    assert "launch.py" in rels
    assert "helao/deploy/test/servers/gpsim/bokeh/gpsim_live_vis.py" in rels
    if HTE_ROOT.is_dir():
        assert "helao/deploy/hte/servers/sample/bokeh/sample_vis.py" in rels
    for rel in rels:
        parts = rel.split("/")
        assert "tests" not in parts, rel
        if parts[:2] == ["helao", "deploy"] and len(parts) > 3:
            assert parts[2] in SWEPT_DEPLOYMENTS, rel


SAMPLE: Final[str] = """\
h, p = "x", 1
a = f"http://{h}:{p}/x"
b = "ws://127.0.0.1:9"
c = f'<a href="http://{h}/docs">'
d = "tcp://" + h
e = f"https://{h}"
f = f"{h}://{p}"
g = "the ``ws://`` URL"
i = "wss://x"
# http://comment
"""


def test_sweeper_calibration(tmp_path):
    src = tmp_path / "sample.py"
    src.write_text(SAMPLE, encoding="utf-8")
    assert [line for _, line, _ in sweep_plaintext_urls([src])] == [2, 3, 4, 5]


def test_tls_exemption_is_by_exact_path(tmp_path):
    other = tmp_path / "tls.py"
    other.write_text('u = f"http://{1}"\n', encoding="utf-8")
    assert len(sweep_plaintext_urls([other])) == 1
