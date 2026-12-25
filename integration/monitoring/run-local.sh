#!/usr/bin/env bash
# Run real-service monitoring verification locally. Pull is the default mode.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../.." && pwd)"

if [[ -n "${POLARIS_PYTHON:-}" ]]; then
    exec "$POLARIS_PYTHON" "${SCRIPT_DIR}/run.py" "$@"
elif [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
    exec "${REPO_ROOT}/.venv/bin/python" "${SCRIPT_DIR}/run.py" "$@"
elif command -v uv >/dev/null 2>&1 && [[ -z "${POLARIS_NO_UV_RUN:-}" ]]; then
    exec uv run --project "$REPO_ROOT" --all-extras python "${SCRIPT_DIR}/run.py" "$@"
else
    exec python3 "${SCRIPT_DIR}/run.py" "$@"
fi
