#!/usr/bin/env bash
# Shared integration entry point; paths never depend on the caller's current directory.
set -euo pipefail

integration_scripts_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
integration_repo_dir="$(cd -- "${integration_scripts_dir}/.." && pwd)"

integration_runtime_python() {
    local target="3.12"
    local manifest="${integration_repo_dir}/manifest.json"
    local candidate=""
    local executable=""
    if [[ -f "$manifest" ]]; then
        target="$(
            sed -n \
                's/.*"target_python":[[:space:]]*"\([^"]*\)".*/\1/p' \
                "$manifest" | sed -n '1p'
        )"
        target="${target:-3.12}"
    fi
    for candidate in "python${target}" python3 python; do
        executable="$(command -v "$candidate" 2>/dev/null)" || continue
        if "$executable" -c '
import sys
target = tuple(int(item) for item in sys.argv[1].split("."))
raise SystemExit(0 if sys.version_info[:2] == target else 1)
' "$target" >/dev/null 2>&1; then
            printf '%s\n' "$executable"
            return 0
        fi
    done
    return 1
}

integration_manage() {
    if [[ -n "${POLARIS_PYTHON:-}" ]]; then
        exec "$POLARIS_PYTHON" "${integration_scripts_dir}/runner.py" --directory "$@"
    elif [[ -d "${integration_repo_dir}/runtime" ]]; then
        runtime_python="$(integration_runtime_python)" || {
            echo "ERROR: bundled runtime requires the Python version recorded in manifest.json" >&2
            echo "Set POLARIS_PYTHON to a compatible interpreter." >&2
            exit 1
        }
        export PYTHONPATH="${integration_repo_dir}/runtime:${integration_repo_dir}${PYTHONPATH:+:${PYTHONPATH}}"
        exec "$runtime_python" "${integration_scripts_dir}/runner.py" --directory "$@"
    elif [[ -x "${integration_repo_dir}/.venv/bin/python" ]]; then
        exec "${integration_repo_dir}/.venv/bin/python" "${integration_scripts_dir}/runner.py" --directory "$@"
    elif command -v uv >/dev/null 2>&1; then
        exec uv run --project "$integration_repo_dir" --all-extras python "${integration_scripts_dir}/runner.py" --directory "$@"
    else
        exec python3 "${integration_scripts_dir}/runner.py" --directory "$@"
    fi
}
