from pathlib import Path

from helao.cli import REPO_ROOT
from helao.cli.__main__ import NAMES


def test_no_config_prefix_equals_a_cli_command():
    clashes = [
        str(p.relative_to(REPO_ROOT))
        for p in (REPO_ROOT / "helao" / "deploy").glob("*/configs/*")
        if p.suffix in (".yml", ".yaml", ".py") and p.stem in NAMES
    ]
    assert not clashes, f"config prefixes that shadow helao commands: {clashes}"
