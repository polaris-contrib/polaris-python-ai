# Tencent is pleased to support the open source community by making polaris-python-ai available.
#
# Copyright (C) 2026 Tencent. All rights reserved.
#
# Licensed under the BSD 3-Clause License (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# https://opensource.org/licenses/BSD-3-Clause
#
# Unless required by applicable law or agreed to in writing, software distributed
# under the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR
# CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""Tests for cloud deployment, execution and returned-log workflows."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from integration.case_registry import DEFAULT_CLOUD_CASES

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="cloud packaging scripts require a POSIX shell",
)

REPO = Path(__file__).resolve().parents[1]
CLOUD = REPO / "integration" / "cloud"
TARGET_PYTHON = f"{sys.version_info.major}.{sys.version_info.minor}"


def run_bash(*arguments, cwd=REPO, env=None, timeout=120):
    return subprocess.run(
        ["bash", *map(str, arguments)],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def test_build_package_clean_refuses_to_remove_the_repository():
    result = run_bash(CLOUD / "build-package.sh", "--build-root", REPO, "--clean")
    assert result.returncode != 0
    assert "refuses to remove" in result.stderr
    assert (REPO / "pyproject.toml").exists()


def test_build_package_clean_removes_the_given_directories(tmp_path):
    build = tmp_path / "build"
    output = tmp_path / "dist"
    build.mkdir()
    output.mkdir()
    (build / "stale.txt").write_text("x", encoding="utf-8")
    result = run_bash(
        CLOUD / "build-package.sh",
        "--build-root", build,
        "--output-dir", output,
        "--clean",
    )
    assert result.returncode == 0, result.stderr
    assert not build.exists()
    assert not output.exists()


def write_wheel(path: Path, *, name: str, version: str, files: dict[str, str]):
    with zipfile.ZipFile(path, "w") as package:
        for relative, content in files.items():
            package.writestr(relative, content)
        package.writestr(
            f"{name.replace('-', '_')}-{version}.dist-info/METADATA",
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        )


@pytest.mark.parametrize(
    "script",
    [
        "build-package.sh",
        "run-e2e.sh",
        "cleanup.sh",
        "fixtures.sh",
        "pack-logs.sh",
        "import-logs.sh",
    ],
)
def test_cloud_scripts_expose_help(script):
    result = run_bash(CLOUD / script, "--help")
    assert result.returncode == 0, result.stderr
    assert "Usage:" in result.stdout or "usage:" in result.stdout


def test_cloud_package_contains_both_feature_wheels_without_logs(tmp_path):
    polaris_wheel = tmp_path / "polaris_python-0.1.0-py3-none-any.whl"
    ai_wheel = tmp_path / "polaris_python_ai-0.0.1.dev0-py3-none-any.whl"
    write_wheel(
        polaris_wheel,
        name="polaris-python",
        version="0.1.0",
        files={
            "polaris/api/agent_discovery.py": "",
            "polaris/pkg/flow/agent_discovery_flow.py": "",
            "polaris/pkg/model/agent_discovery.py": "",
            "polaris/pkg/config/stat_reporter.py": "",
            "polaris/plugin/stat_reporter/prometheus.py": "",
            "polaris/plugin/stat_reporter/v2.py": "",
        },
    )
    write_wheel(
        ai_wheel,
        name="polaris-python-ai",
        version="0.0.1.dev0",
        files={
            "polaris_ai/a2a/auto_discovery.py": "",
            "polaris_ai/a2a/chain.py": "",
            "polaris_ai/a2a/observation.py": "",
            "polaris_ai/agentscope/auto_discovery.py": "",
            "polaris_ai/agentscope/mcp_observation.py": "",
            "polaris_ai/metrics.py": "",
            "polaris_ai/monitoring.py": "",
            "polaris_ai/langgraph/auto_discovery.py": "",
            "polaris_ai/langgraph/_auto_discovery_tools.py": "",
            "polaris_ai/langgraph/mcp.py": "",
            "polaris_ai/langgraph/skill.py": "",
            "polaris_ai/langgraph/tools.py": "",
            "polaris_ai/langgraph/a2a.py": "",
            "polaris_ai/a2a/cards.py": "",
            "polaris_ai/_mcp.py": "",
            "polaris_ai/_mcp_observation.py": "",
            "polaris_ai/_skill.py": "",
        },
    )
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        "../polaris-python\n"
        "    # via polaris-python-ai\n"
        "a2a-sdk==1.3.0\n"
        "agentscope==2.0.11\n"
        "langgraph==1.2.20\n"
        "psutil==7.2.2\n",
        encoding="utf-8",
    )
    output = tmp_path / "dist"
    build = tmp_path / "build"

    result = run_bash(
        CLOUD / "build-package.sh",
        "--without-runtime",
        "--output-dir",
        output,
        "--build-root",
        build,
        "--name",
        "polaris-python-ai-cloud-test",
        "--polaris-python-root",
        tmp_path / "missing-polaris-python",
        "--polaris-wheel",
        polaris_wheel,
        "--wheel",
        ai_wheel,
        "--requirements",
        requirements,
    )
    assert result.returncode == 0, result.stderr

    archive = output / "polaris-python-ai-cloud-test.tar.gz"
    assert archive.is_file()
    assert Path(f"{archive}.sha256").is_file()
    with tarfile.open(archive, "r:gz") as package:
        names = package.getnames()
        manifest_member = package.extractfile("polaris-python-ai-cloud-test/manifest.json")
        requirements_member = package.extractfile(
            "polaris-python-ai-cloud-test/requirements.txt"
        )
        assert manifest_member is not None
        assert requirements_member is not None
        manifest = json.loads(manifest_member.read())
        packaged_requirements = requirements_member.read().decode("utf-8")

    required = {
        "polaris-python-ai-cloud-test/run-e2e.sh",
        "polaris-python-ai-cloud-test/run-monitoring-e2e.sh",
        "polaris-python-ai-cloud-test/cleanup.sh",
        "polaris-python-ai-cloud-test/cleanup-monitoring.sh",
        "polaris-python-ai-cloud-test/fixtures.sh",
        "polaris-python-ai-cloud-test/pack-logs.sh",
        "polaris-python-ai-cloud-test/import-logs.sh",
        "polaris-python-ai-cloud-test/summarize-results.py",
        "polaris-python-ai-cloud-test/integration/verify_e2e.sh",
        "polaris-python-ai-cloud-test/integration/case_registry.py",
        "polaris-python-ai-cloud-test/integration/cloud/lib.sh",
        "polaris-python-ai-cloud-test/integration/cloud/fixtures.py",
        "polaris-python-ai-cloud-test/integration/cloud/fixtures.sh",
        "polaris-python-ai-cloud-test/examples/agentscope/a2a-auto-discovery/coordinator/main.py",
        "polaris-python-ai-cloud-test/examples/agentscope/monitoring/provider.py",
        "polaris-python-ai-cloud-test/integration/monitoring/run.py",
        "polaris-python-ai-cloud-test/integration/monitoring/run-cloud-push.sh",
        "polaris-python-ai-cloud-test/examples/langgraph/a2a/provider/main.py",
        "polaris-python-ai-cloud-test/examples/langgraph/a2a/consumer/main.py",
        "polaris-python-ai-cloud-test/examples/langgraph/a2a-auto-discovery/coordinator/main.py",
        "polaris-python-ai-cloud-test/examples/langgraph/a2a-auto-discovery/provider/main.py",
        "polaris-python-ai-cloud-test/examples/langgraph/remote_graph/provider/main.py",
        "polaris-python-ai-cloud-test/examples/langgraph/remote_graph/consumer/main.py",
        "polaris-python-ai-cloud-test/examples/langgraph/monitoring/caller.py",
        "polaris-python-ai-cloud-test/integration/cases/langgraph/a2a/test.md",
        "polaris-python-ai-cloud-test/integration/cases/langgraph/a2a-auto-discovery/test.md",
        "polaris-python-ai-cloud-test/integration/cases/langgraph/remote_graph/test.md",
        "polaris-python-ai-cloud-test/wheels/polaris_python-0.1.0-py3-none-any.whl",
        "polaris-python-ai-cloud-test/wheels/polaris_python_ai-0.0.1.dev0-py3-none-any.whl",
    }
    assert required.issubset(names)
    assert manifest["runtime_bundled"] is False
    assert manifest["default_only"] == "agentscope"
    assert manifest["default_selection"] == "all"
    assert manifest["monitoring_default_mode"] == "push"
    assert manifest["monitoring_entrypoint"] == "run-monitoring-e2e.sh"
    assert manifest["suites"] == list(DEFAULT_CLOUD_CASES)
    assert len(manifest["suites"]) == len(DEFAULT_CLOUD_CASES)
    assert manifest["polaris_python_ai"]["git_branch"]
    assert manifest["polaris_python_ai"]["git_commit"] != "unknown"
    assert manifest["polaris_python"]["version"] == "0.1.0"
    assert manifest["wheels"]["polaris-python"] == polaris_wheel.name
    assert manifest["wheels"]["polaris-python-ai"] == ai_wheel.name
    assert "../polaris-python" not in packaged_requirements
    assert str(REPO) not in packaged_requirements
    assert "a2a-sdk==1.3.0" in packaged_requirements
    assert "langgraph==1.2.20" in packaged_requirements
    assert not any(
        "/.logs/" in name
        or "/.runtime/" in name
        or "/__pycache__/" in name
        or "/build/" in name
        or ".egg-info/" in name
        or name.endswith("/.env")
        for name in names
    )


