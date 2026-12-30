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

"""Regression checks for integration runners, example entry points and cleanup scope."""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import psutil
import pytest

from integration import runner as manager
from integration import support
from integration.case_registry import DEFAULT_CLOUD_CASES, DEFAULT_E2E_CASES

REPO = Path(__file__).resolve().parents[1]


def test_default_case_registry_matches_runner_and_cloud_manifest_order():
    assert manager.GROUPS[""] == list(DEFAULT_E2E_CASES)
    assert manager.GROUPS["agentscope"] == [
        case for case in DEFAULT_E2E_CASES if case.startswith("agentscope/")
    ]
    assert manager.GROUPS["langgraph"] == [
        "langgraph/a2a",
        "langgraph/a2a-auto-discovery",
        "langgraph/remote_graph",
        "langgraph/mcp",
        "langgraph/mcp/agent",
        "langgraph/skill/published",
        "langgraph/skill/mounted",
        "langgraph/skill/console_agent",
        "langgraph/a2a/dynamic_skill",
        "langgraph/a2a/agentcard",
    ]
    assert DEFAULT_CLOUD_CASES == DEFAULT_E2E_CASES + ("agentscope/monitoring", "langgraph/monitoring")


@pytest.fixture
def example_tree(tmp_path, monkeypatch):
    root = tmp_path / "integration" / "cases"
    examples = tmp_path / "examples"
    for name in (
        "agentscope/skill/published",
        "agentscope/skill/mounted",
        "agentscope/a2a",
        "agentscope/a2a/skill",
        "agentscope/mcp",
        "agentscope/runtime",
    ):
        (root / name).mkdir(parents=True)
        (examples / name).mkdir(parents=True)
    monkeypatch.setattr(manager, "EXAMPLES", examples)
    monkeypatch.setattr(manager, "CASES_ROOT", root)
    monkeypatch.setattr(manager, "INTEGRATION", tmp_path / "integration")
    monkeypatch.setattr(manager, "REPO", tmp_path)
    return root


@pytest.mark.parametrize(
    "script",
    [
        "integration/verify.sh",
        "integration/verify_e2e.sh",
        "integration/logs.sh",
        "integration/cleanup.sh",
    ],
)
def test_entry_points_work_outside_project(script, tmp_path):
    path = REPO / script
    if os.name != "nt":
        assert os.access(path, os.X_OK)
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("Bash is unavailable")
    env = dict(os.environ, POLARIS_PYTHON=sys.executable)
    result = subprocess.run(
        [bash, path.as_posix(), "--help"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "usage:" in result.stdout


def test_group_selection_accepts_nested_names_and_rejects_unknown():
    assert manager.verification_targets("", "agentscope/skill") == [
        "agentscope/skill/published",
        "agentscope/skill/mounted",
        "agentscope/skill/console_agent",
    ]
    assert manager.verification_targets("agentscope", "a2a") == [
        "agentscope/a2a",
        "agentscope/a2a/streaming_provider",
        "agentscope/a2a/console_consumer",
        "agentscope/a2a/state_resume",
        "agentscope/a2a/skill",
        "agentscope/a2a/dynamic_skill",
    ]
    assert manager.verification_targets("agentscope", "mcp") == [
        "agentscope/mcp",
        "agentscope/mcp/agent",
    ]
    assert manager.verification_targets("agentscope", "runtime") == [
        "agentscope/runtime",
        "agentscope/runtime/multi_agent",
    ]
    assert manager.verification_targets("agentscope/a2a", "skill") == ["agentscope/a2a/skill"]
    assert manager.verification_targets("", "agentscope/a2a/provider") == [
        "agentscope/a2a/provider"
    ]
    with pytest.raises(ValueError, match="Unknown demo"):
        manager.verification_targets("", "unknown")


@pytest.mark.parametrize("exit_code", [0, 7])
def test_runner_retains_exit_code_and_output(example_tree, exit_code):
    directory = example_tree / "agentscope/skill/published"
    entry = directory / "verify.py"
    entry.write_text(f"print('verified', flush=True)\nraise SystemExit({exit_code})\n")
    assert manager.run_process(directory, entry, [], "verify", 3) == exit_code
    (run,) = (directory / ".logs").iterdir()
    result = json.loads((run / "result.json").read_text(encoding="utf-8"))
    assert result["exit_code"] == exit_code
    assert not result["timed_out"] and result["interrupted"] is None
    assert (run / "console.log").read_text(encoding="utf-8") == "verified\n"


def test_runner_sets_retain_environment_only_when_requested(example_tree, monkeypatch):
    directory = example_tree / "agentscope/a2a"
    (directory / "provider").mkdir()
    entry = directory / "verify.py"
    entry.write_text(
        "import os\nprint(os.getenv('POLARIS_E2E_RETAIN', 'missing'), flush=True)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("POLARIS_E2E_RETAIN", "parent-value")

    assert manager.run_process(directory, entry, [], "verify-e2e", 3, retain=True) == 0
    assert manager.run_process(directory, entry, [], "verify-e2e", 3) == 0

    outputs = {
        (run / "console.log").read_text(encoding="utf-8")
        for run in (directory / ".logs").iterdir()
    }
    assert outputs == {"1\n", "missing\n"}


def test_runner_detaches_when_retained_child_reports_ready(example_tree):
    import time

    directory = example_tree / "agentscope/a2a"
    entry = directory / "verify.py"
    entry.write_text(
        "import json, os, pathlib, time\n"
        "pathlib.Path(os.environ['POLARIS_E2E_RETAIN_READY_FILE']).write_text("
        "json.dumps({'ready': True}), encoding='utf-8')\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    started = time.monotonic()
    try:
        assert manager.run_process(directory, entry, [], "verify-e2e", 3, retain=True) == 0
        assert time.monotonic() - started < 2
        (run,) = (directory / ".logs").iterdir()
        result = json.loads((run / "result.json").read_text(encoding="utf-8"))
        assert result["retained"] is True
        process = psutil.Process(result["pid"])
        assert process.is_running()
    finally:
        if "result" in locals() and result.get("pid"):
            try:
                psutil.Process(result["pid"]).kill()
            except psutil.NoSuchProcess:
                pass


def test_e2e_group_retain_retains_every_expanded_case(example_tree, monkeypatch):
    called = []

    def run(directory, *args, **kwargs):
        called.append((directory.relative_to(example_tree).as_posix(), kwargs.get("retain")))
        return 0

    monkeypatch.setattr(manager, "run_process", run)
    monkeypatch.setattr(manager, "track_process", lambda *args: None)
    for framework in ("agentscope", "langgraph"):
        called.clear()
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "manage",
                "--directory",
                str(example_tree),
                "verify-e2e",
                "--only",
                framework,
                "--retain",
            ],
        )
        assert manager.main() == 0
        assert called == [(target, True) for target in manager.GROUPS[framework]]


def test_e2e_single_case_retain_is_accepted(example_tree, monkeypatch):
    called = []

    def run(directory, *args, **kwargs):
        called.append((directory.relative_to(example_tree).as_posix(), kwargs.get("retain")))
        return 0

    monkeypatch.setattr(manager, "run_process", run)
    monkeypatch.setattr(manager, "track_process", lambda *args: None)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "manage",
            "--directory",
            str(example_tree),
            "verify-e2e",
            "--only",
            "agentscope/a2a/provider",
            "--retain",
        ],
    )
    assert manager.main() == 0
    assert called == [("agentscope/a2a/provider", True)]


