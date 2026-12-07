"""Text checks on the cmd scripts; nothing runs cmd on Linux. Their behaviour
has not been run under cmd yet: that stays an open manual gate on a Windows
host (conda setup, --pixi refusal, update autodetect)."""

from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def _text(name):
    return (REPO / name).read_text(encoding="utf-8")


def test_setup_env_bat_parses_pixi_and_names_both_backends():
    t = _text("setup_env.bat")
    assert 'if /i "%~1"=="--pixi"' in t
    assert "--backend conda %ARGS%" in t and "--backend pixi %ARGS%" in t
    assert "%*" not in t  # every pass-through goes via the filtered ARGS


def test_setup_env_bat_messages_match_the_bash_ones():
    t = _text("setup_env.bat")
    assert (
        "this host uses pixi ^(.helao-env^); run setup_env --pixi ^<prefixes^>, "
        "or delete .helao-env to return to conda"
    ) in t
    assert (
        "--pixi is a setup_env option; run setup_env --pixi ^<prefixes^> "
        "to move this host to pixi"
    ) in t
    assert (
        "ERROR: conda not found; install miniforge, or run setup_env --pixi ^<prefixes^>"
        in t
    )


def test_activate_bat_has_no_move_to_pixi_warning():
    assert "still on conda" not in _text("activate_helao.bat")


def test_setup_env_bat_appends_args_outside_a_paren_block():
    """%1 is expanded before cmd parses the line, so a ')' in an argument (e.g.
    a path under 'Program Files (x86)') would close a ( ... ) block early."""
    lines = [ln.strip() for ln in _text("setup_env.bat").splitlines()]
    assert 'set "ARGS=%ARGS% %1"' in lines
    assert not [ln for ln in lines if "%1" in ln and "(" in ln]
