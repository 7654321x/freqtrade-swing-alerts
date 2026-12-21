#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ -z "${PYTHON:-}" ]; then
  if [ -x .venv/bin/python ]; then PYTHON=.venv/bin/python; else PYTHON=python3; fi
fi
config=user_data/config-swing4h-dryrun.json
if [ ! -f "$config" ]; then
  echo "Run python scripts/init_swing_paper.py first." >&2
  exit 1
fi
exec "$PYTHON" -m freqtrade trade --config "$config" --strategy Swing4hPaper --dry-run
