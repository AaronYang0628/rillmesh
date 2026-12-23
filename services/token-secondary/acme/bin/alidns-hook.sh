#!/bin/sh
set -eu
mode=${1:?hook mode required}
exec /home/aaron/.local/venvs/alidns/bin/python -IB /home/aaron/Ops/ops-private/services/token-secondary/acme/bin/alidns_hook.py "$mode"
