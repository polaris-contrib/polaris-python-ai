#!/usr/bin/env bash
# Clean up Polaris services retained by cloud monitoring runs.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [[ -f "${SCRIPT_DIR}/pyproject.toml" ]]; then
    ROOT="$SCRIPT_DIR"
elif [[ -f "${SCRIPT_DIR}/../../pyproject.toml" ]]; then
    ROOT="$(cd -- "${SCRIPT_DIR}/../.." && pwd)"
elif [[ -f "${SCRIPT_DIR}/../pyproject.toml" ]]; then
    ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
else
    echo "ERROR: cannot locate deployment package root" >&2
    exit 1
fi
source "${ROOT}/integration/cloud/lib.sh"

usage() {
    cat <<'EOF'
Usage: ./cleanup-monitoring.sh [options]

Options are forwarded to integration/monitoring/cleanup.py:
  --runs-root DIR    Scan monitoring runs below this directory
  --run-dir DIR      Clean one retained monitoring run
  --dry-run          Preview owned Polaris services without deleting
  -h, --help         Show this help

Only services recorded in a run's resources.json and matching the recorded
ownership metadata are deleted.
EOF
}

for argument in "$@"; do
    case "$argument" in
        -h|--help)
            usage
            exit 0
            ;;
    esac
done

TARGET_PYTHON="$(cloud_target_python "${ROOT}/manifest.json")"
BUNDLED=false
[[ -d "${ROOT}/runtime" ]] && BUNDLED=true
PYTHON_BIN="$(cloud_find_python "${CLOUD_PYTHON:-}" "$TARGET_PYTHON" "$BUNDLED")" || {
    if [[ "$BUNDLED" == true ]]; then
        cloud_die "bundled runtime targets Python ${TARGET_PYTHON}; set CLOUD_PYTHON"
    fi
    cloud_die "Python >=3.12 is required"
}
cloud_prepare_runtime "$ROOT" "$PYTHON_BIN" "$TARGET_PYTHON" false
export CLOUD_RUNS_DIR="${CLOUD_RUNS_DIR:-${ROOT}/cloud-runs}"

exec "${ROOT}/integration/monitoring/cleanup.sh" "$@"
