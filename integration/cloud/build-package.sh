#!/usr/bin/env bash
# Build a cloud deployment package for the polaris-python-ai real-service E2E suite.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/../.." && pwd)"
BUILD_ROOT="${SCRIPT_DIR}/.build"
OUTPUT_DIR="${SCRIPT_DIR}/dist"
DEFAULT_POLARIS_ROOT="${REPO_ROOT}/../polaris-python"
POLARIS_PYTHON_ROOT="${POLARIS_PYTHON_ROOT:-${DEFAULT_POLARIS_ROOT}}"
PACKAGE_NAME=""
PACKAGE_NAME_EXPLICIT=false
PYTHON_VERSION="3.12"
PYTHON_PLATFORM="x86_64-manylinux_2_28"
BUNDLE_RUNTIME=true
AI_WHEEL_OVERRIDE=""
POLARIS_WHEEL_OVERRIDE=""
REQUIREMENTS_OVERRIDE=""
KEEP_OLD=false

usage() {
    cat <<EOF
Usage: $0 [options]

Options:
  --output-dir DIR          Archive output directory; default: ${OUTPUT_DIR}
  --build-root DIR          Temporary build root; default: ${BUILD_ROOT}
  --name NAME               Package basename; default: generated from version/git/time
  --python-version VER      Runtime Python version; default: ${PYTHON_VERSION}
  --python-platform TAG     Runtime platform; default: ${PYTHON_PLATFORM}
  --polaris-python-root DIR Local polaris-python feature checkout
  --without-runtime         Do not bundle dependencies; cloud needs uv and network
  --wheel PATH              Use an existing polaris-python-ai wheel
  --polaris-wheel PATH      Use an existing polaris-python wheel
  --requirements PATH       Use an existing third-party requirements file
  --keep-old                Keep older timestamped packages in the output directory
  --clean                   Remove build and output directories, then exit
  -h, --help                Show this help

The package contains the polaris-python-ai source, examples, integration cases,
both local feature wheels, and an optional Linux Python runtime. Tokens and
runtime addresses are never included.
EOF
}

die() {
    echo "ERROR: $*" >&2
    exit 1
}