def test_e2e_group_retain_keeps_each_case_alive_until_cleanup(example_tree, monkeypatch):
    root = example_tree
    fake_entry = root.parents[1] / "fake_scenarios.py"
    fake_entry.write_text(
        "import json, os, pathlib, time\n"
        "import psutil\n"
        "process = psutil.Process()\n"
        "pathlib.Path(os.environ['POLARIS_E2E_RETAIN_READY_FILE']).write_text(\n"
        "    json.dumps({'pid': process.pid, 'ready': True}), encoding='utf-8',\n"
        ")\n"
        "case = pathlib.Path(os.environ['POLARIS_DEMO_DIRECTORY'])\n"
        "record = case / '.runtime' / 'processes' / f'{process.pid}.json'\n"
        "record.parent.mkdir(parents=True, exist_ok=True)\n"
        "record.write_text(json.dumps({\n"
        "    'pid': process.pid, 'created': process.create_time(),\n"
        "    'command': process.cmdline(),\n"
        "    'entry': str((case / 'scenarios.py').resolve()),\n"
        "}), encoding='utf-8')\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(manager, "CASES_SCRIPT", fake_entry)
    monkeypatch.setattr(manager, "track_process", lambda *args: None)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "manage",
            "--directory",
            str(root),
            "verify-e2e",
            "--only",
            "agentscope/skill/published,agentscope/skill/mounted",
            "--retain",
        ],
    )
    pids = []
    try:
        assert manager.main() == 0
        for case in ("agentscope/skill/published", "agentscope/skill/mounted"):
            (run,) = (root / case / ".logs").iterdir()
            result = json.loads((run / "result.json").read_text(encoding="utf-8"))
            assert result["retained"] is True
            process = psutil.Process(result["pid"])
            assert process.is_running()
            pids.append(result["pid"])
        assert len(set(pids)) == 2

        manager.cleanup(
            root,
            SimpleNamespace(force=True, dry_run=False, keep_logs=True, delete_services=False),
        )
        for pid in pids:
            deadline = time.monotonic() + 5
            while True:
                try:
                    process = psutil.Process(pid)
                    if not process.is_running():
                        break
                except psutil.NoSuchProcess:
                    break
                if time.monotonic() >= deadline:
                    pytest.fail(f"retained process {pid} is still running after cleanup")
                time.sleep(0.05)
        for case in ("agentscope/skill/published", "agentscope/skill/mounted"):
            assert not list((root / case / ".runtime" / "processes").glob("*.json"))
    finally:
        for pid in pids:
            try:
                psutil.Process(pid).kill()
            except psutil.NoSuchProcess:
                pass


