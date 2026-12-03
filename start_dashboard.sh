#!/usr/bin/env bash
set -euo pipefail
TASK_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="$TASK_DIR/.venv/bin/python"
exec "$PYTHON" "$TASK_DIR/dashboard/server.py" "$@"
