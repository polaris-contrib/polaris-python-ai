#!/usr/bin/env bash
# Clean up Polaris services explicitly retained by monitoring runs.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../.." && pwd)"

if [[ -n "${POLARIS_PYTHON:-}" ]]; then
    exec "$POLARIS_PYTHON" "${SCRIPT_DIR}/cleanup.py" "$@"
elif [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
    exec "${REPO_ROOT}/.venv/bin/python" "${SCRIPT_DIR}/cleanup.py" "$@"
else
    exec python3 "${SCRIPT_DIR}/cleanup.py" "$@"
fi
