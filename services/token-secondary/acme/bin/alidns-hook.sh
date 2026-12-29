#!/bin/sh
set -eu
mode=${1:?hook mode required}
bin=$(CDPATH= cd -P -- "$(dirname -- "$0")" && pwd)
exec /home/meshoperator/.local/venvs/alidns/bin/python -IB "$bin/alidns_hook.py" "$mode"
