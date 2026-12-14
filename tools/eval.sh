#!/usr/bin/env bash
# Smoke test, paired comparison and self-play. The JSON report includes timings.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
algo="${1:?Usage: eval.sh ALGO [OPPONENT] [GAMES_PER_SIDE]}"
opponent="${2:-$root/C1GamesStarterKit-master/python-algo}"
n="${3:-5}"

"$root/tools/test.sh" "$algo"
exec "${PYTHON_CMD:-python3}" "$root/tools/evaluate.py" "$algo" \
  --replace-opponents --opponents "$opponent,$algo" --n "$n"
