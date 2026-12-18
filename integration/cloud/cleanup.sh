#!/usr/bin/env bash
# Run the packaged integration cleanup with the package-owned Python runtime.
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
Usage: ./cleanup.sh [options]

Options are forwarded to integration/cleanup.sh:
  --dry-run          Preview owned processes, logs and remote services
  --force            Run without the interactive confirmation
  --keep-logs        Stop owned processes and keep case logs
  --delete-services  Delete only services with verified run ownership
  -h, --help         Show this help

Remote services are never deleted unless --delete-services is explicit.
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

exec "${ROOT}/integration/cleanup.sh" "$@"