def test_e2e_namespace_defaults_to_dedicated_namespace(monkeypatch):
    monkeypatch.delenv("POLARIS_E2E_NAMESPACE", raising=False)
    assert support.e2e_namespace() == "polaris-python-ai-integration"
    assert manager.e2e_namespace() == "polaris-python-ai-integration"

    monkeypatch.setenv("POLARIS_E2E_NAMESPACE", "custom-e2e")
    assert support.e2e_namespace() == "custom-e2e"
    monkeypatch.setenv("POLARIS_E2E_NAMESPACE", " ")
    assert support.e2e_namespace() == "polaris-python-ai-integration"
    monkeypatch.setenv("POLARIS_E2E_NAMESPACE", "default")
    with pytest.raises(ValueError, match="isolated E2E namespace"):
        support.e2e_namespace()
    assert support.e2e_namespace(allow_default=True) == "default"


def test_quiet_child_timeout_records_failure_and_stops_process(example_tree):
    directory = example_tree / "agentscope/skill/published"
    entry = directory / "verify.py"
    entry.write_text("import os, time\nprint(os.getpid(), flush=True)\ntime.sleep(30)\n")
    assert manager.run_process(directory, entry, [], "verify", 0.2) == 124
    (run,) = (directory / ".logs").iterdir()
    result = json.loads((run / "result.json").read_text(encoding="utf-8"))
    assert result["timed_out"] and result["exit_code"] != 0
    assert not psutil.pid_exists(int((run / "console.log").read_text(encoding="utf-8")))


def test_failure_does_not_prevent_remaining_scenarios(example_tree, monkeypatch):
    called = []

    def run(directory, *args):
        called.append(directory.relative_to(example_tree).as_posix())
        return 7 if len(called) == 1 else 0

    monkeypatch.setattr(manager, "run_process", run)
    monkeypatch.setattr(manager, "track_process", lambda *args: None)
    monkeypatch.setattr(sys, "argv", ["manage", "--directory", str(example_tree), "verify"])
    assert manager.main() == 1
    assert called == manager.GROUPS[""]


def test_cleanup_preview_and_removal_preserve_source_and_other_scenario(example_tree):
    selected = example_tree / "agentscope/skill/published"
    other = example_tree / "agentscope/skill/mounted"
    for directory in (selected, other):
        (directory / ".logs").mkdir()
        (directory / ".logs/console.log").write_text("retained", encoding="utf-8")
        (directory / "polaris.yaml").write_text("keep YAML", encoding="utf-8")
    manager.cleanup(selected, SimpleNamespace(force=True, dry_run=True))
    assert (selected / ".logs/console.log").exists()
    manager.cleanup(selected, SimpleNamespace(force=True, dry_run=False))
    assert not (selected / ".logs").exists()
    assert (selected / "polaris.yaml").read_text(encoding="utf-8") == "keep YAML"
    assert (other / ".logs/console.log").read_text(encoding="utf-8") == "retained"


def test_local_cleanup_preserves_remote_ownership_records(example_tree, monkeypatch):
    selected = example_tree / "agentscope/skill/published"
    (selected / ".logs").mkdir()
    (selected / ".logs/console.log").write_text("retained", encoding="utf-8")
    processes = selected / ".runtime/processes"
    processes.mkdir(parents=True)
    (processes / "stale.json").write_text("{}", encoding="utf-8")
    monkeypatch.delenv("POLARIS_CONSOLE_ADDRESS", raising=False)
    record = support.record_owned_service(
        selected, "registry:8091", "polaris-python-ai-integration", "agentscope-agent",
    )
    support.record_owned_service_identity(record, {"id": "service-id"})
    support.record_owned_instance(record, "id-1")

    manager.cleanup(selected, SimpleNamespace(force=True, dry_run=False))

    assert not (selected / ".logs").exists()
    assert not processes.exists()
    assert record.exists()
    assert [item.name for item in manager.owned_service_records(selected)] == [
        "agentscope-agent",
    ]


