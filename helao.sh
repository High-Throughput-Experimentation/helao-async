#!/usr/bin/env bash
# Front door of the helao command: activate the env, run helao.cli. Exit code
# 100 after `env update` hands the env update to setup_env.sh (no env Python
# may run while the env is replaced). The PATH launcher ~/.local/bin/helao
# that setup_env.sh writes calls this file.
HA_DIR=$(dirname "$(readlink -f "$0")")
source "$HA_DIR/activate_helao.sh" || exit 1
export PYTHONPATH="$HA_DIR${PYTHONPATH:+:$PYTHONPATH}"
python -P -m helao.cli "$@"
rc=$?
if [ "$rc" -eq 100 ] && [ "$1" = env ] && [ "$2" = update ]; then
    args=()
    for a in "${@:3}"; do [ "$a" = --force ] || args+=("$a"); done
    exec env HELAO_ENV_MODE=update bash "$HA_DIR/setup_env.sh" "${args[@]}"
fi
exit $rc