def staged_runtime(root: Path):
    runtime = root / "runtime"
    for relative in (
        "polaris/__init__.py",
        "polaris/api/__init__.py",
        "polaris/api/agent_discovery.py",
        "polaris/pkg/__init__.py",
        "polaris/pkg/config/__init__.py",
        "polaris/pkg/config/stat_reporter.py",
        "polaris/plugin/__init__.py",
        "polaris/plugin/stat_reporter/__init__.py",
        "polaris/plugin/stat_reporter/v2.py",
        "polaris_ai/__init__.py",
        "polaris_ai/a2a/__init__.py",
        "polaris_ai/a2a/auto_discovery.py",
        "polaris_ai/a2a/observation.py",
        "polaris_ai/agentscope/__init__.py",
        "polaris_ai/agentscope/auto_discovery.py",
        "polaris_ai/agentscope/mcp_observation.py",
        "polaris_ai/metrics.py",
        "polaris_ai/monitoring.py",
        "polaris_ai/langgraph/__init__.py",
        "polaris_ai/langgraph/_auto_discovery_tools.py",
        "polaris_ai/langgraph/mcp.py",
        "polaris_ai/langgraph/skill.py",
        "polaris_ai/langgraph/tools.py",
        "polaris_ai/langgraph/a2a.py",
    ):
        path = runtime / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")


def write_staged_package(root: Path):
    root.mkdir(parents=True)
    (root / "pyproject.toml").write_text("[project]\nname='staged'\n", encoding="utf-8")
    (root / "manifest.json").write_text(
        json.dumps({"target_python": TARGET_PYTHON, "package": "staged-package"}) + "\n",
        encoding="utf-8",
    )
    cloud = root / "integration" / "cloud"
    cloud.mkdir(parents=True)
    shutil.copy2(CLOUD / "lib.sh", cloud / "lib.sh")
    shutil.copy2(CLOUD / "summarize-results.py", root / "summarize-results.py")
    shutil.copy2(CLOUD / "run-e2e.sh", root / "run-e2e.sh")
    shutil.copy2(CLOUD / "pack-logs.sh", root / "pack-logs.sh")
    (root / "integration" / "cases").mkdir(parents=True)
    staged_runtime(root)

    verify = root / "integration" / "verify_e2e.sh"
    verify.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "printf '%s\\n' \"$*\" > \"${FAKE_ARGS_FILE}\"\n"
        "printf 'ENV SKILL=%s\\n' \"${POLARIS_SKILL_NAME:-}\" >> \"${FAKE_ARGS_FILE}\"\n"
        "printf 'ENV VERSION=%s\\n' \"${POLARIS_SKILL_VERSION:-}\" >> \"${FAKE_ARGS_FILE}\"\n"
        "printf 'ENV AGENT=%s\\n' \"${POLARIS_AGENT_SERVICE:-}\" >> \"${FAKE_ARGS_FILE}\"\n"
        "printf 'ENV MCP=%s\\n' \"${POLARIS_MCP_SERVICE:-}\" >> \"${FAKE_ARGS_FILE}\"\n"
        "case_dir=\"${ROOT}/integration/cases/agentscope/a2a-auto-discovery\"\n"
        "run_dir=\"${case_dir}/.logs/verify-e2e-test\"\n"
        "mkdir -p \"${run_dir}\" \"${case_dir}/.runtime/resources\"\n"
        "printf 'fake verification\\n' > \"${run_dir}/console.log\"\n"
        "printf 'verified\\n' > \"${run_dir}/verification.log\"\n"
        "exit_code=\"${FAKE_EXIT_CODE:-0}\"\n"
        "cat > \"${run_dir}/result.json\" <<JSON\n"
        "{\"entry\": \"integration/scenarios.py\", \"exit_code\": ${exit_code}, "
        "\"timed_out\": false, \"interrupted\": null, \"action\": \"verify-e2e\"}\n"
        "JSON\n"
        "printf '{\"service\":\"owned\"}\\n' > "
        "\"${case_dir}/.runtime/resources/owned.json\"\n"
        "exit \"$exit_code\"\n",
        encoding="utf-8",
    )
    verify.chmod(0o755)
    monitoring = cloud / "run-monitoring-e2e.sh"
    monitoring.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
