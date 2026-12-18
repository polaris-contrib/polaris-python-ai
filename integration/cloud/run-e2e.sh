#!/usr/bin/env bash
# Run polaris-python-ai real-service E2E inside an extracted cloud package.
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

SERVER="${POLARIS_SERVER_ADDRESS:-}"
NAMESPACE="${POLARIS_E2E_NAMESPACE:-polaris-python-ai-integration}"
ONLY="agentscope/a2a-auto-discovery"
ALL=false
TIMEOUT=""
PYTHON_REQUEST="${CLOUD_PYTHON:-}"
RUN_ID=""
RUNS_ROOT="${CLOUD_RUNS_DIR:-${ROOT}/cloud-runs}"
CREATE_ARCHIVE=true
EXTRA_ARGS=()

usage() {
    cat <<EOF
Usage: $0 --server HOST:8091 [options] [-- extra verify_e2e args]

Options:
  --server ADDRESS       Polaris registry address; default: POLARIS_SERVER_ADDRESS
  --namespace NS         E2E namespace; default: ${NAMESPACE}
  --only LIST            Comma-separated E2E cases
                         default: agentscope/a2a-auto-discovery
  --all                  Run every registered E2E case
  --timeout SECONDS      Per-case timeout passed to verify_e2e.sh
  --python PATH          Python executable used by the package runtime
  --run-id ID            Stable run directory name
  --runs-root DIR        Output root; default: ${RUNS_ROOT}
  --no-archive           Do not create the log archive automatically
  -h, --help             Show this help

Credentials are read only from environment variables:
  POLARIS_TOKEN, POLARIS_SERVICE_TOKEN, POLARIS_E2E_SERVICE_TOKEN

The script does not delete retained processes or remote services.
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --server)
            [[ $# -ge 2 ]] || cloud_die "$1 requires a value"
            SERVER="$2"
            shift 2
            ;;
        --namespace)
            [[ $# -ge 2 ]] || cloud_die "$1 requires a value"
            NAMESPACE="$2"
            shift 2
            ;;
        --only)
            [[ $# -ge 2 ]] || cloud_die "$1 requires a value"
            [[ -n "$2" ]] || cloud_die "--only must not be empty"
            ONLY="$2"
            ALL=false
            shift 2
            ;;
        --all)
            ALL=true
            ONLY=""
            shift
            ;;
        --timeout)
            [[ $# -ge 2 ]] || cloud_die "$1 requires a value"
            TIMEOUT="$2"
            shift 2
            ;;
        --python)
            [[ $# -ge 2 ]] || cloud_die "$1 requires a value"
            PYTHON_REQUEST="$2"
            shift 2
            ;;
        --run-id)
            [[ $# -ge 2 ]] || cloud_die "$1 requires a value"
            RUN_ID="$2"
            shift 2
            ;;
        --runs-root)
            [[ $# -ge 2 ]] || cloud_die "$1 requires a value"
            RUNS_ROOT="$2"
            shift 2
            ;;
        --no-archive)
            CREATE_ARCHIVE=false
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        --)
            shift
            EXTRA_ARGS=("$@")
            break
            ;;
        *)
            cloud_die "unknown argument: $1"
            ;;
    esac
done

[[ -n "$SERVER" ]] || cloud_die "--server or POLARIS_SERVER_ADDRESS is required"
[[ "$NAMESPACE" != "default" ]] || cloud_die "POLARIS_E2E_NAMESPACE must not be default"
if [[ -n "$RUN_ID" && ! "$RUN_ID" =~ ^[A-Za-z0-9_.-]+$ ]]; then
    cloud_die "--run-id may contain only letters, digits, dot, underscore and dash"
fi

TARGET_PYTHON="$(cloud_target_python "${ROOT}/manifest.json")"
BUNDLED=false
[[ -d "${ROOT}/runtime" ]] && BUNDLED=true
PYTHON_BIN="$(cloud_find_python "$PYTHON_REQUEST" "$TARGET_PYTHON" "$BUNDLED")" || {
    if [[ "$BUNDLED" == true ]]; then
        cloud_die "bundled runtime targets Python ${TARGET_PYTHON}; pass it with --python"
    fi
    cloud_die "Python >=3.12 is required"
}
cloud_prepare_runtime "$ROOT" "$PYTHON_BIN" "$TARGET_PYTHON"

RUN_ID="${RUN_ID:-run-$(date '+%Y%m%d_%H%M%S')-$$}"
mkdir -p "$RUNS_ROOT"
RUNS_ROOT="$(cd -- "$RUNS_ROOT" && pwd)"
RUN_DIR="${RUNS_ROOT}/${RUN_ID}"
[[ ! -e "$RUN_DIR" ]] || cloud_die "run directory already exists: ${RUN_DIR}"
mkdir -p "$RUN_DIR"
RUN_LOG="${RUN_DIR}/run.log"
STARTED_AT="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
START_MARKER="${RUN_DIR}/.started"
LOGS_BEFORE="$(mktemp "${TMPDIR:-/tmp}/polaris-python-ai-logs-before.XXXXXX")"
LOGS_AFTER="$(mktemp "${TMPDIR:-/tmp}/polaris-python-ai-logs-after.XXXXXX")"

cleanup() {
    rm -f -- "$LOGS_BEFORE" "$LOGS_AFTER"
}
trap cleanup EXIT
touch "$START_MARKER"

log() {
    printf '%s\n' "$*" | tee -a "$RUN_LOG"
}

log "Run ID: ${RUN_ID}"
log "Root: ${ROOT}"
log "Server: ${SERVER}"
log "Namespace: ${NAMESPACE}"
log "Selected cases: $([[ "$ALL" == true ]] && echo all || echo "$ONLY")"
log "Python: $("$PYTHON_BIN" --version 2>&1)"
log "Runtime: $([[ "$BUNDLED" == true ]] && echo bundled || echo cloud-install)"
log "Started: ${STARTED_AT}"

{
    echo "date=$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
    echo "hostname=$(hostname 2>/dev/null || true)"
    echo "uname=$(uname -a 2>/dev/null || true)"
    echo "python=$("$PYTHON_BIN" --version 2>&1)"
    echo "target_python=${TARGET_PYTHON}"
    echo "server=${SERVER}"
    echo "namespace=${NAMESPACE}"
    echo "only=$([[ "$ALL" == true ]] && echo all || echo "$ONLY")"
    echo "timeout=${TIMEOUT}"
    echo "runtime_bundled=${BUNDLED}"
    echo "POLARIS_TOKEN_set=$([[ -n "${POLARIS_TOKEN:-}" ]] && echo true || echo false)"
    echo "POLARIS_SERVICE_TOKEN_set=$([[ -n "${POLARIS_SERVICE_TOKEN:-}" ]] && echo true || echo false)"
    echo "POLARIS_E2E_SERVICE_TOKEN_set=$([[ -n "${POLARIS_E2E_SERVICE_TOKEN:-}" ]] && echo true || echo false)"
    echo "POLARIS_E2E_CONFIG_set=$([[ -n "${POLARIS_E2E_CONFIG:-}" ]] && echo true || echo false)"
} > "${RUN_DIR}/environment.txt"

PACKAGE_NAME="$(basename "$ROOT")"
export RUN_DIR RUN_ID SERVER NAMESPACE ONLY TIMEOUT PACKAGE_NAME STARTED_AT ROOT
"$PYTHON_BIN" - "$RUN_DIR" <<'PY'
import json
import os
import pathlib
import sys

root = pathlib.Path(os.environ["ROOT"])
run = pathlib.Path(sys.argv[1])
package_manifest = {}
try:
    value = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError):
    value = {}
if isinstance(value, dict):
    package_manifest = {
        key: value.get(key)
        for key in (
            "package",
            "built_at",
            "target_python",
            "target_platform",
            "runtime_bundled",
            "polaris_python_ai",
            "polaris_python",
        )
        if key in value
    }
manifest = {
    "run_id": os.environ["RUN_ID"],
    "package": os.environ["PACKAGE_NAME"],
    "server": os.environ["SERVER"],
    "namespace": os.environ["NAMESPACE"],
    "only": os.environ["ONLY"],
    "timeout": os.environ["TIMEOUT"],
    "started_at": os.environ["STARTED_AT"],
    "package_build": package_manifest,
}
(run / "manifest.json").write_text(
    json.dumps(manifest, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
)
PY

CASES_ROOT="${ROOT}/integration/cases"
if [[ -d "$CASES_ROOT" ]]; then
    find "$CASES_ROOT" -type d -path '*/.logs/verify-e2e-*' -print | sort > "$LOGS_BEFORE"
fi

export POLARIS_SERVER_ADDRESS="$SERVER"
export POLARIS_E2E_NAMESPACE="$NAMESPACE"
COMMAND=("${ROOT}/integration/verify_e2e.sh")
if [[ "$ALL" == false ]]; then
    COMMAND+=(--only "$ONLY")
fi
[[ -n "$TIMEOUT" ]] && COMMAND+=(--timeout "$TIMEOUT")
if [[ -n "${EXTRA_ARGS[0]+x}" ]]; then
    COMMAND+=("${EXTRA_ARGS[@]}")
fi

set +e
"${COMMAND[@]}" 2>&1 | tee -a "$RUN_LOG"
EXIT_CODE=${PIPESTATUS[0]}
set -e

FINISHED_AT="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
export EXIT_CODE FINISHED_AT
"$PYTHON_BIN" - "$RUN_DIR" <<'PY'
import json
import os
import pathlib
import sys

path = pathlib.Path(sys.argv[1]) / "manifest.json"
manifest = json.loads(path.read_text(encoding="utf-8"))
manifest["finished_at"] = os.environ["FINISHED_AT"]
manifest["exit_code"] = int(os.environ["EXIT_CODE"])
path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
PY

if [[ -d "$CASES_ROOT" ]]; then
    find "$CASES_ROOT" -type d -path '*/.logs/verify-e2e-*' -print | sort > "$LOGS_AFTER"
    while IFS= read -r source; do
        [[ -n "$source" ]] || continue
        relative="${source#"$CASES_ROOT"/}"
        case_name="${relative%/.logs/*}"
        run_name="${relative##*/}"
        destination="${RUN_DIR}/logs/${case_name}/${run_name}"
        mkdir -p "$(dirname "$destination")"
        cp -R "$source" "$destination"
    done < <(comm -13 "$LOGS_BEFORE" "$LOGS_AFTER")

    while IFS= read -r source; do
        [[ -n "$source" ]] || continue
        relative="${source#"$CASES_ROOT"/}"
        destination="${RUN_DIR}/runtime-records/${relative}"
        mkdir -p "$(dirname "$destination")"
        cp -p "$source" "$destination"
    done < <(
        find "$CASES_ROOT" -type f -path '*/.runtime/*' -newer "$START_MARKER" -print | sort
    )
fi
rm -f -- "$START_MARKER"

SUMMARIZER="${ROOT}/summarize-results.py"
[[ -f "$SUMMARIZER" ]] || SUMMARIZER="${ROOT}/integration/cloud/summarize-results.py"
"$PYTHON_BIN" "$SUMMARIZER" "$RUN_DIR" --collect --output "${RUN_DIR}/analysis.txt" || true

log "Finished: ${FINISHED_AT}"
log "Exit code: ${EXIT_CODE}"
log "Run directory: ${RUN_DIR}"

if [[ "$CREATE_ARCHIVE" == true ]]; then
    PACKER="${ROOT}/pack-logs.sh"
    [[ -f "$PACKER" ]] || PACKER="${ROOT}/integration/cloud/pack-logs.sh"
    ARCHIVE="${RUNS_ROOT}/${RUN_ID}-logs.tar.gz"
    "$PACKER" --run-dir "$RUN_DIR" --output "$ARCHIVE"
    log "Log archive: ${ARCHIVE}"
fi

if [[ "$EXIT_CODE" -eq 0 ]]; then
    log "Cloud E2E passed."
else
    log "Cloud E2E failed; inspect analysis.txt and logs/."
fi
exit "$EXIT_CODE"
