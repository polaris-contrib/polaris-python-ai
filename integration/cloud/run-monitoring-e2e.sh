#!/usr/bin/env bash
# Run Push-mode monitoring verification inside an extracted cloud package.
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

SERVER="${POLARIS_SERVER_ADDRESS:-${POLARIS_SERVER:-}}"
NAMESPACE="${POLARIS_E2E_NAMESPACE:-polaris-python-ai-integration}"
PUSHGATEWAY="${POLARIS_PUSHGATEWAY_ADDRESS:-}"
SCENARIO="mixed"
FRAMEWORK="agentscope"
MODE="push"
VERIFY_TIMEOUT="90"
PYTHON_REQUEST="${CLOUD_PYTHON:-}"
RUN_ID=""
OWNERSHIP_ID=""
RUNS_ROOT="${CLOUD_RUNS_DIR:-${ROOT}/cloud-runs}"
CREATE_ARCHIVE=true
KEEP_REMOTE=false
RETAIN=false
EXTRA_ARGS=()

usage() {
    cat <<EOF
Usage: $0 --server HOST:8091 [options]

Options:
  --server ADDRESS       Polaris registry host or host:port; default:
                         POLARIS_SERVER_ADDRESS or POLARIS_SERVER
  --pushgateway-address URL
                         Polaris Pushgateway base URL; default:
                         POLARIS_PUSHGATEWAY_ADDRESS or
                         http://<server-host>:9091
  --namespace NS         Isolated Polaris namespace; default: ${NAMESPACE}
  --framework NAME       agentscope or langgraph (default: agentscope)
  --scenario NAME        success or mixed (default: mixed)
  --mode MODE            Monitoring runs only support push (the default)
  --timeout SECONDS      Per-stage registration/metric verification timeout; default: ${VERIFY_TIMEOUT}
  --python PATH          Python executable used by the package runtime
  --run-id ID            Stable run directory; ownership defaults to this ID
  --ownership-id ID      Unique service ownership ID; default: --run-id
  --runs-root DIR        Output root; default: ${RUNS_ROOT}
  --keep-remote          Keep the run-owned services in Polaris
  --retain               Keep monitoring processes and run-owned resources
                         until cleanup
  --no-archive           Do not create the log archive automatically
  -- EXTRA_ARGS          Forward remaining arguments to integration/monitoring/run.py
  -h, --help             Show this help

Credentials are read only from environment variables:
  POLARIS_TOKEN, POLARIS_SERVICE_TOKEN, POLARIS_CONSOLE_TOKEN,
  POLARIS_E2E_SERVICE_TOKEN, PUSHGATEWAY_TOKEN

The package registers A2A and MCP endpoints. The langgraph option also
registers a native Runs endpoint. One Polaris SDK context issues the calls
and sends v2 Push batches through a loopback relay. The runner verifies
HTTP 200/202 acceptance for both Agent and MCP batches.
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
        --pushgateway-address)
            [[ $# -ge 2 ]] || cloud_die "$1 requires a value"
            PUSHGATEWAY="$2"
            shift 2
            ;;
        --framework)
            [[ $# -ge 2 ]] || cloud_die "$1 requires a value"
            FRAMEWORK="$2"
            shift 2
            ;;
        --scenario)
            [[ $# -ge 2 ]] || cloud_die "$1 requires a value"
            SCENARIO="$2"
            shift 2
            ;;
        --mode)
            [[ $# -ge 2 ]] || cloud_die "$1 requires a value"
            MODE="$2"
            shift 2
            ;;
        --timeout)
            [[ $# -ge 2 ]] || cloud_die "$1 requires a value"
            VERIFY_TIMEOUT="$2"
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
        --ownership-id)
            [[ $# -ge 2 ]] || cloud_die "$1 requires a value"
            OWNERSHIP_ID="$2"
            shift 2
            ;;
        --runs-root)
            [[ $# -ge 2 ]] || cloud_die "$1 requires a value"
            RUNS_ROOT="$2"
            shift 2
            ;;
        --keep-remote)
            KEEP_REMOTE=true
            shift
            ;;
        --retain)
            RETAIN=true
            shift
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
[[ "$NAMESPACE" != "default" ]] ||
    cloud_die "POLARIS_E2E_NAMESPACE must not be default"
if [[ -n "$PUSHGATEWAY" &&
    "$PUSHGATEWAY" != http://* && "$PUSHGATEWAY" != https://* ]]; then
    cloud_die "Pushgateway address must start with http:// or https://"
fi
[[ "$MODE" == "push" ]] ||
    cloud_die "run-monitoring-e2e.sh only supports --mode push"
[[ "$FRAMEWORK" == "agentscope" || "$FRAMEWORK" == "langgraph" ]] ||
    cloud_die "--framework must be agentscope or langgraph"
[[ "$SCENARIO" == "success" || "$SCENARIO" == "mixed" ]] ||
    cloud_die "--scenario must be success or mixed"
[[ "$VERIFY_TIMEOUT" =~ ^[1-9][0-9]*$ ]] ||
    cloud_die "--timeout must be a positive integer number of seconds"
if [[ -n "$RUN_ID" && ! "$RUN_ID" =~ ^[A-Za-z0-9_.-]+$ ]]; then
    cloud_die "--run-id may contain only letters, digits, dot, underscore and dash"
fi
if [[ -n "$OWNERSHIP_ID" && ! "$OWNERSHIP_ID" =~ ^[A-Za-z0-9_.-]+$ ]]; then
    cloud_die "--ownership-id may contain only letters, digits, dot, underscore and dash"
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
cloud_prepare_runtime "$ROOT" "$PYTHON_BIN" "$TARGET_PYTHON" true

if [[ -z "$PUSHGATEWAY" ]]; then
    PUSHGATEWAY="$(cloud_derive_pushgateway_address "$SERVER" "$PYTHON_BIN")" ||
        cloud_die "cannot derive Pushgateway address from server ${SERVER}"
fi

RUN_ID="${RUN_ID:-monitoring-${FRAMEWORK}-$(date '+%Y%m%d-%H%M%S')-$$}"
OWNERSHIP_ID="${OWNERSHIP_ID:-$RUN_ID}"
mkdir -p "$RUNS_ROOT"
RUNS_ROOT="$(cd -- "$RUNS_ROOT" && pwd)"
RUN_DIR="${RUNS_ROOT}/${RUN_ID}"
[[ ! -e "$RUN_DIR" ]] || cloud_die "run directory already exists: ${RUN_DIR}"
mkdir -p "$RUN_DIR"
STARTED_AT="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"

"$PYTHON_BIN" - "$ROOT" "$RUN_DIR" "$RUN_ID" "$SERVER" "$NAMESPACE" "$SCENARIO" \
    "$STARTED_AT" "$PUSHGATEWAY" "$OWNERSHIP_ID" "$FRAMEWORK" "$RETAIN" <<'PY'
import json
import pathlib
import sys

root = pathlib.Path(sys.argv[1])
run = pathlib.Path(sys.argv[2])
package_build = {}
try:
    value = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError):
    value = {}
if isinstance(value, dict):
    package_build = value
manifest = {
    "run_id": sys.argv[3],
    "ownership_id": sys.argv[9],
    "package": root.name,
    "mode": "push",
    "scenario": sys.argv[6],
    "server": sys.argv[4],
    "namespace": sys.argv[5],
    "only": f"{sys.argv[10]}/monitoring",
    "framework": sys.argv[10],
    "started_at": sys.argv[7],
    "pushgateway": sys.argv[8],
    "retain": sys.argv[11] == "true",
    "package_build": package_build,
}
(run / "manifest.json").write_text(
    json.dumps(manifest, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
)
PY

export POLARIS_SERVER_ADDRESS="$SERVER"
export POLARIS_E2E_NAMESPACE="$NAMESPACE"

COMMAND=(
    "${ROOT}/integration/monitoring/run-cloud-push.sh"
    --polaris-server "$SERVER"
    --namespace "$NAMESPACE"
    --pushgateway-address "$PUSHGATEWAY"
    --framework "$FRAMEWORK"
    --scenario "$SCENARIO"
    --verify-timeout "$VERIFY_TIMEOUT"
    --run-id "$RUN_ID"
    --run-dir "$RUN_DIR"
)
COMMAND+=(--ownership-id "$OWNERSHIP_ID")
if [[ "$KEEP_REMOTE" == true ]]; then
    COMMAND+=(--keep-remote)
fi
if [[ "$RETAIN" == true ]]; then
    COMMAND+=(--retain)
fi
if [[ -n "${EXTRA_ARGS[0]+x}" ]]; then
    COMMAND+=("${EXTRA_ARGS[@]}")
fi

set +e
"${COMMAND[@]}" 2>&1 | tee "${RUN_DIR}/console.log"
EXIT_CODE=${PIPESTATUS[0]}
set -e

"$PYTHON_BIN" - "$RUN_DIR" "$EXIT_CODE" <<'PY'
import json
import pathlib
import sys

run = pathlib.Path(sys.argv[1])
exit_code = int(sys.argv[2])
manifest_path = run / "manifest.json"
summary_path = run / "summary.json"
try:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError):
    manifest = {"run_id": run.name, "package": run.name}
manifest.setdefault("finished_at", "")
manifest["exit_code"] = exit_code
manifest_path.write_text(
    json.dumps(manifest, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
)
if not summary_path.is_file():
    summary = {
        "passed": 1 if exit_code == 0 else 0,
        "failed": 0 if exit_code == 0 else 1,
        "metrics_verified": False,
        "results": [{
            "scenario": manifest["only"],
            "run": manifest.get("run_id", run.name),
            "path": "summary.json",
            "entry": "monitoring",
            "code": exit_code,
            "timed_out": False,
            "interrupted": None,
            "invalid": False,
            "status": "passed" if exit_code == 0 else "failed",
        }],
    }
    summary_path.write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
PY

SUMMARIZER="${ROOT}/summarize-results.py"
[[ -f "$SUMMARIZER" ]] || SUMMARIZER="${ROOT}/integration/cloud/summarize-results.py"
[[ -f "$SUMMARIZER" ]] || cloud_die "summarize-results.py not found in ${ROOT}"
"$PYTHON_BIN" "$SUMMARIZER" \
    "$RUN_DIR" --collect --output "${RUN_DIR}/analysis.txt"

if [[ "$CREATE_ARCHIVE" == true ]]; then
    PACKER="${ROOT}/pack-logs.sh"
    [[ -f "$PACKER" ]] || PACKER="${ROOT}/integration/cloud/pack-logs.sh"
    [[ -f "$PACKER" ]] || cloud_die "pack-logs.sh not found in ${ROOT}"
    ARCHIVE="${RUNS_ROOT}/${RUN_ID}-logs.tar.gz"
    "$PACKER" --run-dir "$RUN_DIR" --output "$ARCHIVE"
fi

if [[ "$EXIT_CODE" -eq 0 ]]; then
    echo "Cloud monitoring verification passed."
else
    echo "Cloud monitoring verification failed; inspect ${RUN_DIR}/analysis.txt and logs."
fi
exit "$EXIT_CODE"