args=("$@")
runs_root=""
run_id=""
framework="agentscope"
while [[ $# -ge 2 ]]; do
    case "$1" in
        --runs-root) runs_root="$2"; shift ;;
        --run-id) run_id="$2"; shift ;;
        --framework) framework="$2"; shift ;;
    esac
    shift
done
[[ -n "$runs_root" && -n "$run_id" ]]
run_dir="${runs_root}/${run_id}"
mkdir -p "$run_dir"
if [[ -n "${FAKE_MONITORING_ARGS_FILE:-}" ]]; then
    printf '%s\n' "${args[@]}" > "${FAKE_MONITORING_ARGS_FILE}"
    cp "${FAKE_MONITORING_ARGS_FILE}" "${run_dir}/arguments.txt"
fi
exit_code="${FAKE_MONITORING_EXIT_CODE:-0}"
rc=false
series=0
passed=0
status=failed
if [[ "$exit_code" -eq 0 ]]; then
    rc=true
    series=8
    if [[ "$framework" == langgraph ]]; then series=10; fi
    passed=1
    status=passed
fi
cat > "${run_dir}/summary.json" <<JSON
{"mode":"push","scenario":"mixed","metrics_verified":$rc,
 "series":$series,"samples":$((series * 7)),"passed":$passed,"failed":$((1 - passed)),
 "results":[{"scenario":"$framework/monitoring","run":"$run_id","path":"summary.json",
             "entry":"monitoring","code":$exit_code,"status":"$status"}]}
