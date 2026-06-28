#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")/../.."
exec "${PYTHON_CMD:-python3}" -u -m engine.starter.algo_strategy
