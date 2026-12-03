#!/usr/bin/env bash
set -euo pipefail
TASK_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [[ -f "$TASK_DIR/.env" ]]; then
  source "$TASK_DIR/.env"
fi
exec "$TASK_DIR/.venv/bin/python" "$TASK_DIR/validate_charts.py" "$@"
