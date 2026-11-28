#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if [[ ! -d ".venv" ]]; then
  python3 -m venv --system-site-packages .venv
  .venv/bin/python -m pip install -r requirements.txt
fi

exec .venv/bin/python main.py "$@"