def test_legacy_cleanup_stays_within_selected_scope(example_tree, monkeypatch):
    monkeypatch.setenv(manager.LEGACY_EXAMPLES_ENV, "1")
    selected = example_tree / "agentscope/skill/published"
    other = example_tree / "agentscope/mcp"
    for directory in (
        selected,
        manager.EXAMPLES / "agentscope/skill/published",
        other,
        manager.EXAMPLES / "agentscope/mcp",
    ):
        (directory / ".logs").mkdir(parents=True)
        (directory / ".logs/console.log").write_text("retained", encoding="utf-8")

    assert manager.legacy_example_directories(selected) == [
        manager.EXAMPLES / "agentscope/skill/published"
    ]
    manager.cleanup(selected, SimpleNamespace(force=True, dry_run=False))
    assert not (selected / ".logs").exists()
    assert not (manager.EXAMPLES / "agentscope/skill/published/.logs").exists()
    assert (other / ".logs/console.log").exists()
    assert (manager.EXAMPLES / "agentscope/mcp/.logs/console.log").exists()


def test_cleanup_cannot_signal_reused_pid(example_tree):
    directory = example_tree / "agentscope/skill/published"
    records = directory / ".runtime/processes"
    records.mkdir(parents=True)
    process = psutil.Process()
    (records / "reused.json").write_text(
        json.dumps(
            {
                "pid": process.pid,
                "created": process.create_time() - 100,
                "command": process.cmdline(),
                "entry": str(directory / "main.py"),
            }
        )
    )
    found, stale = manager.owned_processes(example_tree)
    assert not found and len(stale) == 1


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable symlink regression")
def test_process_identity_allows_executable_symlink_resolution(tmp_path):
    executable = Path(sys.executable).resolve()
    launcher = tmp_path / "python"
    launcher.symlink_to(executable)
    assert manager.same_process_command(
        [str(launcher), "example.py", "--flag"],
        [str(executable), "example.py", "--flag"],
    )
    assert manager.same_process_command(
        ["/opt/framework/Python.app/Contents/MacOS/Python", "example.py", "--flag"],
        [str(launcher), "example.py", "--flag"],
    )
    assert not manager.same_process_command(
        [str(launcher), "example.py", "--flag"],
        [str(executable), "example.py", "--different"],
    )


def test_cleanup_terminates_recorded_retained_process(example_tree):
    directory = example_tree / "agentscope/a2a"
    entry = manager.EXAMPLES / "agentscope/a2a/provider/main.py"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text("", encoding="utf-8")
    options = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        **options,
    )
    try:
        record = support.record_external_process(
            directory,
            psutil.Process(process.pid),
            entry,
        )
        found, stale = manager.owned_processes(directory)
        assert [item[0].pid for item in found] == [process.pid]
        assert not stale

        manager.cleanup(directory, SimpleNamespace(force=True, dry_run=False))
        process.wait(timeout=5)
        assert not record.exists()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def test_cleanup_deletes_recorded_case_skill_with_delete_services(example_tree, monkeypatch):
    from integration.cloud import fixtures as cloud_fixtures

    directory = example_tree / "agentscope/skill/published"
    state_dir = directory / ".runtime" / "skills"
    state_dir.mkdir(parents=True)
    state = state_dir / "skill-state.json"
    state.write_text(
        json.dumps({
            "server": "registry:8091",
            "namespace": "polaris-python-ai-integration",
            "console": "http://registry:8090",
            "fixture_id": "skill-fixture-1",
            "created": {"skill": {"name": "case-skill", "version": "1.0.0"}},
        }),
        encoding="utf-8",
    )
    calls = []

    def cleanup_skill(console, namespace, record, fixture_id):
        calls.append((console.address, namespace, record, fixture_id))
        return []

    monkeypatch.setattr(cloud_fixtures, "cleanup_skill", cleanup_skill)
    manager.cleanup(
        example_tree,
        SimpleNamespace(force=True, dry_run=False, keep_logs=False, delete_services=True),
    )

    assert calls == [
        (
            "http://registry:8090",
            "polaris-python-ai-integration",
            {"name": "case-skill"},
            "skill-fixture-1",
        )
    ]
    assert not state.exists()


def test_verification_tee_preserves_standard_stream_methods():
    output, log = io.StringIO(), io.StringIO()
    tee = support._Tee(output, log)
    assert tee.isatty() == output.isatty()
    tee.write("uvicorn ready")
    tee.flush()
    assert output.getvalue() == log.getvalue() == "uvicorn ready"


