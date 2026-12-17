"""The `helao` command (spec docs/superpowers/specs/2026-12-17-helao-cli-design.md)."""

from pathlib import Path

#: The checkout this CLI belongs to; helao.sh/.bat put it first on PYTHONPATH.
REPO_ROOT = Path(__file__).resolve().parents[2]
