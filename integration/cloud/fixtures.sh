#!/usr/bin/env bash
# Prepare or clean up Skill, mounted AI Agent and MCP fixtures for cloud E2E.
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
Usage: ./fixtures.sh prepare --server HOST:8091 --namespace NS --state FILE [options]
       ./fixtures.sh cleanup --state FILE [options]

prepare creates and verifies:
  1. A published, downloadable Skill.
  2. An AI_AGENT service with mounted Skill metadata and a healthy instance.
  3. An MCP_SERVER service with a healthy instance and a Service Contract.

prepare writes created POLARIS_SKILL_NAME, POLARIS_SKILL_VERSION,
POLARIS_AGENT_SERVICE and POLARIS_MCP_SERVICE values to --env-file.
Pre-set values are reused and never deleted. cleanup deletes only resources
recorded in the state file whose ownership metadata still matches.

Run './fixtures.sh prepare --help' or './fixtures.sh cleanup --help' for all
options.
EOF
}

if [[ $# -eq 0 ]]; then
    usage
    exit 1
fi
case "$1" in
    -h|--help)
        usage
        exit 0
        ;;
esac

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

exec "$PYTHON_BIN" "${ROOT}/integration/cloud/fixtures.py" "$@"
