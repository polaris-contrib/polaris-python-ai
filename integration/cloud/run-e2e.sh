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
ONLY=""
ALL=true
PUSHGATEWAY="${POLARIS_PUSHGATEWAY_ADDRESS:-}"
PREPARE_FIXTURES=""
FIXTURE_TIMEOUT="60"
TIMEOUT=""
PYTHON_REQUEST="${CLOUD_PYTHON:-}"
RUN_ID=""
RUNS_ROOT="${CLOUD_RUNS_DIR:-${ROOT}/cloud-runs}"
CREATE_ARCHIVE=true
RETAIN=false
EXTRA_ARGS=()

usage() {
    cat <<EOF
Usage: $0 --server HOST:8091 [options] [-- extra verify_e2e args]

By default, run all registered E2E cases and
agentscope/monitoring and langgraph/monitoring in cloud Push mode.

Options:
  --server ADDRESS       Polaris registry address; default: POLARIS_SERVER_ADDRESS
  --namespace NS         E2E namespace; default: ${NAMESPACE}
  --only LIST            Comma-separated cases or groups (examples:
                         agentscope/a2a-auto-discovery,
                         langgraph/a2a, langgraph/remote_graph,
                         langgraph/a2a-auto-discovery, langgraph/a2a/agentcard,
                         langgraph/mcp, langgraph/skill, agentscope/monitoring,
                         langgraph/monitoring)
                         default: all registered cases
  --all                  Run every registered case and prepare fixtures (default)
  --retain               Keep E2E provider/server and monitoring provider
                         processes and owned monitoring resources running
                         until cleanup
  --pushgateway-address URL
                         Pushgateway base URL for monitoring Push; default:
                         POLARIS_PUSHGATEWAY_ADDRESS or http://<server-host>:9091
  --prepare-fixtures     Create and verify missing Skill, mounted AI Agent and
                         MCP fixtures before verification
  --no-prepare-fixtures  Never create fixtures; use existing resources or env
  --fixture-timeout SEC  Visibility timeout per fixture; default: ${FIXTURE_TIMEOUT}
  --timeout SECONDS      Per-case timeout passed to verify_e2e.sh; also the
                         monitoring verification timeout when specified
  --python PATH          Python executable used by the package runtime
  --run-id ID            Stable run directory name
  --runs-root DIR        Output root; default: ${RUNS_ROOT}
  --no-archive           Do not create the log archive automatically
  -h, --help             Show this help

Credentials are read only from environment variables:
  POLARIS_TOKEN, POLARIS_SERVICE_TOKEN, POLARIS_E2E_SERVICE_TOKEN

Pre-set POLARIS_SKILL_NAME, POLARIS_AGENT_SERVICE and POLARIS_MCP_SERVICE are
reused and never deleted. Fixtures created by this script are removed after the
verification, including when --retain is set. --retain is forwarded to
verify_e2e.sh and run-monitoring-e2e.sh. The script does not delete retained
processes or unrelated remote services.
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
        --retain)
            RETAIN=true
            shift
            ;;
        --pushgateway-address)
            [[ $# -ge 2 ]] || cloud_die "$1 requires a value"
            PUSHGATEWAY="$2"
            shift 2
            ;;
        --prepare-fixtures)
            PREPARE_FIXTURES=true
            shift
            ;;
        --no-prepare-fixtures)
            PREPARE_FIXTURES=false
            shift
            ;;
        --fixture-timeout)
            [[ $# -ge 2 ]] || cloud_die "$1 requires a value"
            FIXTURE_TIMEOUT="$2"
            shift 2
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
[[ "$FIXTURE_TIMEOUT" =~ ^[1-9][0-9]*$ ]] ||
    cloud_die "--fixture-timeout must be a positive integer number of seconds"
if [[ -n "$PUSHGATEWAY" &&
    "$PUSHGATEWAY" != http://* && "$PUSHGATEWAY" != https://* ]]; then
    cloud_die "Pushgateway address must start with http:// or https://"
fi

E2E_ONLY=""
RUN_E2E=true
RUN_MONITORING=true
MONITOR_AGENTSCOPE=true
MONITOR_LANGGRAPH=true
if [[ "$ALL" == false ]]; then
    RUN_E2E=false
    RUN_MONITORING=false
    MONITOR_AGENTSCOPE=false
    MONITOR_LANGGRAPH=false
    e2e_items=()
    IFS=',' read -r -a selection_items <<< "$ONLY"
    for item in "${selection_items[@]}"; do
        token="${item#"${item%%[![:space:]]*}"}"
        token="${token%"${token##*[![:space:]]}"}"
        [[ -n "$token" ]] || continue
        case "$token" in
            agentscope/monitoring|agentscope)
                RUN_MONITORING=true
                MONITOR_AGENTSCOPE=true
                if [[ "$token" == agentscope ]]; then
                    e2e_items+=("$token")
                fi
                ;;
            langgraph/monitoring|langgraph)
                RUN_MONITORING=true
                MONITOR_LANGGRAPH=true
                if [[ "$token" == langgraph ]]; then
                    e2e_items+=("$token")
                fi
                ;;
            *)
                e2e_items+=("$token")
                ;;
        esac
    done
    if [[ ${#e2e_items[@]} -gt 0 ]]; then
        RUN_E2E=true
        E2E_ONLY="$(IFS=,; printf '%s' "${e2e_items[*]}")"
    fi
    if [[ "$RUN_E2E" == false && "$RUN_MONITORING" == false ]]; then
        cloud_die "--only must select at least one case"
    fi
fi

selection_needs_fixtures() {
    local selection="$1"
    local item=""
    local IFS=','
    for item in $selection; do
        case "$item" in
            langgraph|langgraph/a2a|langgraph/a2a/agentcard|langgraph/mcp|langgraph/skill|langgraph/skill/*)
                return 0
                ;;
            agentscope|agentscope/a2a|agentscope/a2a/skill|agentscope/a2a/dynamic_skill|agentscope/mcp|agentscope/runtime|agentscope/runtime/multi_agent|agentscope/skill|agentscope/skill/published|agentscope/skill/mounted|agentscope/skill/console_agent|agentscope/agent_service)
                return 0
                ;;
        esac
    done
    return 1
}

if [[ -z "$PREPARE_FIXTURES" ]]; then
    if [[ "$ALL" == true ]] || selection_needs_fixtures "$E2E_ONLY"; then
        PREPARE_FIXTURES=true
    else
        PREPARE_FIXTURES=false
    fi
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
if [[ "$RUN_E2E" == true && "$RETAIN" == true ]]; then
    retain_selection_is_single_case() {
        local selection="$1"
        [[ -n "$selection" && "$selection" != *,* ]] || return 1
        case "$selection" in
            agentscope|langgraph|agentscope/a2a|agentscope/mcp|agentscope/runtime|agentscope/skill|\
            langgraph/a2a|langgraph/mcp|langgraph/skill)
                return 1
                ;;
        esac
        return 0
    }
    if [[ "$ALL" == true ]] || ! retain_selection_is_single_case "$E2E_ONLY"; then
        cloud_die "--retain requires exactly one E2E case"
    fi
fi
if [[ "$ALL" == true || "$MONITOR_LANGGRAPH" == true || "$E2E_ONLY" == *langgraph* ]]; then
    "$POLARIS_PYTHON" -c 'import polaris_ai.langgraph' ||
        cloud_die "runtime does not contain the LangGraph integration"
fi
if [[ "$ALL" == true || ",${E2E_ONLY}," == *",langgraph,"* || \
      ",${E2E_ONLY}," == *",langgraph/a2a-auto-discovery,"* ]]; then
    "$POLARIS_PYTHON" -c 'import polaris_ai.langgraph._auto_discovery_tools' ||
        cloud_die "runtime does not contain the LangGraph A2A auto-discovery tools"
fi

if [[ "$ALL" == true || ",${E2E_ONLY}," == *",langgraph,"* ||
      ",${E2E_ONLY}," == *",langgraph/a2a,"* || "$E2E_ONLY" == *langgraph/a2a/agentcard* ]]; then
    "$POLARIS_PYTHON" -c 'import polaris_ai.langgraph.a2a' ||
        cloud_die "runtime does not contain the LangGraph A2A provider"
fi
if [[ "$ALL" == true || ",${E2E_ONLY}," == *",langgraph,"* || "$E2E_ONLY" == *langgraph/mcp* ||
      ",${E2E_ONLY}," == *",langgraph/a2a,"* || "$E2E_ONLY" == *langgraph/a2a/agentcard* ]]; then
    "$POLARIS_PYTHON" -c 'import polaris_ai.langgraph.mcp' ||
        cloud_die "runtime does not contain the LangGraph MCP integration"
fi
if [[ "$ALL" == true || ",${E2E_ONLY}," == *",langgraph,"* || "$E2E_ONLY" == *langgraph/skill* ||
      ",${E2E_ONLY}," == *",langgraph/a2a,"* || "$E2E_ONLY" == *langgraph/a2a/agentcard* ]]; then
    "$POLARIS_PYTHON" -c 'import polaris_ai.langgraph.skill' ||
        cloud_die "runtime does not contain the LangGraph Skill integration"
fi

if [[ "$RUN_MONITORING" == true && -z "$PUSHGATEWAY" ]]; then
    PUSHGATEWAY="$(cloud_derive_pushgateway_address "$SERVER" "$PYTHON_BIN")" ||
        cloud_die "cannot derive Pushgateway address from server ${SERVER}"
fi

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
FIXTURES_SCRIPT="${ROOT}/integration/cloud/fixtures.py"
FIXTURES_STATE="${RUN_DIR}/fixtures.json"
FIXTURES_ENV="${RUN_DIR}/fixtures.env"
FIXTURES_PREPARED=false
FIXTURES_CLEANED=false
FIXTURES_CLEANUP_EXIT_CODE=""

cleanup_fixtures() {
    [[ -f "$FIXTURES_STATE" ]] || return 0
    [[ "$FIXTURES_CLEANED" == false ]] || return 0
    FIXTURES_CLEANED=true
    local log_file="${RUN_DIR}/fixtures-cleanup.log"
    local code=0
    "$PYTHON_BIN" "$FIXTURES_SCRIPT" cleanup \
        --state "$FIXTURES_STATE" \
        --timeout "$FIXTURE_TIMEOUT" > "$log_file" 2>&1 || code=$?
    if [[ -s "$log_file" ]]; then
        while IFS= read -r line; do
            log "$line"
        done < "$log_file"
    fi
    FIXTURES_CLEANUP_EXIT_CODE="$code"
    if [[ "$code" -ne 0 ]]; then
        log "WARNING: fixture cleanup failed with exit code ${code}; state: ${FIXTURES_STATE}"
    fi
    return 0
}

cleanup() {
    rm -f -- "$LOGS_BEFORE" "$LOGS_AFTER"
    cleanup_fixtures
}
touch "$START_MARKER"

log() {
    printf '%s\n' "$*" | tee -a "$RUN_LOG"
}
trap cleanup EXIT

log "Run ID: ${RUN_ID}"
log "Root: ${ROOT}"
log "Server: ${SERVER}"
log "Namespace: ${NAMESPACE}"
log "Selected cases: $([[ "$ALL" == true ]] && echo all || echo "$ONLY")"
if [[ "$RUN_MONITORING" == true ]]; then
    log "Monitoring mode: push"
    log "Pushgateway: ${PUSHGATEWAY}"
fi
log "Prepare fixtures: ${PREPARE_FIXTURES}"
log "Python: $("$PYTHON_BIN" --version 2>&1)"
log "Runtime: $([[ "$BUNDLED" == true ]] && echo bundled || echo cloud-install)"
log "Started: ${STARTED_AT}"

PREPARE_OK=true
EXIT_CODE=0
if [[ "$PREPARE_FIXTURES" == true ]]; then
    log "Preparing external fixtures in namespace ${NAMESPACE}"
    PREPARE_LOG="${RUN_DIR}/fixtures-prepare.log"
    set +e
    "$PYTHON_BIN" "$FIXTURES_SCRIPT" prepare \
        --server "$SERVER" \
        --namespace "$NAMESPACE" \
        --state "$FIXTURES_STATE" \
        --env-file "$FIXTURES_ENV" \
        --work-dir "${RUN_DIR}/fixtures-sdk" \
        --run-id "$RUN_ID" \
        --timeout "$FIXTURE_TIMEOUT" > "$PREPARE_LOG" 2>&1
    PREPARE_CODE=$?
    set -e
    if [[ -s "$PREPARE_LOG" ]]; then
        while IFS= read -r line; do
            log "$line"
        done < "$PREPARE_LOG"
    fi
    if [[ "$PREPARE_CODE" -ne 0 ]]; then
        log "ERROR: fixture preparation failed with exit code ${PREPARE_CODE}"
        PREPARE_OK=false
        EXIT_CODE="$PREPARE_CODE"
    else
        FIXTURES_PREPARED=true
        if [[ -f "$FIXTURES_ENV" ]]; then
            while IFS='=' read -r key value; do
                case "$key" in
                    POLARIS_SKILL_NAME|POLARIS_SKILL_VERSION|POLARIS_AGENT_SERVICE|POLARIS_MCP_SERVICE)
                        if [[ -n "$value" ]]; then
                            export "${key}=${value}"
                        fi
                        ;;
                esac
            done < "$FIXTURES_ENV"
        fi
    fi
fi

{
    echo "date=$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
    echo "hostname=$(hostname 2>/dev/null || true)"
    echo "uname=$(uname -a 2>/dev/null || true)"
    echo "python=$("$PYTHON_BIN" --version 2>&1)"
    echo "target_python=${TARGET_PYTHON}"
    echo "server=${SERVER}"
    echo "namespace=${NAMESPACE}"
    echo "only=$([[ "$ALL" == true ]] && echo all || echo "$ONLY")"
    echo "pushgateway=${PUSHGATEWAY}"
    echo "run_e2e=${RUN_E2E}"
    echo "run_monitoring=${RUN_MONITORING}"
    echo "retain=${RETAIN}"
    echo "timeout=${TIMEOUT}"
    echo "runtime_bundled=${BUNDLED}"
    echo "prepare_fixtures=${PREPARE_FIXTURES}"
    echo "fixture_timeout=${FIXTURE_TIMEOUT}"
    echo "POLARIS_SKILL_NAME=${POLARIS_SKILL_NAME:-}"
    echo "POLARIS_SKILL_VERSION=${POLARIS_SKILL_VERSION:-}"
    echo "POLARIS_AGENT_SERVICE=${POLARIS_AGENT_SERVICE:-}"
    echo "POLARIS_MCP_SERVICE=${POLARIS_MCP_SERVICE:-}"
    echo "POLARIS_TOKEN_set=$([[ -n "${POLARIS_TOKEN:-}" ]] && echo true || echo false)"
    echo "POLARIS_SERVICE_TOKEN_set=$([[ -n "${POLARIS_SERVICE_TOKEN:-}" ]] && echo true || echo false)"
    echo "POLARIS_E2E_SERVICE_TOKEN_set=$([[ -n "${POLARIS_E2E_SERVICE_TOKEN:-}" ]] && echo true || echo false)"
    echo "POLARIS_E2E_CONFIG_set=$([[ -n "${POLARIS_E2E_CONFIG:-}" ]] && echo true || echo false)"
} > "${RUN_DIR}/environment.txt"

PACKAGE_NAME="$(basename "$ROOT")"
export RUN_DIR RUN_ID SERVER NAMESPACE ONLY TIMEOUT PACKAGE_NAME STARTED_AT ROOT
export PREPARE_FIXTURES FIXTURE_TIMEOUT PUSHGATEWAY RUN_E2E RUN_MONITORING RETAIN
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
    "pushgateway": os.environ["PUSHGATEWAY"],
    "run_e2e": os.environ["RUN_E2E"] == "true",
    "monitoring": os.environ["RUN_MONITORING"] == "true",
    "retain": os.environ["RETAIN"] == "true",
    "timeout": os.environ["TIMEOUT"],
    "started_at": os.environ["STARTED_AT"],
    "prepare_fixtures": os.environ["PREPARE_FIXTURES"] == "true",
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

if [[ "$PREPARE_OK" == true ]]; then
    export POLARIS_SERVER_ADDRESS="$SERVER"
    export POLARIS_E2E_NAMESPACE="$NAMESPACE"
    if [[ "$RUN_E2E" == true ]]; then
        COMMAND=("${ROOT}/integration/verify_e2e.sh")
        if [[ "$ALL" == false ]]; then
            COMMAND+=(--only "$E2E_ONLY")
        fi
        if [[ -n "$TIMEOUT" ]]; then
            COMMAND+=(--timeout "$TIMEOUT")
        fi
        if [[ "$RETAIN" == true ]]; then
            COMMAND+=(--retain)
        fi
        if [[ -n "${EXTRA_ARGS[0]+x}" ]]; then
            COMMAND+=("${EXTRA_ARGS[@]}")
        fi

        set +e
        "${COMMAND[@]}" 2>&1 | tee -a "$RUN_LOG"
        E2E_EXIT_CODE=${PIPESTATUS[0]}
        set -e
        if [[ "$E2E_EXIT_CODE" -ne 0 ]]; then
            EXIT_CODE="$E2E_EXIT_CODE"
        fi
    fi
    monitoring_frameworks=()
    if [[ "$MONITOR_AGENTSCOPE" == true ]]; then
        monitoring_frameworks+=(agentscope)
    fi
    if [[ "$MONITOR_LANGGRAPH" == true ]]; then
        monitoring_frameworks+=(langgraph)
    fi
    for framework in "${monitoring_frameworks[@]+"${monitoring_frameworks[@]}"}"; do
        monitoring_run_id="monitoring-${framework}"
        MONITORING_COMMAND=(
            "${ROOT}/integration/cloud/run-monitoring-e2e.sh"
            --server "$SERVER"
            --namespace "$NAMESPACE"
            --pushgateway-address "$PUSHGATEWAY"
            --mode push
            --python "$PYTHON_BIN"
            --runs-root "$RUN_DIR"
            --framework "$framework"
            --run-id "$monitoring_run_id"
            --ownership-id "${monitoring_run_id}-${RUN_ID}"
            --no-archive
        )
        if [[ -n "$TIMEOUT" ]]; then
            MONITORING_COMMAND+=(--timeout "$TIMEOUT")
        fi
        if [[ "$RETAIN" == true ]]; then
            MONITORING_COMMAND+=(--retain)
        fi
        set +e
        "${MONITORING_COMMAND[@]}" 2>&1 | tee -a "$RUN_LOG"
        MONITORING_EXIT_CODE=${PIPESTATUS[0]}
        set -e
        if [[ "$MONITORING_EXIT_CODE" -ne 0 && "$EXIT_CODE" -eq 0 ]]; then
            EXIT_CODE="$MONITORING_EXIT_CODE"
        fi
    done
else
    log "Skipping verification because fixture preparation failed."
fi

cleanup_fixtures

FINISHED_AT="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
export EXIT_CODE FINISHED_AT FIXTURES_PREPARED FIXTURES_CLEANUP_EXIT_CODE
"$PYTHON_BIN" - "$RUN_DIR" <<'PY'
import json
import os
import pathlib
import sys

run = pathlib.Path(sys.argv[1])
path = run / "manifest.json"
manifest = json.loads(path.read_text(encoding="utf-8"))
manifest["finished_at"] = os.environ["FINISHED_AT"]
manifest["exit_code"] = int(os.environ["EXIT_CODE"])
fixtures_path = run / "fixtures.json"
if fixtures_path.is_file():
    try:
        fixtures = json.loads(fixtures_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        fixtures = {}
    if isinstance(fixtures, dict):
        manifest["fixtures"] = {
            "created": sorted((fixtures.get("created") or {}).keys()),
            "external": list(fixtures.get("external") or []),
            "effective_env": dict(fixtures.get("effective_env") or {}),
            "cleanup_errors": list((fixtures.get("cleanup") or {}).get("errors") or []),
        }
if os.environ.get("FIXTURES_CLEANUP_EXIT_CODE"):
    manifest["fixtures_cleanup_exit_code"] = int(os.environ["FIXTURES_CLEANUP_EXIT_CODE"])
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
