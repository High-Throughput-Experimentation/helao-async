#!/usr/bin/env bash
# Create or update the helao environment, then install the packages of the
# given station config prefixes. Conda (env `helao`) is the default; --pixi
# selects a per-host pixi workspace in .helao-env/. `helao env update` runs this
# with HELAO_ENV_MODE=update, which takes the backend from the host: pixi when
# .helao-env/pixi.toml and pixi.lock exist (the rule activate_helao.sh uses),
# else conda. Spec: docs/superpowers/specs/2026-12-07-conda-default-pixi-optional-design.md
HA_DIR=$(dirname "$(readlink -f "$0")")
MODE=${HELAO_ENV_MODE:-setup}
WS="$HA_DIR/.helao-env"
USE_PIXI=0
ARGS=()
for a in "$@"; do
    if [ "$a" = --pixi ]; then USE_PIXI=1; else ARGS+=("$a"); fi
done
HAVE_WS=0
[ -f "$WS/pixi.toml" ] && [ -f "$WS/pixi.lock" ] && HAVE_WS=1
if [ "$MODE" = update ]; then
    if [ "$USE_PIXI" = 1 ]; then
        echo "--pixi is a setup_env option; run setup_env --pixi <prefixes> to move this host to pixi" >&2
        exit 1
    fi
    USE_PIXI=$HAVE_WS
elif [ "$USE_PIXI" = 0 ] && [ "$HAVE_WS" = 1 ]; then
    echo "this host uses pixi (.helao-env); run setup_env --pixi <prefixes>, or delete .helao-env to return to conda" >&2
    exit 1
fi

if [ "$USE_PIXI" = 1 ]; then
    PIXI=$(command -v pixi || true)
    [ -z "$PIXI" ] && [ -x "$HOME/.pixi/bin/pixi" ] && PIXI="$HOME/.pixi/bin/pixi"
    if [ -z "$PIXI" ]; then
        echo "pixi not found; installing it to ~/.pixi ..."
        curl -fsSL https://pixi.sh/install.sh | bash || exit 1
        PIXI="$HOME/.pixi/bin/pixi"
        [ -x "$PIXI" ] || { echo "ERROR: pixi install failed; install pixi from https://pixi.sh and rerun setup_env.sh" >&2; exit 1; }
    fi
    CREATED=0
    if [ "$HAVE_WS" = 0 ]; then
        mkdir -p "$WS" || exit 1
        CREATED=1
        cp "$HA_DIR/pixi.lock" "$WS/" || exit 1
        cp "$HA_DIR/pixi.toml" "$WS/" || exit 1
    fi
    # A first setup interrupted mid-run must not leave the manifest behind: its
    # presence alone switches the host to pixi.
    if [ "$CREATED" = 1 ]; then
        trap 'rm -f "$WS/pixi.toml" "$WS/pixi.lock" "$WS/.seed"; exit 130' INT TERM
    fi
    # Run helao_env.py in the env. pixi installs it from the lock on first use, and
    # the env's location is pixi's business (detached-environments may move it).
    PIXI="$PIXI" "$PIXI" run --frozen --manifest-path "$WS/pixi.toml" \
        python "$HA_DIR/helao_env.py" "$MODE" --backend pixi "${ARGS[@]}"
    rc=$?
    trap - INT TERM
    if [ "$rc" -ne 0 ]; then
        if [ "$CREATED" = 1 ]; then
            rm -f "$WS/pixi.toml" "$WS/pixi.lock" "$WS/.seed"
            echo "setup failed; removed the new .helao-env manifest so helao.sh keeps using the previous environment"
        fi
        exit $rc
    fi
else
    CONDA_EXE=${CONDA_EXE:-$(command -v conda || true)}
    MF_DIR="$HOME/miniforge3"
    [ -z "$CONDA_EXE" ] && [ -x "$MF_DIR/bin/conda" ] && CONDA_EXE="$MF_DIR/bin/conda"
    if [ -z "$CONDA_EXE" ]; then
        echo "conda not found; installing miniforge to $MF_DIR ..."
        MF_SH="$(mktemp -d)/miniforge.sh"
        curl -fsSLo "$MF_SH" "https://github.com/conda-forge/miniforge/releases/latest/download/Miniforge3-$(uname)-$(uname -m).sh" &&
            bash "$MF_SH" -b -p "$MF_DIR"
        rm -rf "$(dirname "$MF_SH")"
        CONDA_EXE="$MF_DIR/bin/conda"
        [ -x "$CONDA_EXE" ] || { echo "ERROR: miniforge install failed; install miniforge, or run setup_env --pixi <prefixes>" >&2; exit 1; }
    fi
    CONDA_DIR=$(dirname "$(dirname "$CONDA_EXE")")
    source "$CONDA_DIR/etc/profile.d/conda.sh" || exit 1
    # --solver=rattler below needs this plugin in base; stock miniforge lacks it.
    if ! conda list -n base -f conda-rattler-solver | grep -q '^conda-rattler-solver '; then
        echo "installing conda-rattler-solver into the conda base env ..."
        conda install -n base -c conda-forge -y conda-rattler-solver || exit 1
    fi
    YML="$HA_DIR/helao_dev_linux-64.yml"
    if ! conda env list | grep -q "^helao.*envs/helao$"; then
        echo "'helao' conda environment was not found, creating it now..."
        conda env create --solver=rattler -f "$YML" -n helao || exit 1
    elif [ "$MODE" = update ]; then
        conda env update --solver=rattler -n helao -f "$YML" || exit 1
    fi
    conda activate helao
    if [ "$CONDA_DEFAULT_ENV" != "helao" ] || [[ "$CONDA_PREFIX" != */envs/helao ]]; then
        echo "ERROR: expected conda env 'helao', got '$CONDA_DEFAULT_ENV' ($CONDA_PREFIX)" >&2
        exit 1
    fi
    uv pip install --python "$CONDA_PREFIX/bin/python" -r "$HA_DIR/requirements.txt" || exit 1
    PYTHONPATH="$HA_DIR" python "$HA_DIR/helao_env.py" "$MODE" --backend conda "${ARGS[@]}" || exit 1
    echo "setting PYTHONPATH in 'helao' conda environment vars"
    conda env config vars set PYTHONPATH="$HA_DIR" > /dev/null
    conda env config vars set HELAOLAUNCH="$HA_DIR/helao.sh" > /dev/null
    conda deactivate
fi
# The helao command on PATH, bound to this checkout (the last setup_env run wins).
mkdir -p "$HOME/.local/bin"
sed "s#@HELAO_REPO@#$(printf '%q' "$HA_DIR" | sed 's/[#&\\]/\\&/g')#" \
    "$HA_DIR/helao/cli/launchers/helao.in" > "$HOME/.local/bin/helao"
chmod +x "$HOME/.local/bin/helao"
case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *)
        if ! grep -qs '\.local/bin' "$HOME/.profile"; then
            echo 'export PATH="$HOME/.local/bin:$PATH"' >> "$HOME/.profile"
            echo "added ~/.local/bin to PATH in ~/.profile; open a new shell to use 'helao'"
        fi
        ;;
esac
chmod +x "$HA_DIR/helao.sh"
echo ""
echo "'helao' environment $MODE is complete"
