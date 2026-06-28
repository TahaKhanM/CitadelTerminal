#!/usr/bin/env bash
set -eu
# Java starts each match in a temporary directory.
agent_dir="$(cd "$(dirname "$0")" && pwd)"
cd "$(dirname "$agent_dir")"
exec "${PYTHON_CMD:-python3}" -u -m "${agent_dir##*/}.algo_strategy"