@pytest.mark.skipif(os.name == "nt", reason="the runnable example launcher is Bash-only")
def test_example_launcher_preserves_interpreter_paths_with_spaces(tmp_path):
    make = shutil.which("make")
    if make is None or shutil.which("bash") is None:
        pytest.skip("make or bash is unavailable")

    root = tmp_path / "project"
    case = root / "examples" / "demo"
    case.mkdir(parents=True)
    (root / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
    (root / "examples" / "demo.mk").write_text(
        (REPO / "examples" / "demo.mk").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (case / "Makefile").write_text("include ../demo.mk\n", encoding="utf-8")
    (case / "main.py").write_text("import sys\nprint(sys.argv[1:])\n", encoding="utf-8")
    python = tmp_path / "Python Env" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)

    env = dict(os.environ, POLARIS_PYTHON=str(python))
    built = subprocess.run(
        [make, "-C", str(case), "build"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert built.returncode == 0, built.stderr
    executed = subprocess.run(
        [str(case / "bin"), "value with spaces", "plain"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert executed.returncode == 0, executed.stderr
    assert executed.stdout == "['value with spaces', 'plain']\n"


@pytest.mark.parametrize(
    "demo,variable",
    [
        ("mounted", "POLARIS_AGENT_SERVICE"),
        ("mcp", "POLARIS_MCP_SERVICE"),
    ],
)
def test_real_checks_require_scenario_fixtures(demo, variable):
    pytest.importorskip("agentscope.tool")
    pytest.importorskip("a2a.server.routes")
    from integration.scenarios import required_environment

    with patch.dict(os.environ, {}, clear=True):
        with pytest.raises(ValueError, match="POLARIS_SERVER_ADDRESS"):
            required_environment(demo)
        os.environ["POLARIS_SERVER_ADDRESS"] = "registry:8091"
        with pytest.raises(ValueError, match=variable):
            required_environment(demo)
        os.environ[variable] = "fixture"
        assert required_environment(demo)[0] == "registry:8091"


def test_real_checks_accept_registry_without_service_token():
    pytest.importorskip("agentscope.tool")
    pytest.importorskip("a2a.server.routes")
    from integration.scenarios import required_environment

    with patch.dict(
        os.environ,
        {"POLARIS_SERVER_ADDRESS": "registry:8091"},
        clear=True,
    ):
        assert required_environment("a2a") == ("registry:8091", "")
        assert required_environment("skill-console") == ("registry:8091", "")


def test_real_event_endpoint_handles_ipv6_and_sdk_service_token_priority():
    pytest.importorskip("agentscope.tool")
    pytest.importorskip("a2a.server.routes")
    from integration.scenarios import required_environment, scenario_environment

    assert scenario_environment("[::1]:8091")["POLARIS_EVENT_REPORTER_ADDRESS"] == "[::1]:9091"
    with patch.dict(
        os.environ,
        {
            "POLARIS_SERVER_ADDRESS": "registry:8091",
            "POLARIS_SERVICE_TOKEN": "ordinary",
            "POLARIS_E2E_SERVICE_TOKEN": "e2e",
        },
        clear=True,
    ):
        assert required_environment("a2a") == ("registry:8091", "e2e")


@pytest.mark.parametrize(
    "kind",
    [
        "a2a",
        "a2a-streaming",
        "a2a-state-resume",
        "a2a-skill",
        "a2a-dynamic-skill",
        "mcp-agent",
        "agent-service",
    ],
)
def test_real_service_name_uses_compact_microsecond_timestamp(kind):
    pytest.importorskip("agentscope.tool")
    pytest.importorskip("a2a.server.routes")
    from integration.scenarios import service_name

    name = service_name(kind)
    match = re.fullmatch(rf"agentscope-{kind}-(\d{{20}})", name)
    assert match is not None
    datetime.strptime(match.group(1), "%Y%m%d%H%M%S%f")


def test_real_registration_uses_tcp_source_ip_and_only_offline_uses_loopback(monkeypatch):
    pytest.importorskip("agentscope.tool")
    pytest.importorskip("a2a.server.routes")
    from integration import scenarios

    monkeypatch.setattr(scenarios, "get_local_host", lambda address: "10.6.85.49")

    assert scenarios.registration_host("1.14.219.4:8091", None) == "10.6.85.49"
    assert scenarios.registration_host("offline:8091", object()) == "127.0.0.1"


def test_service_skill_mount_update_uses_management_put(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps({"code": 200000, "responses": [{"code": 200000}]}).encode()

    captured = {}

    def urlopen(request, *args, **kwargs):
        captured["url"] = request.full_url
        captured["method"] = request.get_method()
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        captured["body"] = json.loads(request.data.decode("utf-8"))
        return Response()

    monkeypatch.delenv("POLARIS_CONSOLE_ADDRESS", raising=False)
    monkeypatch.setattr(support.urllib.request, "urlopen", urlopen)

    support.update_service_skill_mounts(
        "registry:8091",
        "polaris-python-ai-integration",
        "agentscope-a2a-dynamic-skill",
        [
            {
                "id": "7",
                "name": "polaris-python-ai-integration:self-improvement",
                "description": "fixture",
                "version": "1.0.0",
            }
        ],
        "service-token",
    )

    assert captured["url"] == "http://registry:8090/naming/v1/services"
    assert captured["method"] == "PUT"
    assert captured["headers"]["content-type"] == "application/json"
    assert captured["headers"]["x-polaris-token"] == "service-token"
    assert captured["body"] == [
        {
            "namespace": "polaris-python-ai-integration",
            "name": "agentscope-a2a-dynamic-skill",
            "extended_metadata": [
                {
                    "type": "EXTENDED_METADATA_SKILL",
                    "agent_skill": {
                        "id": "7",
                        "name": "polaris-python-ai-integration:self-improvement",
                        "description": "fixture",
                        "version": "1.0.0",
                    },
                }
            ],
        }
    ]


def test_ensure_ai_agent_service_creates_typed_service(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps({"code": 200000, "responses": [{"code": 200000}]}).encode()

    captured = {}

    def urlopen(request, *args, **kwargs):
        captured["url"] = request.full_url
        captured["method"] = request.get_method()
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        captured["body"] = json.loads(request.data.decode("utf-8"))
        return Response()

    monkeypatch.delenv("POLARIS_CONSOLE_ADDRESS", raising=False)
    monkeypatch.setattr(support.urllib.request, "urlopen", urlopen)

    support.ensure_ai_agent_service(
        "registry:8091",
        "polaris-python-ai-integration",
        "langgraph-skill-published",
        "service-token",
    )

    assert captured["url"] == "http://registry:8090/naming/v1/services"
    assert captured["method"] == "POST"
    assert captured["headers"]["content-type"] == "application/json"
    assert captured["headers"]["x-polaris-token"] == "service-token"
    assert captured["body"] == [
        {
            "namespace": "polaris-python-ai-integration",
            "name": "langgraph-skill-published",
            "service_type": "SERVICE_TYPE_AI_AGENT",
        }
    ]


def owned_record(directory, namespace, service, *, instance_ids=("id-1",),
                 service_id="service-id", registry="registry:8091"):
    record = support.record_owned_service(directory, registry, namespace, service)
    support.record_owned_service_identity(record, {
        "id": service_id, "revision": "revision-1", "ctime": "2026-12-14 00:00:00",
    })
    for instance_id in instance_ids:
        support.record_owned_instance(record, instance_id)
    return record


def test_remote_cleanup_uses_exact_persisted_service_ownership(example_tree, monkeypatch):
    class Response:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps(self.body).encode()

    namespace = "polaris-python-ai-integration"
    monkeypatch.setenv("POLARIS_SERVER_ADDRESS", "registry:8091")
    monkeypatch.delenv("POLARIS_CONSOLE_ADDRESS", raising=False)
    owned_record(example_tree / "agentscope/a2a", namespace, "agentscope-agent")

    def urlopen(request, *args, **kwargs):
        if "/naming/v1/services?" in request.full_url:
            return Response({
                "code": 200000,
                "services": [
                    {"namespace": namespace, "name": "agentscope-agent", "id": "service-id"},
                    {
                        "namespace": namespace,
                        "name": "agentscope-customer-support",
                        "id": "external-service-id",
                    },
                    {"namespace": namespace, "name": "mounted-agent", "id": "mounted-id"},
                    {"namespace": "other", "name": "agentscope-agent", "id": "other-id"},
                ],
            })
        if "/naming/v1/instances?" in request.full_url:
            return Response({
                "code": 200000,
                "instances": [{"id": "id-1", "service": "agentscope-agent"}],
            })
        raise AssertionError(f"Unexpected request: {request.full_url}")

    monkeypatch.setattr(manager.urllib.request, "urlopen", urlopen)

    address, safe, skipped = manager.test_services(example_tree)

    assert address == "http://registry:8090"
    assert [(item.namespace, item.name, item.instance_ids) for item in safe] == [
        (namespace, "agentscope-agent", frozenset({"id-1"})),
    ]
    assert skipped == ()


def test_remote_cleanup_skips_a_service_with_unrecorded_instances(example_tree, monkeypatch):
    class Response:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps(self.body).encode()

    namespace = "polaris-python-ai-integration"
    monkeypatch.setenv("POLARIS_SERVER_ADDRESS", "registry:8091")
    monkeypatch.delenv("POLARIS_CONSOLE_ADDRESS", raising=False)
    owned_record(example_tree / "agentscope/a2a", namespace, "agentscope-agent")

    def urlopen(request, *args, **kwargs):
        if "/naming/v1/services?" in request.full_url:
            return Response({
                "code": 200000,
                "services": [{
                    "namespace": namespace, "name": "agentscope-agent", "id": "service-id",
                }],
            })
        return Response({
            "code": 200000,
            "instances": [
                {"id": "id-1", "service": "agentscope-agent"},
                {"id": "external-id", "service": "agentscope-agent"},
            ],
        })

    monkeypatch.setattr(manager.urllib.request, "urlopen", urlopen)

    _, safe, skipped = manager.test_services(example_tree)

    assert safe == ()
    assert [item[0].name for item in skipped] == ["agentscope-agent"]
    assert "external-id" in skipped[0][1]


def test_remote_service_deletion_deregisters_only_recorded_instances(example_tree, monkeypatch):
    calls = []

    class Response:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps(self.body).encode()

    namespace = "polaris-python-ai-integration"
    monkeypatch.setenv("POLARIS_SERVER_ADDRESS", "registry:8091")
    monkeypatch.delenv("POLARIS_CONSOLE_ADDRESS", raising=False)
    record = owned_record(
        example_tree / "agentscope/a2a", namespace, "agentscope-service",
    )
    owned = manager.owned_service_records(example_tree)[0]
    instance = {
        "id": "id-1",
        "namespace": namespace,
        "service": "agentscope-service",
        "host": "127.0.0.1",
        "port": 8080,
    }

    def urlopen(request, *args, **kwargs):
        if "/naming/v1/services?" in request.full_url:
            return Response({
                "code": 200000,
                "services": [{
                    "namespace": namespace, "name": "agentscope-service", "id": "service-id",
                }],
            })
        if "/naming/v1/instances?" in request.full_url:
            return Response({"code": 200000, "instances": [instance]})
        if request.full_url.endswith("/naming/v1/services/delete"):
            return Response({"code": 200000, "responses": []})
        raise AssertionError(f"Unexpected request: {request.full_url}")

    def deregister(address, instances, token):
        calls.append((address, tuple(instances), token))
        return 2

    monkeypatch.setenv("POLARIS_E2E_SERVICE_TOKEN", "service-token")
    monkeypatch.setattr(manager, "deregister_test_instances", deregister)
    monkeypatch.setattr(manager.urllib.request, "urlopen", urlopen)

    deleted, skipped = manager.delete_test_services("http://registry:8090", (owned,))

    assert [item.name for item in deleted] == ["agentscope-service"]
    assert skipped == ()
    assert calls == [
        (
            "http://registry:8090",
            (instance,),
            "service-token",
        )
    ]
    assert not record.exists()


def test_remote_service_deletion_rechecks_instance_ownership(example_tree, monkeypatch):
    class Response:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps(self.body).encode()

    namespace = "polaris-python-ai-integration"
    monkeypatch.setenv("POLARIS_SERVER_ADDRESS", "registry:8091")
    monkeypatch.delenv("POLARIS_CONSOLE_ADDRESS", raising=False)
    record = owned_record(
        example_tree / "agentscope/a2a", namespace, "agentscope-service",
    )
    owned = manager.owned_service_records(example_tree)[0]

    def urlopen(request, *args, **kwargs):
        if "/naming/v1/services?" in request.full_url:
            return Response({
                "code": 200000,
                "services": [{
                    "namespace": namespace, "name": "agentscope-service", "id": "service-id",
                }],
            })
        if "/naming/v1/instances?" in request.full_url:
            return Response({
                "code": 200000,
                "instances": [
                    {"id": "id-1", "service": "agentscope-service"},
                    {"id": "external-id", "service": "agentscope-service"},
                ],
            })
        raise AssertionError(f"Unexpected request: {request.full_url}")

    monkeypatch.setattr(manager.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(
        manager,
        "deregister_test_instances",
        lambda *args, **kwargs: pytest.fail("must not deregister unrecorded instances"),
    )

    deleted, skipped = manager.delete_test_services("http://registry:8090", (owned,))

    assert deleted == ()
    assert [item[0].name for item in skipped] == ["agentscope-service"]
    assert record.exists()


def test_remote_cleanup_rejects_a_different_registry(example_tree, monkeypatch):
    monkeypatch.delenv("POLARIS_CONSOLE_ADDRESS", raising=False)
    owned_record(
        example_tree / "agentscope/a2a",
        "polaris-python-ai-integration",
        "agentscope-service",
        registry="registry-a:8091",
    )
    monkeypatch.setenv("POLARIS_SERVER_ADDRESS", "registry-b:8091")
    monkeypatch.setattr(
        manager.urllib.request,
        "urlopen",
        lambda *args, **kwargs: pytest.fail("must not query a mismatched registry"),
    )

    _, safe, skipped = manager.test_services(example_tree)

    assert safe == ()
    assert "registry mismatch" in skipped[0][1]


def test_remote_cleanup_rejects_a_recreated_service(example_tree, monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps({
                "code": 200000,
                "services": [{
                    "namespace": "polaris-python-ai-integration",
                    "name": "agentscope-service",
                    "id": "recreated-service-id",
                }],
            }).encode()

    monkeypatch.setenv("POLARIS_SERVER_ADDRESS", "registry:8091")
    monkeypatch.delenv("POLARIS_CONSOLE_ADDRESS", raising=False)
    owned_record(
        example_tree / "agentscope/a2a",
        "polaris-python-ai-integration",
        "agentscope-service",
    )
    monkeypatch.setattr(manager.urllib.request, "urlopen", lambda *args, **kwargs: Response())

    _, safe, skipped = manager.test_services(example_tree)

    assert safe == ()
    assert skipped[0][1] == "service creation id changed"


def test_capture_owned_service_identity_uses_the_paired_console(example_tree, monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps({
                "code": 200000,
                "services": [{
                    "namespace": "polaris-python-ai-integration",
                    "name": "agentscope-service",
                    "id": "service-id",
                    "revision": "revision-1",
                    "ctime": "2026-12-14 00:00:00",
                }],
            }).encode()

    monkeypatch.delenv("POLARIS_CONSOLE_ADDRESS", raising=False)
    record = support.record_owned_service(
        example_tree / "agentscope/a2a",
        "registry:8091",
        "polaris-python-ai-integration",
        "agentscope-service",
    )
    requests = []

    def open_request(request, *args, **kwargs):
        del args, kwargs
        requests.append(request.full_url)
        return Response()

    monkeypatch.setattr(support.urllib.request, "urlopen", open_request)

    support.capture_owned_service_identity(record)

    data = json.loads(record.read_text(encoding="utf-8"))
    assert data["service_id"] == "service-id"
    assert data["service_revision"] == "revision-1"
    assert requests == [
        "http://registry:8090/naming/v1/services?"
        "namespace=polaris-python-ai-integration&name=agentscope-service"
    ]


def test_retained_provider_passes_token_only_through_child_environment(tmp_path, monkeypatch):
    pytest.importorskip("agentscope.tool")
    pytest.importorskip("a2a.server.routes")
    from integration import scenarios

    run_dir = tmp_path / "run"
    work_dir = run_dir / "work"
    work_dir.mkdir(parents=True)
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    monkeypatch.setenv("POLARIS_DEMO_RUN_DIR", str(run_dir))
    monkeypatch.setenv("POLARIS_DEMO_DIRECTORY", str(case_dir))
    monkeypatch.setenv("POLARIS_SERVICE_TOKEN", "ordinary-token")
    captured = {}

    class ChildProcess:
        pid = 4321

        def poll(self):
            return None

        def terminate(self):
            return None

        def wait(self, timeout=None):
            return 0

        def kill(self):
            return None

    class RecordedProcess:
        pid = 4321

        def create_time(self):
            return 1.0

        def cmdline(self):
            return captured["command"]

    def popen(command, **kwargs):
        captured["command"] = command
        captured["env"] = kwargs["env"]
        return ChildProcess()

    monkeypatch.setattr(scenarios.subprocess, "Popen", popen)
    monkeypatch.setattr(scenarios.psutil, "Process", lambda pid: RecordedProcess())

    _, record, _ = scenarios.start_retained_provider(
        ["--service", "agentscope-a2a"], service_token="e2e-secret",
    )

    assert "--service-token" not in captured["command"]
    assert "e2e-secret" not in captured["command"]
    assert captured["env"]["POLARIS_SERVICE_TOKEN"] == "e2e-secret"
    assert "e2e-secret" not in record.read_text(encoding="utf-8")


@pytest.mark.parametrize("name", sorted(set(manager.VERIFIERS) | set(manager.GROUPS)))
def test_every_scenario_has_run_and_verification_documentation(name):
    example_dir = REPO / "examples" / name
    integration_dir = REPO / "integration" / "cases" / name
    if name in manager.INTEGRATION_ONLY_VERIFIERS:
        assert not example_dir.exists()
    else:
        assert (example_dir / "README.md").is_file()
        assert (example_dir / "README-zh.md").is_file()
        assert (example_dir / "Makefile").is_file()
        assert not (example_dir / "test.md").exists()
    test_doc = REPO / "integration" / "test.md" if not name else integration_dir / "test.md"
    text = test_doc.read_text(encoding="utf-8")
    for expected in ("verify_e2e.sh", "console.log", "result.json", "verification.log"):
        assert expected in text


def test_examples_do_not_own_integration_harness():
    assert not (REPO / "examples" / "_internal" / "_manage.py").exists()
    assert not (REPO / "examples" / "_internal" / "_verify.py").exists()
    assert not (REPO / "examples" / "_internal" / "_stub.py").exists()
    for script in ("verify.sh", "verify_e2e.sh", "logs.sh", "cleanup.sh"):
        assert not (REPO / "examples" / script).exists()
    assert (REPO / "integration" / "runner.py").is_file()
    assert (REPO / "integration" / "scenarios.py").is_file()
    assert (REPO / "integration" / "stub.py").is_file()
