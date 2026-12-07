# Activate the helao environment in the calling shell. Source it:
#     source "$HA_DIR/activate_helao.sh"
# Returns 0 when activated, 1 otherwise. Uses the pixi workspace
# <repo>/.helao-env when its pixi.toml and pixi.lock exist (opt-in via
# setup_env --pixi), else the conda env named helao (the default).
_helao_dir=$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")
_helao_ws="$_helao_dir/.helao-env/pixi.toml"
_helao_lock="$_helao_dir/.helao-env/pixi.lock"
_helao_pixi=$(command -v pixi || true)
[ -z "$_helao_pixi" ] && [ -x "$HOME/.pixi/bin/pixi" ] && _helao_pixi="$HOME/.pixi/bin/pixi"
if [ -f "$_helao_ws" ] && [ -f "$_helao_lock" ]; then
    if [ -z "$_helao_pixi" ]; then
        echo "ERROR: $_helao_ws exists but pixi is not on PATH or in ~/.pixi/bin; run setup_env.sh to install it" >&2
        return 1
    fi
    _helao_hook=$("$_helao_pixi" shell-hook --frozen --manifest-path "$_helao_ws" --shell bash) || return 1
    eval "$_helao_hook"
    return 0
fi
_helao_conda=${CONDA_EXE:-$(command -v conda || true)}
[ -z "$_helao_conda" ] && [ -x "$HOME/miniforge3/bin/conda" ] && _helao_conda="$HOME/miniforge3/bin/conda"
if [ -n "$_helao_conda" ] && "$_helao_conda" env list 2>/dev/null | grep -qE '[/\\]envs[/\\]helao$'; then
    eval "$("$_helao_conda" shell.bash hook)"
    conda activate helao
    return 0
fi
echo "ERROR: no helao environment; run setup_env.sh <config prefix> ..." >&2
return 1
