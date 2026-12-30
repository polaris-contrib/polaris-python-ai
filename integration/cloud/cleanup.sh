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

E2E options are forwarded to integration/cleanup.sh. --delete-services also
cleans retained auto-prepared fixtures and runs monitoring cleanup:
  --dry-run          Preview owned E2E and monitoring processes and services
  --force            Run without the interactive confirmation
  --keep-logs        Stop owned processes and keep case logs
  --delete-services  Delete verified E2E services, case Skills, retained fixtures
                     and monitoring services and contracts
  -h, --help         Show this help

Remote services are never deleted unless --delete-services is explicit.
Monitoring cleanup reads cloud-runs/**/resources.json and still verifies the
recorded ownership metadata before deleting anything.
EOF
}

DELETE_SERVICES=false
DRY_RUN=false
E2E_ARGUMENTS=()
for argument in "$@"; do
    case "$argument" in
        --delete-services)
            DELETE_SERVICES=true
            ;;
        --dry-run)
            DRY_RUN=true
            ;;
        -h|--help)
            usage
            exit 0
            ;;
    esac
    E2E_ARGUMENTS+=("$argument")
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

E2E_STATUS=0
"${ROOT}/integration/cleanup.sh" \
    ${E2E_ARGUMENTS[@]+"${E2E_ARGUMENTS[@]}"} || E2E_STATUS=$?

FIXTURE_STATUS=0
if [[ "$DELETE_SERVICES" == true ]]; then
    RUNS_ROOT="${CLOUD_RUNS_DIR:-${ROOT}/cloud-runs}"
    if [[ -d "$RUNS_ROOT" ]]; then
        while IFS= read -r state; do
            FIXTURE_ARGUMENTS=(cleanup --state "$state")
            if [[ "$DRY_RUN" == true ]]; then
                FIXTURE_ARGUMENTS+=(--dry-run)
            fi
            "${PYTHON_BIN}" "${ROOT}/integration/cloud/fixtures.py" \
                "${FIXTURE_ARGUMENTS[@]}" || FIXTURE_STATUS=$?
        done < <(
            find "$RUNS_ROOT" -mindepth 2 -maxdepth 2 -type f \
                -name fixtures.json -print | sort
        )
    fi
fi

MONITORING_STATUS=0
if [[ "$DELETE_SERVICES" == true ]]; then
    MONITORING_ARGUMENTS=()
    if [[ "$DRY_RUN" == true ]]; then
        MONITORING_ARGUMENTS+=(--dry-run)
    fi
    "${ROOT}/integration/cloud/cleanup-monitoring.sh" \
        ${MONITORING_ARGUMENTS[@]+"${MONITORING_ARGUMENTS[@]}"} || MONITORING_STATUS=$?
fi

if [[ "$E2E_STATUS" -ne 0 ]]; then
    exit "$E2E_STATUS"
fi
if [[ "$FIXTURE_STATUS" -ne 0 ]]; then
    exit "$FIXTURE_STATUS"
fi
exit "$MONITORING_STATUS"