JSON
exit "$exit_code"
""",
        encoding="utf-8",
    )
    monitoring.chmod(0o755)
    return root


def write_fake_fixtures(root: Path):
    path = root / "integration" / "cloud" / "fixtures.py"
    path.write_text(
        "import json\n"
        "import os\n"
        "import pathlib\n"
        "import sys\n"
        "\n"
        "command = sys.argv[1]\n"
        "state_path = pathlib.Path(sys.argv[sys.argv.index('--state') + 1])\n"
        "calls = pathlib.Path(os.environ['FIXTURE_CALLS_FILE'])\n"
        "with calls.open('a', encoding='utf-8') as stream:\n"
        "    stream.write(command + '\\n')\n"
        "if command == 'prepare':\n"
        "    failure = int(os.environ.get('FAKE_FIXTURE_FAIL', '0'))\n"
        "    if failure:\n"
        "        state_path.write_text(json.dumps({'created': {'skill': {}}}), encoding='utf-8')\n"
        "        sys.exit(failure)\n"
        "    env_path = pathlib.Path(sys.argv[sys.argv.index('--env-file') + 1])\n"
        "    env_path.write_text(\n"
        "        'POLARIS_SKILL_NAME=fake-skill\\n'\n"
        "        'POLARIS_SKILL_VERSION=1.0.0\\n'\n"
        "        'POLARIS_AGENT_SERVICE=fake-agent\\n'\n"
        "        'POLARIS_MCP_SERVICE=fake-mcp\\n',\n"
        "        encoding='utf-8',\n"
        "    )\n"
        "    state_path.write_text(json.dumps({\n"
        "        'created': {'skill': {}, 'agent_service': {}, 'mcp_service': {}},\n"
        "        'external': [],\n"
        "        'effective_env': {'POLARIS_SKILL_NAME': 'fake-skill'},\n"
        "        'cleanup': {'errors': []},\n"
        "    }), encoding='utf-8')\n"
        "    sys.exit(0)\n"
        "if command == 'cleanup':\n"
        "    data = {}\n"
        "    if state_path.exists():\n"
        "        data = json.loads(state_path.read_text(encoding='utf-8'))\n"
        "    data['cleanup'] = {'errors': []}\n"
        "    state_path.write_text(json.dumps(data), encoding='utf-8')\n"
        "    sys.exit(int(os.environ.get('FAKE_CLEANUP_EXIT', '0')))\n"
        "sys.exit(2)\n",
        encoding="utf-8",
    )


def write_staged_cleanup_package(root: Path):
    root.mkdir(parents=True)
    (root / "pyproject.toml").write_text("[project]\nname='staged'\n", encoding="utf-8")
    (root / "manifest.json").write_text(
        json.dumps({"target_python": TARGET_PYTHON, "package": "staged-package"}) + "\n",
        encoding="utf-8",
    )
    (root / "runtime").mkdir()
    cloud = root / "integration" / "cloud"
    cloud.mkdir(parents=True)
    shutil.copy2(CLOUD / "lib.sh", cloud / "lib.sh")
    shutil.copy2(CLOUD / "cleanup.sh", cloud / "cleanup.sh")

    def fake_cleanup(path: Path, name: str, exit_variable: str):
        path.write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            f"printf '{name}\\n' >> \"${{FAKE_CLEANUP_CALLS_FILE}}\"\n"
            "{\n"
            "  printf 'argc=%s\\n' \"$#\"\n"
            "  for argument in \"$@\"; do printf '%s\\n' \"$argument\"; done\n"
            f"}} > \"${{FAKE_{name.upper()}_ARGS_FILE}}\"\n"
            f"exit \"${{{exit_variable}:-0}}\"\n",
            encoding="utf-8",
        )
        path.chmod(0o755)

    fake_cleanup(root / "integration" / "cleanup.sh", "e2e", "FAKE_E2E_CLEANUP_EXIT")
    fake_cleanup(cloud / "cleanup-monitoring.sh", "monitoring", "FAKE_MONITORING_CLEANUP_EXIT")
    return root


def run_staged_cleanup(
    root: Path, *arguments, e2e_exit=0, monitoring_exit=0, extra_env=None,
):
    calls = root / "cleanup-calls.txt"
    e2e_arguments = root / "e2e-arguments.txt"
    monitoring_arguments = root / "monitoring-arguments.txt"
    env = os.environ.copy()
    env.update(
        CLOUD_PYTHON=sys.executable,
        FAKE_CLEANUP_CALLS_FILE=str(calls),
        FAKE_E2E_ARGS_FILE=str(e2e_arguments),
        FAKE_MONITORING_ARGS_FILE=str(monitoring_arguments),
        FAKE_E2E_CLEANUP_EXIT=str(e2e_exit),
        FAKE_MONITORING_CLEANUP_EXIT=str(monitoring_exit),
    )
    if extra_env:
        env.update(extra_env)
    result = run_bash(
        root / "integration" / "cloud" / "cleanup.sh",
        *arguments,
        cwd=root,
        env=env,
    )
    return result, calls, e2e_arguments, monitoring_arguments


def test_cloud_cleanup_deletes_e2e_and_monitoring_services(tmp_path):
    root = write_staged_cleanup_package(tmp_path / "package")
    result, calls, e2e_arguments, monitoring_arguments = run_staged_cleanup(
        root, "--force", "--delete-services",
    )

    assert result.returncode == 0, result.stderr
    assert calls.read_text(encoding="utf-8").splitlines() == ["e2e", "monitoring"]
    assert e2e_arguments.read_text(encoding="utf-8").splitlines() == [
        "argc=2", "--force", "--delete-services",
    ]
    assert monitoring_arguments.read_text(encoding="utf-8").splitlines() == ["argc=0"]


def test_cloud_cleanup_dry_run_previews_monitoring_services(tmp_path):
    root = write_staged_cleanup_package(tmp_path / "package")
    result, calls, e2e_arguments, monitoring_arguments = run_staged_cleanup(
        root, "--dry-run", "--delete-services",
    )

    assert result.returncode == 0, result.stderr
    assert calls.read_text(encoding="utf-8").splitlines() == ["e2e", "monitoring"]
    assert e2e_arguments.read_text(encoding="utf-8").splitlines() == [
        "argc=2", "--dry-run", "--delete-services",
    ]
    assert monitoring_arguments.read_text(encoding="utf-8").splitlines() == [
        "argc=1", "--dry-run",
    ]


def test_cloud_cleanup_keeps_monitoring_services_without_delete_flag(tmp_path):
    root = write_staged_cleanup_package(tmp_path / "package")
    result, calls, e2e_arguments, monitoring_arguments = run_staged_cleanup(
        root, "--force", "--keep-logs",
    )

    assert result.returncode == 0, result.stderr
    assert calls.read_text(encoding="utf-8").splitlines() == ["e2e"]
    assert e2e_arguments.read_text(encoding="utf-8").splitlines() == [
        "argc=2", "--force", "--keep-logs",
    ]
    assert not monitoring_arguments.exists()


@pytest.mark.parametrize("dry_run", [False, True])
def test_cloud_cleanup_deletes_retained_fixtures_with_delete_services(tmp_path, dry_run):
    root = write_staged_cleanup_package(tmp_path / "package")
    state = root / "cloud-runs" / "run-retained" / "fixtures.json"
    state.parent.mkdir(parents=True)
    state.write_text('{"created": {"skill": {"name": "fixture-skill"}}}', encoding="utf-8")
    calls_file = tmp_path / "fixture-cleanup-calls.txt"
    fake = root / "integration" / "cloud" / "fixtures.py"
    fake.write_text(
        "import os, pathlib, sys\n"
        "pathlib.Path(os.environ['FAKE_FIXTURE_CALLS_FILE']).write_text(\n"
        "    '\\n'.join(sys.argv[1:]) + '\\n', encoding='utf-8',\n"
        ")\n",
        encoding="utf-8",
    )
    arguments = ["--force", "--delete-services"]
    if dry_run:
        arguments.insert(0, "--dry-run")
    result, _, _, _ = run_staged_cleanup(
        root,
        *arguments,
        extra_env={"FAKE_FIXTURE_CALLS_FILE": str(calls_file)},
    )

    assert result.returncode == 0, result.stderr
    expected = ["cleanup", "--state", str(state)]
    if dry_run:
        expected.append("--dry-run")
    assert calls_file.read_text(encoding="utf-8").splitlines() == expected


def test_cloud_cleanup_keeps_retained_fixtures_without_delete_flag(tmp_path):
    root = write_staged_cleanup_package(tmp_path / "package")
    state = root / "cloud-runs" / "run-retained" / "fixtures.json"
    state.parent.mkdir(parents=True)
    state.write_text('{"created": {"skill": {"name": "fixture-skill"}}}', encoding="utf-8")
    calls_file = tmp_path / "fixture-cleanup-calls.txt"
    fake = root / "integration" / "cloud" / "fixtures.py"
    fake.write_text(
        "import os, pathlib, sys\n"
        "pathlib.Path(os.environ['FAKE_FIXTURE_CALLS_FILE']).write_text(\n"
        "    '\\n'.join(sys.argv[1:]) + '\\n', encoding='utf-8',\n"
        ")\n",
        encoding="utf-8",
    )
    result, _, _, _ = run_staged_cleanup(
        root,
        "--force",
        extra_env={"FAKE_FIXTURE_CALLS_FILE": str(calls_file)},
    )

    assert result.returncode == 0, result.stderr
    assert not calls_file.exists()


def test_cloud_cleanup_runs_monitoring_after_e2e_failure(tmp_path):
    root = write_staged_cleanup_package(tmp_path / "package")
    result, calls, _, monitoring_arguments = run_staged_cleanup(
        root, "--force", "--delete-services", e2e_exit=7,
    )

    assert result.returncode == 7
    assert calls.read_text(encoding="utf-8").splitlines() == ["e2e", "monitoring"]
    assert monitoring_arguments.read_text(encoding="utf-8").splitlines() == ["argc=0"]


def test_cloud_cleanup_returns_monitoring_failure(tmp_path):
    root = write_staged_cleanup_package(tmp_path / "package")
    result, calls, _, _ = run_staged_cleanup(
        root, "--force", "--delete-services", monitoring_exit=9,
    )

    assert result.returncode == 9
    assert calls.read_text(encoding="utf-8").splitlines() == ["e2e", "monitoring"]


def test_cloud_runner_defaults_to_all_cases_including_monitoring(tmp_path):
    root = write_staged_package(tmp_path / "package")
    write_fake_fixtures(root)
    arguments = tmp_path / "arguments.txt"
    monitoring_arguments = tmp_path / "monitoring-arguments.txt"
    calls = tmp_path / "fixture-calls.txt"
    env = os.environ.copy()
    env["FAKE_ARGS_FILE"] = str(arguments)
    env["FAKE_MONITORING_ARGS_FILE"] = str(monitoring_arguments)
    env["FIXTURE_CALLS_FILE"] = str(calls)
    env["FAKE_EXIT_CODE"] = "0"

    result = run_bash(
        root / "run-e2e.sh",
        "--server",
        "registry:8091",
        "--python",
        sys.executable,
        "--run-id",
        "run-test",
        "--runs-root",
        root / "cloud-runs",
        "--no-archive",
        cwd=root,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    verified = arguments.read_text(encoding="utf-8")
    assert "--only" not in verified
    assert calls.read_text(encoding="utf-8").splitlines() == ["prepare", "cleanup"]

    run = root / "cloud-runs" / "run-test"
    for framework in ("agentscope", "langgraph"):
        child = run / f"monitoring-{framework}"
        monitored = (child / "arguments.txt").read_text(encoding="utf-8").splitlines()
        assert monitored == [
            "--server", "registry:8091",
            "--namespace", "polaris-python-ai-integration",
            "--pushgateway-address", "http://registry:9091",
            "--mode", "push",
            "--python", sys.executable,
            "--runs-root", str(run),
            "--framework", framework,
            "--run-id", f"monitoring-{framework}",
            "--ownership-id", f"monitoring-{framework}-run-test",
            "--no-archive",
        ]
        assert (child / "summary.json").is_file()
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    assert manifest["exit_code"] == 0
    assert manifest["only"] == ""
    assert manifest["pushgateway"] == "http://registry:9091"
    assert manifest["run_e2e"] is True
    assert manifest["monitoring"] is True
    assert manifest["retain"] is False
    assert manifest["prepare_fixtures"] is True
    assert "retain=false" in (run / "environment.txt").read_text(encoding="utf-8")
    assert "--retain" not in verified.splitlines()[0].split()
    assert summary["passed"] == 3
    assert summary["failed"] == 0
    assert {item["scenario"] for item in summary["results"]} == {
        "agentscope/a2a-auto-discovery",
        "agentscope/monitoring",
        "langgraph/monitoring",
    }
    assert summary["metrics_verified"] is True
    assert summary["series"] == 18
    assert summary["samples"] == 126
    assert (
        run
        / "logs"
        / "agentscope"
        / "a2a-auto-discovery"
        / "verify-e2e-test"
        / "result.json"
    ).is_file()
    assert (
        run
        / "runtime-records"
        / "agentscope"
        / "a2a-auto-discovery"
        / ".runtime"
        / "resources"
        / "owned.json"
    ).is_file()
    analysis = (run / "analysis.txt").read_text(encoding="utf-8")
    assert "3 passed, 0 failed" in analysis
    assert "agentscope/monitoring" in analysis
    assert "Metrics verified: True" in analysis
    assert "18 / 126" in analysis


def test_cloud_runner_retain_propagates_to_single_case_and_monitoring(tmp_path):
    framework = "agentscope"
    case = "agentscope/a2a/skill"
    root = write_staged_package(tmp_path / "package")
    write_fake_fixtures(root)
    arguments = tmp_path / "arguments.txt"
    monitoring_arguments = tmp_path / "monitoring-arguments.txt"
    calls = tmp_path / "fixture-calls.txt"
    env = os.environ.copy()
    env["FAKE_ARGS_FILE"] = str(arguments)
    env["FAKE_MONITORING_ARGS_FILE"] = str(monitoring_arguments)
    env["FIXTURE_CALLS_FILE"] = str(calls)

    result = run_bash(
        root / "run-e2e.sh",
        "--server",
        "registry:8091",
        "--only",
        f"{case},{framework}/monitoring",
        "--retain",
        "--python",
        sys.executable,
        "--run-id",
        "run-retain",
        "--runs-root",
        root / "cloud-runs",
        "--no-archive",
        cwd=root,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert arguments.read_text(encoding="utf-8").splitlines()[0] == (
        f"--only {case} --retain"
    )
    monitored = monitoring_arguments.read_text(encoding="utf-8").splitlines()
    assert "--retain" in monitored
    assert monitored[monitored.index("--framework") + 1] == framework
    assert calls.read_text(encoding="utf-8").splitlines() == ["prepare"]

    run = root / "cloud-runs" / "run-retain"
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["retain"] is True
    assert manifest["fixtures"]["retained"] is True
    assert not (run / "fixtures-cleanup.log").exists()
    assert "retain=true" in (run / "environment.txt").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "selection,monitored_framework",
    [
        ("agentscope", "agentscope"),
        ("langgraph", "langgraph"),
        ("agentscope/a2a", ""),
    ],
)
def test_cloud_runner_retains_group_processes_and_resources(
    tmp_path, selection, monitored_framework,
):
    root = write_staged_package(tmp_path / "package")
    write_fake_fixtures(root)
    arguments = tmp_path / "arguments.txt"
    monitoring_arguments = tmp_path / "monitoring-arguments.txt"
    calls = tmp_path / "fixture-calls.txt"
    env = os.environ.copy()
    env["FAKE_ARGS_FILE"] = str(arguments)
    env["FAKE_MONITORING_ARGS_FILE"] = str(monitoring_arguments)
    env["FIXTURE_CALLS_FILE"] = str(calls)

    result = run_bash(
        root / "run-e2e.sh",
        "--server",
        "registry:8091",
        "--only",
        selection,
        "--retain",
        "--python",
        sys.executable,
        "--run-id",
        "run-retain-group",
        "--runs-root",
        root / "cloud-runs",
        "--no-archive",
        cwd=root,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert arguments.read_text(encoding="utf-8").splitlines()[0] == (
        f"--only {selection} --retain"
    )
    assert calls.read_text(encoding="utf-8").splitlines() == ["prepare"]
    if monitored_framework:
        monitored = monitoring_arguments.read_text(encoding="utf-8").splitlines()
        assert "--retain" in monitored
        assert monitored[monitored.index("--framework") + 1] == monitored_framework
    else:
        assert not monitoring_arguments.exists()
    run = root / "cloud-runs" / "run-retain-group"
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["retain"] is True
    assert manifest["fixtures"]["retained"] is True
    assert manifest["exit_code"] == 0


def test_cloud_runner_all_accepts_retain(tmp_path):
    root = write_staged_package(tmp_path / "package")
    write_fake_fixtures(root)
    arguments = tmp_path / "arguments.txt"
    monitoring_arguments = tmp_path / "monitoring-arguments.txt"
    calls = tmp_path / "fixture-calls.txt"
    env = os.environ.copy()
    env["FAKE_ARGS_FILE"] = str(arguments)
    env["FAKE_MONITORING_ARGS_FILE"] = str(monitoring_arguments)
    env["FIXTURE_CALLS_FILE"] = str(calls)

    result = run_bash(
        root / "run-e2e.sh",
        "--server",
        "registry:8091",
        "--all",
        "--retain",
        "--python",
        sys.executable,
        "--run-id",
        "run-retain-all",
        "--runs-root",
        root / "cloud-runs",
        "--no-archive",
        cwd=root,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert arguments.read_text(encoding="utf-8").splitlines()[0] == "--retain"
    assert calls.read_text(encoding="utf-8").splitlines() == ["prepare"]
    monitored = monitoring_arguments.read_text(encoding="utf-8").splitlines()
    assert "--retain" in monitored
    manifest = json.loads(
        (root / "cloud-runs" / "run-retain-all" / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["retain"] is True
    assert manifest["fixtures"]["retained"] is True
    assert manifest["exit_code"] == 0


@pytest.mark.parametrize("framework", ["agentscope", "langgraph"])
def test_cloud_runner_only_monitoring_defaults_to_push_and_no_fixtures(tmp_path, framework):
    root = write_staged_package(tmp_path / "package")
    arguments = tmp_path / "arguments.txt"
    monitoring_arguments = tmp_path / "monitoring-arguments.txt"
    env = os.environ.copy()
    env["FAKE_ARGS_FILE"] = str(arguments)
    env["FAKE_MONITORING_ARGS_FILE"] = str(monitoring_arguments)

    result = run_bash(
        root / "run-e2e.sh",
        "--server",
        "10.0.0.7:8091",
        "--only",
        f"{framework}/monitoring",
        "--python",
        sys.executable,
        "--run-id",
        "run-monitoring",
        "--runs-root",
        root / "cloud-runs",
        "--no-archive",
        cwd=root,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert not arguments.exists()
    run = root / "cloud-runs" / "run-monitoring"
    monitored = monitoring_arguments.read_text(encoding="utf-8").splitlines()
    assert monitored[monitored.index("--pushgateway-address") + 1] == "http://10.0.0.7:9091"
    assert monitored[monitored.index("--mode") + 1] == "push"
    assert monitored[monitored.index("--framework") + 1] == framework
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["only"] == f"{framework}/monitoring"
    assert manifest["prepare_fixtures"] is False
    assert manifest["run_e2e"] is False
    assert manifest["monitoring"] is True
    summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    assert summary["passed"] == 1
    assert summary["failed"] == 0
    assert summary["results"][0]["scenario"] == f"{framework}/monitoring"
    assert summary["metrics_verified"] is True
    assert not (run / "fixtures.json").exists()


def test_cloud_runner_mixed_selection_and_pushgateway_override(tmp_path):
    root = write_staged_package(tmp_path / "package")
    arguments = tmp_path / "arguments.txt"
    monitoring_arguments = tmp_path / "monitoring-arguments.txt"
    env = os.environ.copy()
    env["FAKE_ARGS_FILE"] = str(arguments)
    env["FAKE_MONITORING_ARGS_FILE"] = str(monitoring_arguments)

    result = run_bash(
        root / "run-e2e.sh",
        "--server",
        "registry:8091",
        "--only",
        "agentscope/a2a-auto-discovery,agentscope/monitoring",
        "--pushgateway-address",
        "http://gateway.internal:19091",
        "--python",
        sys.executable,
        "--run-id",
        "run-mixed",
        "--runs-root",
        root / "cloud-runs",
        "--no-archive",
        cwd=root,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert "--only agentscope/a2a-auto-discovery" in arguments.read_text(encoding="utf-8")
    monitored = monitoring_arguments.read_text(encoding="utf-8").splitlines()
    assert monitored[monitored.index("--pushgateway-address") + 1] == (
        "http://gateway.internal:19091"
    )
    run = root / "cloud-runs" / "run-mixed"
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["only"] == "agentscope/a2a-auto-discovery,agentscope/monitoring"
    assert manifest["pushgateway"] == "http://gateway.internal:19091"
    summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    assert summary["passed"] == 2
    assert {item["scenario"] for item in summary["results"]} == {
        "agentscope/a2a-auto-discovery",
        "agentscope/monitoring",
    }


def test_cloud_runner_prechecks_langgraph_cases_with_whitespace(tmp_path):
    root = write_staged_package(tmp_path / "package")
    (root / "runtime" / "polaris_ai" / "langgraph" / "_auto_discovery_tools.py").unlink()
    result = run_bash(
        root / "run-e2e.sh",
        "--server", "registry:8091",
        "--only", "agentscope/a2a-auto-discovery, \tlanggraph/a2a-auto-discovery ",
        "--python", sys.executable,
        cwd=root,
    )
    assert result.returncode != 0
    assert "runtime does not contain the LangGraph A2A auto-discovery tools" in result.stderr


def test_cloud_runner_runs_monitoring_when_e2e_cases_fail(tmp_path):
    root = write_staged_package(tmp_path / "package")
    arguments = tmp_path / "arguments.txt"
    monitoring_arguments = tmp_path / "monitoring-arguments.txt"
    env = os.environ.copy()
    env["FAKE_ARGS_FILE"] = str(arguments)
    env["FAKE_MONITORING_ARGS_FILE"] = str(monitoring_arguments)
    env["FAKE_EXIT_CODE"] = "5"

    result = run_bash(
        root / "run-e2e.sh",
        "--server",
        "registry:8091",
        "--only",
        "agentscope/a2a-auto-discovery,agentscope/monitoring",
        "--python",
        sys.executable,
        "--run-id",
        "run-partial",
        "--runs-root",
        root / "cloud-runs",
        "--no-archive",
        cwd=root,
        env=env,
    )
    assert result.returncode == 5
    assert monitoring_arguments.is_file()
    run = root / "cloud-runs" / "run-partial"
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["exit_code"] == 5
    summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    assert summary["passed"] == 1
    assert summary["failed"] == 1
    statuses = {item["scenario"]: item["status"] for item in summary["results"]}
    assert statuses == {
        "agentscope/a2a-auto-discovery": "failed",
        "agentscope/monitoring": "passed",
    }


def test_cloud_runner_all_prepares_and_cleans_up_fixtures(tmp_path):
    root = write_staged_package(tmp_path / "package")
    write_fake_fixtures(root)
    arguments = tmp_path / "arguments.txt"
    calls = tmp_path / "fixture-calls.txt"
    env = os.environ.copy()
    env["FAKE_ARGS_FILE"] = str(arguments)
    env["FIXTURE_CALLS_FILE"] = str(calls)

    result = run_bash(
        root / "run-e2e.sh",
        "--server",
        "registry:8091",
        "--namespace",
        "polaris-python-integration",
        "--python",
        sys.executable,
        "--run-id",
        "run-all",
        "--runs-root",
        root / "cloud-runs",
        "--no-archive",
        "--all",
        cwd=root,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert calls.read_text(encoding="utf-8").splitlines() == ["prepare", "cleanup"]
    verified = arguments.read_text(encoding="utf-8")
    assert "ENV SKILL=fake-skill" in verified
    assert "ENV VERSION=1.0.0" in verified
    assert "ENV AGENT=fake-agent" in verified
    assert "ENV MCP=fake-mcp" in verified

    run = root / "cloud-runs" / "run-all"
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["prepare_fixtures"] is True
    assert manifest["only"] == ""
    assert manifest["exit_code"] == 0
    assert manifest["fixtures"]["created"] == ["agent_service", "mcp_service", "skill"]
    assert manifest["fixtures"]["effective_env"]["POLARIS_SKILL_NAME"] == "fake-skill"
    assert manifest["fixtures"]["cleanup_errors"] == []
    assert manifest["fixtures_cleanup_exit_code"] == 0
    environment = (run / "environment.txt").read_text(encoding="utf-8")
    assert "namespace=polaris-python-integration" in environment
    assert "prepare_fixtures=true" in environment
    assert "POLARIS_SKILL_NAME=fake-skill" in environment
    assert "POLARIS_AGENT_SERVICE=fake-agent" in environment
    assert "POLARIS_MCP_SERVICE=fake-mcp" in environment
    assert (run / "fixtures.json").is_file()
    assert (run / "fixtures.env").is_file()


@pytest.mark.parametrize(
    "only,expected",
    [
        ("agentscope/mcp", True),
        ("agentscope/mcp,agentscope/a2a-auto-discovery", True),
        ("agentscope/skill/published", True),
        ("agentscope/runtime", True),
        ("agentscope/a2a/provider", False),
        ("agentscope/mcp/agent", False),
        ("agentscope/a2a-auto-discovery", False),
        ("langgraph", True),
        ("langgraph/a2a", True),
        ("langgraph/a2a-auto-discovery", False),
        ("langgraph/a2a/agentcard", True),
        ("langgraph/mcp", True),
        ("langgraph/mcp/agent", False),
        ("langgraph/skill", True),
        ("langgraph/skill/mounted", True),
        ("langgraph/a2a/dynamic_skill", True),
        ("langgraph/remote_graph", False),
    ],
)
def test_cloud_runner_auto_prepares_only_for_fixture_cases(tmp_path, only, expected):
    root = write_staged_package(tmp_path / "package")
    write_fake_fixtures(root)
    arguments = tmp_path / "arguments.txt"
    calls = tmp_path / "fixture-calls.txt"
    env = os.environ.copy()
    env["FAKE_ARGS_FILE"] = str(arguments)
    env["FIXTURE_CALLS_FILE"] = str(calls)

    result = run_bash(
        root / "run-e2e.sh",
        "--server",
        "registry:8091",
        "--python",
        sys.executable,
        "--run-id",
        "run-only",
        "--runs-root",
        root / "cloud-runs",
        "--no-archive",
        "--only",
        only,
        cwd=root,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    actual_calls = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
    assert actual_calls == (["prepare", "cleanup"] if expected else [])
    manifest = json.loads(
        (root / "cloud-runs" / "run-only" / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["prepare_fixtures"] is expected
    verified = arguments.read_text(encoding="utf-8")
    assert ("ENV SKILL=fake-skill" in verified) is expected


def test_cloud_runner_no_prepare_fixtures_overrides_all(tmp_path):
    root = write_staged_package(tmp_path / "package")
    write_fake_fixtures(root)
    arguments = tmp_path / "arguments.txt"
    calls = tmp_path / "fixture-calls.txt"
    env = os.environ.copy()
    env["FAKE_ARGS_FILE"] = str(arguments)
    env["FIXTURE_CALLS_FILE"] = str(calls)

    result = run_bash(
        root / "run-e2e.sh",
        "--server",
        "registry:8091",
        "--python",
        sys.executable,
        "--run-id",
        "run-no-fixtures",
        "--runs-root",
        root / "cloud-runs",
        "--no-archive",
        "--all",
        "--no-prepare-fixtures",
        cwd=root,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert not calls.exists()
    manifest = json.loads(
        (root / "cloud-runs" / "run-no-fixtures" / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["prepare_fixtures"] is False


def test_cloud_runner_stops_after_prepare_failure_and_cleans_partial_state(tmp_path):
    root = write_staged_package(tmp_path / "package")
    write_fake_fixtures(root)
    arguments = tmp_path / "arguments.txt"
    calls = tmp_path / "fixture-calls.txt"
    env = os.environ.copy()
    env["FAKE_ARGS_FILE"] = str(arguments)
    env["FIXTURE_CALLS_FILE"] = str(calls)
    env["FAKE_FIXTURE_FAIL"] = "3"

    result = run_bash(
        root / "run-e2e.sh",
        "--server",
        "registry:8091",
        "--python",
        sys.executable,
        "--run-id",
        "run-fail-fixture",
        "--runs-root",
        root / "cloud-runs",
        "--no-archive",
        "--all",
        cwd=root,
        env=env,
    )
    assert result.returncode == 3
    assert calls.read_text(encoding="utf-8").splitlines() == ["prepare", "cleanup"]
    assert not arguments.exists()
    run = root / "cloud-runs" / "run-fail-fixture"
    manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["exit_code"] == 3
    assert manifest["fixtures"]["created"] == ["skill"]
    assert manifest["fixtures_cleanup_exit_code"] == 0
    log = (run / "run.log").read_text(encoding="utf-8")
    assert "fixture preparation failed" in log
    assert "Skipping verification" in log


def test_cloud_log_pack_and_local_import(tmp_path):
    run = tmp_path / "cloud-runs" / "run-20261218_120000-1"
    passed = run / "logs" / "agentscope" / "a2a-auto-discovery" / "verify-e2e-pass"
    failed = run / "logs" / "agentscope" / "a2a" / "verify-e2e-fail"
    passed.mkdir(parents=True)
    failed.mkdir(parents=True)
    (run / "manifest.json").write_text(
        json.dumps({
            "run_id": run.name,
            "package": "polaris-python-ai-cloud-test",
            "server": "127.0.0.1:8091",
            "namespace": "polaris-python-ai-integration",
            "only": "agentscope/a2a-auto-discovery,agentscope/a2a",
            "started_at": "2026-12-18T12:00:00Z",
            "finished_at": "2026-12-18T12:01:00Z",
            "exit_code": 1,
        }),
        encoding="utf-8",
    )
    (run / "run.log").write_text("verification output\n", encoding="utf-8")
    (passed / "result.json").write_text(
        json.dumps({
            "entry": "integration/scenarios.py",
            "exit_code": 0,
            "timed_out": False,
            "interrupted": None,
            "action": "verify-e2e",
        }),
        encoding="utf-8",
    )
    (failed / "result.json").write_text(
        json.dumps({
            "entry": "integration/scenarios.py",
            "exit_code": 7,
            "timed_out": False,
            "interrupted": None,
            "action": "verify-e2e",
        }),
        encoding="utf-8",
    )

    archive = tmp_path / "returned-logs.tar.gz"
    packed = run_bash(
        CLOUD / "pack-logs.sh",
        "--run-dir",
        run,
        "--output",
        archive,
    )
    assert packed.returncode == 0, packed.stderr
    assert archive.is_file()
    assert Path(f"{archive}.sha256").is_file()
    assert ".tar.gz.sha256" in packed.stdout
    assert "1 passed, 1 failed" in (run / "analysis.txt").read_text(encoding="utf-8")

    imported = tmp_path / "imported"
    result = run_bash(
        CLOUD / "import-logs.sh",
        archive,
        "--output-dir",
        imported,
    )
    assert result.returncode == 0, result.stderr
    analysis = imported / run.name / "analysis.txt"
    assert analysis.is_file()
    text = analysis.read_text(encoding="utf-8")
    assert "1 passed, 1 failed" in text
    assert "agentscope/a2a-auto-discovery" in text
    assert "agentscope/a2a" in text


def test_cloud_import_rejects_truncated_log_archive(tmp_path):
    archive = tmp_path / "truncated-logs.tar.gz"
    archive.write_bytes(bytes.fromhex("1f8b0800000000000003"))
    imported = tmp_path / "imported"

    result = run_bash(
        CLOUD / "import-logs.sh",
        archive,
        "--output-dir",
        imported,
    )

    assert result.returncode != 0
    assert "invalid or truncated log archive" in result.stderr


def test_integration_entrypoint_prefers_bundled_runtime(tmp_path):
    root = tmp_path / "package"
    integration = root / "integration"
    integration.mkdir(parents=True)
    shutil.copy2(REPO / "integration" / "_scripts.sh", integration / "_scripts.sh")
    (root / "manifest.json").write_text(
        json.dumps({"target_python": TARGET_PYTHON}) + "\n",
        encoding="utf-8",
    )
    (root / "runtime").mkdir()
    (integration / "runner.py").write_text(
        "import json, os, sys\n"
        "print(json.dumps({\n"
        "    'executable': sys.executable,\n"
        "    'pythonpath': os.environ.get('PYTHONPATH', ''),\n"
        "    'args': sys.argv[1:],\n"
        "}))\n",
        encoding="utf-8",
    )
    verify = integration / "verify.sh"
    verify.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "integration_dir=\"$(cd -- \"$(dirname -- \"${BASH_SOURCE[0]}\")\" && pwd)\"\n"
        "source \"${integration_dir}/_scripts.sh\"\n"
        "integration_manage \"${integration_dir}/cases\" verify \"$@\"\n",
        encoding="utf-8",
    )
    verify.chmod(0o755)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / f"python{TARGET_PYTHON}").symlink_to(sys.executable)
    env = os.environ.copy()
    env.pop("POLARIS_PYTHON", None)
    env.pop("PYTHONPATH", None)
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"

    result = run_bash(verify, "--only", "agentscope/a2a-auto-discovery", cwd=root, env=env)
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert Path(payload["executable"]).resolve() == Path(sys.executable).resolve()
    assert str(root / "runtime") in payload["pythonpath"].split(os.pathsep)
    assert payload["args"][-2:] == ["--only", "agentscope/a2a-auto-discovery"]


def test_source_only_runtime_installs_requirements_then_local_wheels(tmp_path):
    root = tmp_path / "package"
    (root / "wheels").mkdir(parents=True)
    (root / "requirements.txt").write_text("agentscope==2.0.11\n", encoding="utf-8")
    polaris_wheel = root / "wheels" / "polaris_python-0.1.0-py3-none-any.whl"
    ai_wheel = root / "wheels" / "polaris_python_ai-0.0.1.dev0-py3-none-any.whl"
    polaris_wheel.write_bytes(b"wheel")
    ai_wheel.write_bytes(b"wheel")
    for relative in (
        "polaris/__init__.py",
        "polaris/api/__init__.py",
        "polaris/api/agent_discovery.py",
        "polaris/pkg/__init__.py",
        "polaris/pkg/config/__init__.py",
        "polaris/pkg/config/stat_reporter.py",
        "polaris/plugin/__init__.py",
        "polaris/plugin/stat_reporter/__init__.py",
        "polaris/plugin/stat_reporter/v2.py",
        "polaris_ai/__init__.py",
        "polaris_ai/a2a/__init__.py",
        "polaris_ai/a2a/auto_discovery.py",
        "polaris_ai/a2a/observation.py",
        "polaris_ai/agentscope/__init__.py",
        "polaris_ai/agentscope/auto_discovery.py",
        "polaris_ai/agentscope/mcp_observation.py",
        "polaris_ai/metrics.py",
        "polaris_ai/monitoring.py",
    ):
        path = root / "src" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    uv_log = tmp_path / "uv.log"
    fake_uv = bin_dir / "uv"
    fake_uv.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "printf '%s\\n' \"$*\" >> \"${UV_LOG}\"\n"
        "if [[ \"$1\" == \"venv\" ]]; then\n"
        "  destination=\"\"\n"
        "  for argument in \"$@\"; do destination=\"$argument\"; done\n"
        "  mkdir -p \"${destination}/bin\"\n"
        "  ln -sf \"${FAKE_PYTHON}\" \"${destination}/bin/python\"\n"
        "fi\n",
        encoding="utf-8",
    )
    fake_uv.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    env["UV_LOG"] = str(uv_log)
    env["FAKE_PYTHON"] = sys.executable

    result = run_bash(
        "-c",
        f'source "{CLOUD / "lib.sh"}"; '
        f'cloud_prepare_runtime "{root}" "{sys.executable}" "{TARGET_PYTHON}"; '
        'printf "%s\\n%s\\n" "$POLARIS_PYTHON" "$PYTHONPATH"',
        cwd=tmp_path,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert Path(lines[0]) == root / ".venv" / "bin" / "python"
    assert str(root / "src") in lines[1].split(os.pathsep)

    calls = uv_log.read_text(encoding="utf-8")
    assert "venv --python" in calls
    assert f"--requirements {root / 'requirements.txt'}" in calls
    assert "--no-deps" in calls
    assert str(polaris_wheel) in calls
    assert str(ai_wheel) in calls
