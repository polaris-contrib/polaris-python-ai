#!/usr/bin/env bash
# Shared helpers for polaris-python-ai cloud deployment packages.
set -euo pipefail

cloud_die() {
    printf 'ERROR: %s\n' "$*" >&2
    exit 1
}

cloud_locate_root() {
    local script_dir="$1"
    if [[ -f "${script_dir}/pyproject.toml" ]]; then
        printf '%s\n' "${script_dir}"
    elif [[ -f "${script_dir}/../../pyproject.toml" ]]; then
        (cd -- "${script_dir}/../.." && pwd)
    elif [[ -f "${script_dir}/../pyproject.toml" ]]; then
        (cd -- "${script_dir}/.." && pwd)
    else
        return 1
    fi
}

cloud_target_python() {
    local manifest="$1"
    local value=""
    if [[ -f "$manifest" ]]; then
        value="$(
            sed -n \
                's/.*"target_python":[[:space:]]*"\([^"]*\)".*/\1/p' \
                "$manifest" | sed -n '1p'
        )"
    fi
    if [[ -n "$value" ]]; then
        [[ "$value" =~ ^[0-9]+\.[0-9]+$ ]] ||
            cloud_die "invalid target_python in ${manifest}: ${value}"
        printf '%s\n' "$value"
        return 0
    fi
    printf '3.12\n'
}

cloud_python_executable() {
    local candidate="$1"
    if [[ "$candidate" == */* ]]; then
        [[ -x "$candidate" ]] || return 1
        printf '%s\n' "$candidate"
        return 0
    fi
    command -v "$candidate" 2>/dev/null
}

cloud_find_python() {
    local requested="$1"
    local target="$2"
    local bundled="$3"
    local candidate executable
    for candidate in "$requested" "python${target}" python3 python; do
        [[ -n "$candidate" ]] || continue
        executable="$(cloud_python_executable "$candidate")" || continue
        if [[ "$bundled" == true ]]; then
            "$executable" -c '
import sys
target = tuple(int(item) for item in sys.argv[1].split("."))
raise SystemExit(0 if sys.version_info[:2] == target else 1)
' "$target" >/dev/null 2>&1 || continue
        else
            "$executable" -c '
import sys
raise SystemExit(0 if sys.version_info[:2] >= (3, 12) else 1)
' >/dev/null 2>&1 || continue
        fi
        printf '%s\n' "$executable"
        return 0
    done
    return 1
}

cloud_derive_pushgateway_address() {
    local server="$1"
    local python_bin="$2"
    "$python_bin" - "$server" <<'PY'
import sys
from urllib.parse import urlsplit

value = sys.argv[1].strip().split(",", 1)[0].strip()
if not value:
    raise SystemExit("server address is empty")
if "://" not in value:
    value = "http://" + value
parsed = urlsplit(value)
host = parsed.hostname or ""
if not host:
    raise SystemExit(f"cannot derive Pushgateway host from {sys.argv[1]!r}")
if ":" in host and not host.startswith("["):
    host = f"[{host}]"
print(f"http://{host}:9091")
PY
}

cloud_single_wheel() {
    local directory="$1"
    local pattern="$2"
    local label="$3"
    local count=0
    local match=""
    local path=""
    while IFS= read -r path; do
        count=$((count + 1))
        match="$path"
    done < <(find "$directory" -maxdepth 1 -type f -name "$pattern" -print | sort)
    [[ "$count" -eq 1 ]] ||
        cloud_die "expected exactly one ${label} wheel matching ${pattern} in ${directory}"
    printf '%s\n' "$match"
}

cloud_verify_feature_imports() {
    local python_bin="$1"
    "$python_bin" - <<'PY'
import importlib

importlib.import_module("polaris.api.agent_discovery")
importlib.import_module("polaris.pkg.config.stat_reporter")
importlib.import_module("polaris.plugin.stat_reporter.v2")
importlib.import_module("polaris_ai.a2a.auto_discovery")
importlib.import_module("polaris_ai.a2a.observation")
importlib.import_module("polaris_ai.agentscope.auto_discovery")
importlib.import_module("polaris_ai.agentscope.mcp_observation")
importlib.import_module("polaris_ai.monitoring")
PY
}

cloud_prepare_runtime() {
    local root="$1"
    local python_bin="$2"
    local target="$3"
    local verify_features="${4:-true}"
    local runtime_dir="${root}/runtime"
    local venv_dir="${root}/.venv"
    local venv_python=""
    local polaris_wheel=""
    local ai_wheel=""

    if [[ -d "$runtime_dir" ]]; then
        export POLARIS_PYTHON="$python_bin"
        export PYTHONPATH="${runtime_dir}:${root}${PYTHONPATH:+:${PYTHONPATH}}"
        if [[ "$verify_features" == true ]]; then
            cloud_verify_feature_imports "$python_bin" ||
                cloud_die "bundled runtime does not contain the required auto-discovery and monitoring features"
        fi
        return 0
    fi

    command -v uv >/dev/null 2>&1 ||
        cloud_die "source-only package requires uv or a runtime-bundled package"
    [[ -f "${root}/requirements.txt" ]] || cloud_die "requirements.txt is missing"
    [[ -d "${root}/wheels" ]] || cloud_die "wheels directory is missing"

    if [[ ! -x "${venv_dir}/bin/python" ]]; then
        uv venv --python "$python_bin" "$venv_dir" >/dev/null
    fi
    venv_python="${venv_dir}/bin/python"
    [[ -x "$venv_python" ]] || cloud_die "uv did not create ${venv_python}"

    uv pip install \
        --python "$venv_python" \
        --requirements "${root}/requirements.txt"
    polaris_wheel="$(cloud_single_wheel "${root}/wheels" 'polaris_python-*.whl' 'polaris-python')"
    ai_wheel="$(cloud_single_wheel "${root}/wheels" 'polaris_python_ai-*.whl' 'polaris-python-ai')"
    uv pip install \
        --python "$venv_python" \
        --no-deps \
        "$polaris_wheel" \
        "$ai_wheel"

    export POLARIS_PYTHON="$venv_python"
    export PYTHONPATH="${root}/src:${root}${PYTHONPATH:+:${PYTHONPATH}}"
    if [[ "$verify_features" == true ]]; then
        cloud_verify_feature_imports "$venv_python" ||
            cloud_die "source-only runtime does not contain the required auto-discovery and monitoring features"
    fi
}