clean_dir() {
    local dir="$1" option="$2" resolved
    [[ -n "$dir" ]] || die "--clean refuses to remove an empty ${option} path"
    [[ -d "$dir" ]] || return 0
    resolved="$(cd -- "$dir" && pwd -P)"
    case "$resolved" in
        /|"${HOME:-}"|"${REPO_ROOT}"|"${SCRIPT_DIR}")
            die "--clean refuses to remove ${resolved}"
            ;;
    esac
    # Never remove a directory that holds the repository or this script.
    case "${REPO_ROOT}/" in
        "${resolved}/"*) die "--clean refuses to remove ${resolved}: it contains the repository" ;;
    esac
    case "${SCRIPT_DIR}/" in
        "${resolved}/"*) die "--clean refuses to remove ${resolved}: it contains this script" ;;
    esac
    rm -rf -- "$resolved"
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --output-dir)
            [[ $# -ge 2 ]] || die "$1 requires a value"
            OUTPUT_DIR="$2"
            shift 2
            ;;
        --build-root)
            [[ $# -ge 2 ]] || die "$1 requires a value"
            BUILD_ROOT="$2"
            shift 2
            ;;
        --name)
            [[ $# -ge 2 ]] || die "$1 requires a value"
            PACKAGE_NAME="$2"
            PACKAGE_NAME_EXPLICIT=true
            shift 2
            ;;
        --python-version)
            [[ $# -ge 2 ]] || die "$1 requires a value"
            PYTHON_VERSION="$2"
            shift 2
            ;;
        --python-platform)
            [[ $# -ge 2 ]] || die "$1 requires a value"
            PYTHON_PLATFORM="$2"
            shift 2
            ;;
        --polaris-python-root)
            [[ $# -ge 2 ]] || die "$1 requires a value"
            POLARIS_PYTHON_ROOT="$2"
            shift 2
            ;;
        --without-runtime)
            BUNDLE_RUNTIME=false
            shift
            ;;
        --wheel)
            [[ $# -ge 2 ]] || die "$1 requires a value"
            AI_WHEEL_OVERRIDE="$2"
            shift 2
            ;;
        --polaris-wheel)
            [[ $# -ge 2 ]] || die "$1 requires a value"
            POLARIS_WHEEL_OVERRIDE="$2"
            shift 2
            ;;
        --requirements)
            [[ $# -ge 2 ]] || die "$1 requires a value"
            REQUIREMENTS_OVERRIDE="$2"
            shift 2
            ;;
        --keep-old)
            KEEP_OLD=true
            shift
            ;;
        --clean)
            clean_dir "$BUILD_ROOT" "--build-root"
            clean_dir "$OUTPUT_DIR" "--output-dir"
            echo "Removed ${BUILD_ROOT} and ${OUTPUT_DIR}"
            exit 0
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            die "unknown argument: $1"
            ;;
    esac
done

[[ "$PYTHON_VERSION" =~ ^[0-9]+\.[0-9]+$ ]] ||
    die "--python-version must use MAJOR.MINOR form"
[[ "$PYTHON_PLATFORM" =~ ^[A-Za-z0-9_.-]+$ ]] ||
    die "--python-platform contains unsupported characters"
[[ -f "${REPO_ROOT}/pyproject.toml" ]] || die "pyproject.toml not found in ${REPO_ROOT}"
[[ -f "${REPO_ROOT}/src/polaris_ai/a2a/auto_discovery.py" ]] ||
    die "polaris-python-ai A2A auto-discovery source is missing"
[[ -f "${REPO_ROOT}/src/polaris_ai/agentscope/auto_discovery.py" ]] ||
    die "polaris-python-ai AgentScope auto-discovery source is missing"
[[ -f "${REPO_ROOT}/examples/agentscope/a2a-auto-discovery/coordinator/main.py" ]] ||
    die "A2A auto-discovery coordinator example is missing"
[[ -f "${REPO_ROOT}/integration/cases/agentscope/a2a-auto-discovery/test.md" ]] ||
    die "A2A auto-discovery integration case is missing"
for relative in \
    src/polaris_ai/monitoring.py \
    src/polaris_ai/metrics.py \
    src/polaris_ai/a2a/observation.py \
    src/polaris_ai/agentscope/mcp_observation.py \
    examples/agentscope/monitoring/provider.py \
    examples/agentscope/monitoring/caller.py \
    examples/langgraph/monitoring/caller.py \
    integration/monitoring/run.py \
    integration/monitoring/run-cloud-push.sh; do
    [[ -f "${REPO_ROOT}/${relative}" ]] ||
        die "polaris-python-ai monitoring source is missing: ${relative}"
done
for relative in \
    src/polaris_ai/langgraph/auto_discovery.py \
    src/polaris_ai/langgraph/_auto_discovery_tools.py \
    src/polaris_ai/langgraph/mcp.py \
    src/polaris_ai/langgraph/skill.py \
    examples/langgraph/mcp/agent/main.py \
    examples/langgraph/skill/console_agent/main.py \
    examples/agentscope/skill/dynamic_agent/main.py \
    examples/langgraph/skill/dynamic_agent/main.py \
    integration/cases/langgraph/a2a/dynamic_skill/test.md \
    integration/cases/langgraph/a2a/agentcard/test.md \
    examples/langgraph/a2a/provider/main.py \
    examples/langgraph/a2a/consumer/main.py \
    examples/langgraph/a2a-auto-discovery/coordinator/main.py \
    examples/langgraph/a2a-auto-discovery/provider/main.py \
    examples/langgraph/remote_graph/provider/main.py \
    examples/langgraph/remote_graph/consumer/main.py \
    integration/cases/langgraph/a2a/test.md \
    integration/cases/langgraph/a2a-auto-discovery/test.md \
    integration/cases/langgraph/remote_graph/test.md; do
    [[ -f "${REPO_ROOT}/${relative}" ]] || die "LangGraph integration file is missing: ${relative}"
done
command -v python3 >/dev/null 2>&1 || die "python3 is required to build the deployment package"

if [[ -n "$REQUIREMENTS_OVERRIDE" ]]; then
    [[ -f "$REQUIREMENTS_OVERRIDE" ]] ||
        die "requirements file not found: ${REQUIREMENTS_OVERRIDE}"
else
    [[ -f "${REPO_ROOT}/uv.lock" ]] || die "uv.lock not found in ${REPO_ROOT}"
    command -v uv >/dev/null 2>&1 || die "uv is required to export locked requirements"
fi
if [[ "$BUNDLE_RUNTIME" == true ]]; then
    command -v uv >/dev/null 2>&1 || die "uv is required to bundle the runtime"
fi

read_source_version() {
    python3 - "$1" <<'PY'
import ast
import pathlib
import sys

tree = ast.parse(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
for node in tree.body:
    if (
        isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "__version__"
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    ):
        print(node.value.value)
        raise SystemExit(0)
raise SystemExit("__version__ assignment not found")
PY
}

read_wheel_version() {
    python3 - "$1" <<'PY'
import email
import pathlib
import sys
import zipfile

wheel = pathlib.Path(sys.argv[1])
with zipfile.ZipFile(wheel) as package:
    metadata = next(
        (name for name in package.namelist() if name.endswith(".dist-info/METADATA")),
        None,
    )
    if metadata is None:
        raise SystemExit(f"wheel metadata not found: {wheel}")
    message = email.message_from_bytes(package.read(metadata))
version = message.get("Version")
if not version:
    raise SystemExit(f"wheel version not found: {wheel}")
print(version)
PY
}

git_value() {
    local root="$1"
    shift
    if [[ -d "$root" ]] && git -C "$root" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
        git -C "$root" rev-parse "$@" 2>/dev/null || echo unknown
    else
        echo unknown
    fi
}

git_dirty() {
    local root="$1"
    if [[ -d "$root" ]] && git -C "$root" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
        if [[ -n "$(git -C "$root" status --porcelain --untracked-files=normal 2>/dev/null)" ]]; then
            echo true
        else
            echo false
        fi
    else
        echo unknown
    fi
}

AI_VERSION="$(read_source_version "${REPO_ROOT}/src/polaris_ai/_version.py")"
AI_GIT_BRANCH="$(git_value "$REPO_ROOT" --abbrev-ref HEAD)"
AI_GIT_COMMIT="$(git_value "$REPO_ROOT" --short=12 HEAD)"
AI_GIT_DIRTY="$(git_dirty "$REPO_ROOT")"

POLARIS_ROOT_AVAILABLE=false
if [[ -d "$POLARIS_PYTHON_ROOT" ]]; then
    POLARIS_PYTHON_ROOT="$(cd -- "$POLARIS_PYTHON_ROOT" && pwd)"
fi
if [[ -f "${POLARIS_PYTHON_ROOT}/pyproject.toml" ]]; then
    POLARIS_ROOT_AVAILABLE=true
fi
if [[ "$POLARIS_ROOT_AVAILABLE" == false && -z "$POLARIS_WHEEL_OVERRIDE" ]]; then
    die "polaris-python feature checkout not found: ${POLARIS_PYTHON_ROOT}"
fi
if [[ "$POLARIS_ROOT_AVAILABLE" == true && -z "$POLARIS_WHEEL_OVERRIDE" ]]; then
    for relative in \
        src/polaris/api/agent_discovery.py \
        src/polaris/pkg/flow/agent_discovery_flow.py \
        src/polaris/pkg/model/agent_discovery.py \
        src/polaris/plugin/stat_reporter/v2.py \
        src/polaris/plugin/stat_reporter/prometheus.py \
        src/polaris/pkg/config/stat_reporter.py; do
        [[ -f "${POLARIS_PYTHON_ROOT}/${relative}" ]] ||
            die "polaris-python feature source is missing: ${relative}"
    done
fi

POLARIS_VERSION=""
POLARIS_GIT_BRANCH="unknown"
POLARIS_GIT_COMMIT="unknown"
POLARIS_GIT_DIRTY="unknown"
if [[ "$POLARIS_ROOT_AVAILABLE" == true ]]; then
    POLARIS_VERSION="$(read_source_version "${POLARIS_PYTHON_ROOT}/src/polaris/_version.py")"
    POLARIS_GIT_BRANCH="$(git_value "$POLARIS_PYTHON_ROOT" --abbrev-ref HEAD)"
    POLARIS_GIT_COMMIT="$(git_value "$POLARIS_PYTHON_ROOT" --short=12 HEAD)"
    POLARIS_GIT_DIRTY="$(git_dirty "$POLARIS_PYTHON_ROOT")"
fi

STAMP="$(date '+%Y%m%d_%H%M%S')"
DIRTY_SUFFIX=""
if [[ "$AI_GIT_DIRTY" == true || "$POLARIS_GIT_DIRTY" == true ]]; then
    DIRTY_SUFFIX="-dirty"
fi
PACKAGE_NAME="${PACKAGE_NAME:-polaris-python-ai-cloud-${AI_VERSION}-${AI_GIT_COMMIT}${DIRTY_SUFFIX}-${STAMP}}"
[[ "$PACKAGE_NAME" =~ ^[A-Za-z0-9_.-]+$ ]] ||
    die "--name may contain only letters, digits, dot, underscore and dash"

mkdir -p "$BUILD_ROOT" "$OUTPUT_DIR"
BUILD_ROOT="$(cd -- "$BUILD_ROOT" && pwd)"
OUTPUT_DIR="$(cd -- "$OUTPUT_DIR" && pwd)"
STAGE_DIR="${BUILD_ROOT}/${PACKAGE_NAME}"
WHEEL_ROOT="${BUILD_ROOT}/${PACKAGE_NAME}-wheels"
RAW_REQUIREMENTS="${BUILD_ROOT}/${PACKAGE_NAME}-requirements.raw.txt"

rm -rf -- "$STAGE_DIR" "$WHEEL_ROOT"
mkdir -p "$STAGE_DIR" "$WHEEL_ROOT/polaris-python" "$WHEEL_ROOT/polaris-python-ai"

echo "[1/6] Copying source, examples and integration material"
cp -R "${REPO_ROOT}/src" "${STAGE_DIR}/src"
cp -R "${REPO_ROOT}/examples" "${STAGE_DIR}/examples"
cp -R "${REPO_ROOT}/integration" "${STAGE_DIR}/integration"
cp "${REPO_ROOT}/pyproject.toml" "$STAGE_DIR/"
[[ -f "${REPO_ROOT}/uv.lock" ]] && cp "${REPO_ROOT}/uv.lock" "$STAGE_DIR/"
for file in README.md README-zh.md LICENSE; do
    [[ -f "${REPO_ROOT}/${file}" ]] && cp "${REPO_ROOT}/${file}" "$STAGE_DIR/"
done

find "$STAGE_DIR" -type d \
    \( -name __pycache__ -o -name .logs -o -name .runtime -o -name .build \
       -o -name .pytest_cache -o -name .ruff_cache -o -name dist \
       -o -name .venv -o -name .git -o -name .idea -o -name build \
       -o -name '*.egg-info' \) \
    -prune -exec rm -rf -- {} +
find "$STAGE_DIR" -type f \
    \( -name '*.pyc' -o -name '*.pyo' -o -name '*.log' -o -name '.env' \
       -o -name '.DS_Store' -o -name bin -o -name x86-bin \) \
    -delete
rm -rf -- "$STAGE_DIR/integration/cloud/dist" "$STAGE_DIR/integration/cloud/.build"

install -m 0755 "${SCRIPT_DIR}/run-e2e.sh" "${STAGE_DIR}/run-e2e.sh"
install -m 0755 "${SCRIPT_DIR}/run-monitoring-e2e.sh" "${STAGE_DIR}/run-monitoring-e2e.sh"
install -m 0755 "${SCRIPT_DIR}/cleanup.sh" "${STAGE_DIR}/cleanup.sh"
install -m 0755 "${SCRIPT_DIR}/cleanup-monitoring.sh" "${STAGE_DIR}/cleanup-monitoring.sh"
install -m 0755 "${SCRIPT_DIR}/fixtures.sh" "${STAGE_DIR}/fixtures.sh"
install -m 0755 "${SCRIPT_DIR}/pack-logs.sh" "${STAGE_DIR}/pack-logs.sh"
install -m 0755 "${SCRIPT_DIR}/import-logs.sh" "${STAGE_DIR}/import-logs.sh"
install -m 0755 "${SCRIPT_DIR}/summarize-results.py" "${STAGE_DIR}/summarize-results.py"
cp "${SCRIPT_DIR}/README-zh.md" "${STAGE_DIR}/CLOUD-README-zh.md"
cp "${SCRIPT_DIR}/README.md" "${STAGE_DIR}/CLOUD-README.md"

echo "[2/6] Preparing local feature wheels"
if [[ -n "$POLARIS_WHEEL_OVERRIDE" ]]; then
    [[ -f "$POLARIS_WHEEL_OVERRIDE" ]] ||
        die "polaris-python wheel not found: ${POLARIS_WHEEL_OVERRIDE}"
    cp "$POLARIS_WHEEL_OVERRIDE" "$WHEEL_ROOT/polaris-python/"
else
    uv build --quiet --wheel --out-dir "$WHEEL_ROOT/polaris-python" "$POLARIS_PYTHON_ROOT" >/dev/null
fi
if [[ -n "$AI_WHEEL_OVERRIDE" ]]; then
    [[ -f "$AI_WHEEL_OVERRIDE" ]] || die "polaris-python-ai wheel not found: ${AI_WHEEL_OVERRIDE}"
    cp "$AI_WHEEL_OVERRIDE" "$WHEEL_ROOT/polaris-python-ai/"
else
    uv build --quiet --wheel --out-dir "$WHEEL_ROOT/polaris-python-ai" "$REPO_ROOT" >/dev/null
fi

POLARIS_WHEEL="$(find "$WHEEL_ROOT/polaris-python" -maxdepth 1 -type f -name '*.whl' -print -quit)"
AI_WHEEL="$(find "$WHEEL_ROOT/polaris-python-ai" -maxdepth 1 -type f -name '*.whl' -print -quit)"
[[ -n "$POLARIS_WHEEL" ]] || die "polaris-python wheel build produced no artifact"
[[ -n "$AI_WHEEL" ]] || die "polaris-python-ai wheel build produced no artifact"
if [[ -z "$POLARIS_VERSION" ]]; then
    POLARIS_VERSION="$(read_wheel_version "$POLARIS_WHEEL")"
fi

python3 - "$POLARIS_WHEEL" "$AI_WHEEL" <<'PY'
import pathlib
import sys
import zipfile

required = {
    pathlib.Path(sys.argv[1]): {
        "polaris/api/agent_discovery.py",
        "polaris/pkg/flow/agent_discovery_flow.py",
        "polaris/pkg/model/agent_discovery.py",
        "polaris/pkg/config/stat_reporter.py",
        "polaris/plugin/stat_reporter/prometheus.py",
        "polaris/plugin/stat_reporter/v2.py",
    },
    pathlib.Path(sys.argv[2]): {
        "polaris_ai/a2a/auto_discovery.py",
        "polaris_ai/a2a/chain.py",
        "polaris_ai/a2a/observation.py",
        "polaris_ai/agentscope/auto_discovery.py",
        "polaris_ai/agentscope/mcp_observation.py",
        "polaris_ai/metrics.py",
        "polaris_ai/monitoring.py",
        "polaris_ai/langgraph/auto_discovery.py",
        "polaris_ai/langgraph/_auto_discovery_tools.py",
        "polaris_ai/langgraph/mcp.py",
        "polaris_ai/langgraph/skill.py",
        "polaris_ai/langgraph/tools.py",
        "polaris_ai/langgraph/a2a.py",
        "polaris_ai/a2a/cards.py",
        "polaris_ai/_mcp.py",
        "polaris_ai/_mcp_observation.py",
        "polaris_ai/_skill.py",
    },
}
missing = []
for wheel, names in required.items():
    with zipfile.ZipFile(wheel) as package:
        contents = set(package.namelist())
    missing.extend(f"{wheel.name}: {name}" for name in sorted(names - contents))
if missing:
    raise SystemExit("feature wheel validation failed:\n  " + "\n  ".join(missing))
PY

mkdir -p "$STAGE_DIR/wheels"
cp "$POLARIS_WHEEL" "$AI_WHEEL" "$STAGE_DIR/wheels/"

echo "[3/6] Preparing locked third-party requirements"
if [[ -n "$REQUIREMENTS_OVERRIDE" ]]; then
    cp "$REQUIREMENTS_OVERRIDE" "$RAW_REQUIREMENTS"
    REQUIREMENTS_SOURCE="$(basename "$REQUIREMENTS_OVERRIDE")"
else
    uv export \
        --project "$REPO_ROOT" \
        --locked \
        --extra mcp \
        --extra langgraph \
        --extra langgraph-mcp \
        --extra langgraph-skill \
        --group dev \
        --no-emit-project \
        --no-editable \
        --no-hashes \
        --format requirements.txt \
        --output-file "$RAW_REQUIREMENTS" >/dev/null
    REQUIREMENTS_SOURCE="uv.lock"
fi

python3 - "$RAW_REQUIREMENTS" "$STAGE_DIR/requirements.txt" <<'PY'
import pathlib
import re
import sys

source = pathlib.Path(sys.argv[1])
destination = pathlib.Path(sys.argv[2])
lines = source.read_text(encoding="utf-8").splitlines()


def is_local_polaris(value: str) -> bool:
    value = value.strip()
    for prefix in ("-e ", "--editable "):
        if value.startswith(prefix):
            value = value[len(prefix):].strip()
    if value == "../polaris-python" or value.endswith("/polaris-python"):
        return True
    return bool(
        re.match(
            r"^polaris-python(?:\[[^\]]*\])?(?:\s|@|==|~=|!=|<=|>=|<|>)",
            value,
        )
    )


output = [
    "# Third-party dependencies for the polaris-python-ai cloud package.",
    "# polaris-python and polaris-python-ai are installed from wheels/.",
]
skipping = False
for line in lines:
    stripped = line.strip()
    if stripped.startswith("# This file was autogenerated by uv") or stripped.startswith(
        "#    uv export "
    ):
        continue
    continuation = bool(line) and line[:1].isspace()
    if not continuation:
        skipping = bool(stripped) and not stripped.startswith("#") and is_local_polaris(stripped)
    if not skipping:
        output.append(line)

text = "\n".join(output).rstrip() + "\n"
if re.search(
    r"(?m)^\s*(?:-e\s+|--editable\s+)?(?:\.\./polaris-python\b|"
    r"polaris-python(?:\[[^\]]*\])?\s*@)",
    text,
):
    raise SystemExit("local polaris-python requirement was not removed")
destination.write_text(text, encoding="utf-8")
PY

echo "[4/6] Preparing runtime"
RUNTIME_BUNDLED=false
if [[ "$BUNDLE_RUNTIME" == true ]]; then
    mkdir -p "$STAGE_DIR/runtime"
    uv pip install \
        --target "$STAGE_DIR/runtime" \
        --python-version "$PYTHON_VERSION" \
        --python-platform "$PYTHON_PLATFORM" \
        --only-binary :all: \
        --no-cache \
        --requirements "$STAGE_DIR/requirements.txt"
    uv pip install \
        --target "$STAGE_DIR/runtime" \
        --python-version "$PYTHON_VERSION" \
        --python-platform "$PYTHON_PLATFORM" \
        --no-deps \
        --no-cache \
        "${STAGE_DIR}/wheels/$(basename "$POLARIS_WHEEL")" \
        "${STAGE_DIR}/wheels/$(basename "$AI_WHEEL")"
    for relative in \
        polaris/api/agent_discovery.py \
        polaris/pkg/flow/agent_discovery_flow.py \
        polaris/pkg/model/agent_discovery.py \
        polaris/pkg/config/stat_reporter.py \
        polaris/plugin/stat_reporter/prometheus.py \
        polaris/plugin/stat_reporter/v2.py \
        polaris_ai/a2a/auto_discovery.py \
        polaris_ai/a2a/observation.py \
        polaris_ai/agentscope/auto_discovery.py \
        polaris_ai/agentscope/mcp_observation.py \
        polaris_ai/metrics.py \
        polaris_ai/monitoring.py \
        polaris_ai/langgraph/auto_discovery.py \
        polaris_ai/langgraph/_auto_discovery_tools.py \
        polaris_ai/langgraph/mcp.py \
        polaris_ai/langgraph/skill.py \
        polaris_ai/langgraph/tools.py \
        polaris_ai/langgraph/a2a.py \
        polaris_ai/a2a/cards.py \
        polaris_ai/_mcp.py \
        polaris_ai/_mcp_observation.py \
        polaris_ai/_skill.py \
        langgraph/prebuilt/tool_node.py; do
        [[ -f "${STAGE_DIR}/runtime/${relative}" ]] ||
            die "bundled runtime is missing ${relative}"
    done
    RUNTIME_BUNDLED=true
fi

echo "[5/6] Writing manifest and checksums"
BUILD_AT="$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
export PACKAGE_NAME AI_VERSION POLARIS_VERSION AI_GIT_BRANCH AI_GIT_COMMIT AI_GIT_DIRTY
export POLARIS_GIT_BRANCH POLARIS_GIT_COMMIT POLARIS_GIT_DIRTY
export PYTHON_VERSION PYTHON_PLATFORM RUNTIME_BUNDLED BUILD_AT STAGE_DIR REPO_ROOT
export POLARIS_PYTHON_ROOT REQUIREMENTS_SOURCE
export POLARIS_WHEEL_NAME="$(basename "$POLARIS_WHEEL")"
export AI_WHEEL_NAME="$(basename "$AI_WHEEL")"
python3 - <<'PY'
import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
stage = Path(os.environ["STAGE_DIR"])
registry_path = stage / "integration" / "case_registry.py"
spec = importlib.util.spec_from_file_location("polaris_ai_case_registry", registry_path)
if spec is None or spec.loader is None:
    raise SystemExit(f"case registry is not importable: {registry_path}")
registry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(registry)
manifest = {
    "package": os.environ["PACKAGE_NAME"],
    "built_at": os.environ["BUILD_AT"],
    "target_python": os.environ["PYTHON_VERSION"],
    "target_platform": os.environ["PYTHON_PLATFORM"],
    "runtime_bundled": os.environ["RUNTIME_BUNDLED"] == "true",
    "default_only": registry.DEFAULT_CLOUD_SELECTOR,
    "default_selection": "all",
    "monitoring_default_mode": "push",
    "suites": list(registry.DEFAULT_CLOUD_CASES),
    "monitoring_entrypoint": "run-monitoring-e2e.sh",
    "entrypoints": [
        "run-e2e.sh",
        "run-monitoring-e2e.sh",
        "cleanup.sh",
        "cleanup-monitoring.sh",
        "pack-logs.sh",
        "import-logs.sh",
    ],
    "requirements_source": os.environ["REQUIREMENTS_SOURCE"],
    "wheels": {
        "polaris-python": os.environ["POLARIS_WHEEL_NAME"],
        "polaris-python-ai": os.environ["AI_WHEEL_NAME"],
    },
    "polaris_python_ai": {
        "version": os.environ["AI_VERSION"],
        "git_branch": os.environ["AI_GIT_BRANCH"],
        "git_commit": os.environ["AI_GIT_COMMIT"],
        "git_dirty": os.environ["AI_GIT_DIRTY"],
        "source_root": os.environ["REPO_ROOT"],
    },
    "polaris_python": {
        "version": os.environ["POLARIS_VERSION"],
        "git_branch": os.environ["POLARIS_GIT_BRANCH"],
        "git_commit": os.environ["POLARIS_GIT_COMMIT"],
        "git_dirty": os.environ["POLARIS_GIT_DIRTY"],
        "source_root": os.environ["POLARIS_PYTHON_ROOT"],
    },
}
(stage / "manifest.json").write_text(
    json.dumps(manifest, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
)

checksums = []
for path in sorted(stage.rglob("*")):
    if not path.is_file() or path.name == "SHA256SUMS":
        continue
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    checksums.append(f"{digest.hexdigest()}  {path.relative_to(stage).as_posix()}")
(stage / "SHA256SUMS").write_text("\n".join(checksums) + "\n", encoding="utf-8")
PY

echo "[6/6] Creating archive"
if [[ "$KEEP_OLD" == false && "$PACKAGE_NAME_EXPLICIT" == false ]]; then
    rm -f -- "$OUTPUT_DIR/polaris-python-ai-cloud-${AI_VERSION}-${AI_GIT_COMMIT}-"*.tar.gz "$OUTPUT_DIR/polaris-python-ai-cloud-${AI_VERSION}-${AI_GIT_COMMIT}-"*.sha256
fi
ARCHIVE="${OUTPUT_DIR}/${PACKAGE_NAME}.tar.gz"
COPYFILE_DISABLE=1 tar -czf "$ARCHIVE" -C "$BUILD_ROOT" "$PACKAGE_NAME"
if command -v sha256sum >/dev/null 2>&1; then
    (
        cd "$OUTPUT_DIR"
        sha256sum "$(basename "$ARCHIVE")" > "$(basename "$ARCHIVE").sha256"
    )
else
    (
        cd "$OUTPUT_DIR"
        shasum -a 256 "$(basename "$ARCHIVE")" > "$(basename "$ARCHIVE").sha256"
    )
fi
rm -rf -- "$STAGE_DIR" "$WHEEL_ROOT" "$RAW_REQUIREMENTS"

cat <<EOF

Package:  ${ARCHIVE}
Checksum: ${ARCHIVE}.sha256
Runtime:  $([[ "$RUNTIME_BUNDLED" == true ]] && echo bundled || echo cloud-install)

Upload:
  scp ${ARCHIVE} ${ARCHIVE}.sha256 <user>@<cloud-host>:~/

On the cloud host:
  tar xzf $(basename "$ARCHIVE")
  cd ${PACKAGE_NAME}
  # Default: all E2E cases plus both monitoring cases in Push mode.
  ./run-e2e.sh --server <polaris-host>:8091
  # Monitoring-only run (Push gateways default to http://<polaris-host>:9091):
  ./run-monitoring-e2e.sh --server <polaris-host>:8091
EOF
