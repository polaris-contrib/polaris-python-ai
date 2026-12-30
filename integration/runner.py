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

"""Run, inspect and clean AI SDK integration cases."""

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import psutil

sys.path[:0] = [
    str(Path(__file__).resolve().parents[1] / "src"),
    str(Path(__file__).resolve().parents[1]),
]
from integration.case_registry import DEFAULT_E2E_CASES  # noqa: E402
from integration.support import (  # noqa: E402,F401
    e2e_namespace,
    new_run_directory,
    registry_identity,
    track_process,
)

REPO = Path(__file__).resolve().parents[1]
INTEGRATION = Path(__file__).resolve().parent
EXAMPLES = REPO / "examples"
CASES_ROOT = INTEGRATION / "cases"
CASES_SCRIPT = INTEGRATION / "scenarios.py"
TERMINATE_GRACE_SECONDS = 10
LEGACY_EXAMPLES_ENV = "POLARIS_INTEGRATION_LEGACY_EXAMPLES"
VERIFIERS = {
    "agentscope/a2a": ["--demo", "a2a"],
    "agentscope/a2a/provider": ["--demo", "a2a"],
    "agentscope/a2a/consumer": ["--demo", "a2a"],
    "agentscope/a2a/skill": ["--demo", "skill-a2a"],
    "agentscope/a2a/dynamic_skill": ["--demo", "dynamic-skill-a2a"],
    "agentscope/a2a/streaming_provider": ["--demo", "streaming-provider"],
    "agentscope/a2a/console_consumer": ["--demo", "streaming-provider"],
    "agentscope/a2a/state_resume": ["--demo", "state-resume"],
    "agentscope/a2a-auto-discovery": ["--demo", "auto-discovery"],
    "agentscope/skill/published": ["--demo", "published"],
    "agentscope/skill/mounted": ["--demo", "mounted"],
    "agentscope/skill/console_agent": ["--demo", "skill-console"],
    "agentscope/mcp": ["--demo", "mcp"],
    "agentscope/mcp/agent": ["--demo", "mcp-agent"],
    "agentscope/runtime": ["--demo", "runtime"],
    "agentscope/runtime/multi_agent": ["--demo", "runtime-multi"],
    "agentscope/agent_service": ["--demo", "agent-service"],
    "langgraph/a2a": ["--demo", "langgraph-a2a"],
    "langgraph/a2a/provider": ["--demo", "langgraph-a2a"],
    "langgraph/a2a/consumer": ["--demo", "langgraph-a2a"],
    "langgraph/a2a-auto-discovery": ["--demo", "langgraph-auto-discovery"],
    "langgraph/remote_graph": ["--demo", "langgraph-remote-graph"],
    "langgraph/mcp": ["--demo", "langgraph-mcp"],
    "langgraph/mcp/agent": ["--demo", "langgraph-mcp-agent"],
    "langgraph/skill/published": ["--demo", "langgraph-published"],
    "langgraph/skill/mounted": ["--demo", "langgraph-mounted"],
    "langgraph/skill/console_agent": ["--demo", "langgraph-skill-console"],
    "langgraph/a2a/dynamic_skill": ["--demo", "langgraph-dynamic-skill-a2a"],
    "langgraph/a2a/agentcard": ["--demo", "langgraph-agentcard"],
}
INTEGRATION_ONLY_VERIFIERS = {
    "agentscope/a2a/dynamic_skill",
    "langgraph/a2a/dynamic_skill",
    "langgraph/a2a/agentcard",
}
GROUPS = {
    "": list(DEFAULT_E2E_CASES),
    "agentscope": [
        case for case in DEFAULT_E2E_CASES if case.startswith("agentscope/")
    ],
    "agentscope/a2a": [
        "agentscope/a2a",
        "agentscope/a2a/provider",
        "agentscope/a2a/consumer",
        "agentscope/a2a/skill",
        "agentscope/a2a/dynamic_skill",
        "agentscope/a2a/streaming_provider",
        "agentscope/a2a/console_consumer",
        "agentscope/a2a/state_resume",
    ],
    "agentscope/mcp": ["agentscope/mcp", "agentscope/mcp/agent"],
    "agentscope/runtime": ["agentscope/runtime", "agentscope/runtime/multi_agent"],
    "agentscope/skill": [
        "agentscope/skill/published",
        "agentscope/skill/mounted",
        "agentscope/skill/console_agent",
    ],
    "langgraph": [
        case for case in DEFAULT_E2E_CASES if case.startswith("langgraph/")
    ],
    "langgraph/a2a": [
        "langgraph/a2a", "langgraph/a2a/provider", "langgraph/a2a/consumer",
        "langgraph/a2a/dynamic_skill", "langgraph/a2a/agentcard",
    ],
    "langgraph/mcp": ["langgraph/mcp", "langgraph/mcp/agent"],
    "langgraph/skill": [
        "langgraph/skill/published", "langgraph/skill/mounted", "langgraph/skill/console_agent",
    ],
}
REAL_VERIFIERS = {name: [*arguments, "--real"] for name, arguments in VERIFIERS.items()}
REAL_GROUPS = GROUPS


@dataclass(frozen=True)
class OwnedService:
    """One exact remote service recorded by a verification run."""

    registry: str
    console: str
    namespace: str
    name: str
    service_id: str
    instance_ids: frozenset[str]
    records: tuple[Path, ...]


def contained(path, root):
    return path.is_relative_to(root)


def same_process_command(recorded, actual):
    """Compare argv while allowing Python launcher symlinks to resolve differently."""
    recorded = list(recorded)
    actual = list(actual)
    if recorded == actual:
        return True
    if len(recorded) < 2 or recorded[1:] != actual[1:]:
        return False
    # macOS framework Python may re-exec as ``.../Python.app/.../Python``;
    # PID creation time and the complete argument vector remain the identity.
    return (
        Path(recorded[0]).name.lower().startswith("python")
        and Path(actual[0]).name.lower().startswith("python")
    )


def directories(scope):
    return [
        CASES_ROOT / name
        for name in sorted(set(VERIFIERS) | set(GROUPS))
        if contained(CASES_ROOT / name, scope)
    ]


def include_legacy_examples():
    return os.getenv(LEGACY_EXAMPLES_ENV, "").lower() in ("1", "true", "yes", "on")


def legacy_example_directories(scope):
    return [
        EXAMPLES / name
        for name in sorted(set(VERIFIERS) | set(GROUPS))
        if contained(CASES_ROOT / name, scope)
    ]


def owned_service_records(scope):
    """Read exact service ownership persisted by real verification runs."""
    found = {}
    scan_directories = directories(scope)
    if include_legacy_examples():
        scan_directories += legacy_example_directories(scope)
    for directory in scan_directories:
        records = directory / ".runtime" / "resources"
        if (
            records.is_symlink()
            or not records.exists()
            or not contained(records.resolve(), directory.resolve())
        ):
            continue
        for record in records.glob("*.json"):
            try:
                data = json.loads(record.read_text(encoding="utf-8"))
                registry = data.get("registry", "")
                console = data.get("console", "")
                namespace = data["namespace"]
                service = data["service"]
                service_id = data.get("service_id", "")
                instance_ids = data.get("instance_ids", [])
                if (
                    not isinstance(registry, str)
                    or not isinstance(console, str)
                    or not isinstance(namespace, str) or not namespace
                    or not isinstance(service, str) or not service
                    or not isinstance(service_id, str)
                    or not isinstance(instance_ids, list)
                ):
                    continue
                owned_ids = {
                    item for item in instance_ids
                    if isinstance(item, str) and item
                }
            except (OSError, ValueError, KeyError, TypeError):
                continue
            key = (registry, console, namespace, service, service_id)
            current = found.setdefault(key, {"instance_ids": set(), "records": []})
            current["instance_ids"].update(owned_ids)
            current["records"].append(record)
    return [
        OwnedService(
            registry=registry,
            console=console,
            namespace=namespace,
            name=service,
            service_id=service_id,
            instance_ids=frozenset(value["instance_ids"]),
            records=tuple(sorted(set(value["records"]))),
        )
        for (registry, console, namespace, service, service_id), value in sorted(found.items())
    ]


def verification_targets(name, only, groups=None):
    groups = GROUPS if groups is None else groups
    available = groups.get(name, [name])
    if not only:
        return available
    selected = []
    for item in only.split(","):
        candidate = f"{name}/{item}" if name else item
        matches = [
            value
            for value in available
            if value == item or value == candidate or value.startswith(candidate + "/")
        ]
        if not matches and candidate in VERIFIERS:
            if any(candidate.startswith(value + "/") for value in available):
                matches = [candidate]
        if not matches:
            raise ValueError(f"Unknown demo {item!r}; choose from {', '.join(available)}")
        selected.extend(matches)
    return list(dict.fromkeys(selected))


def validate_retain_targets(targets):
    """Allow retaining every expanded target in a case selection."""
    if not targets:
        raise ValueError("--retain requires at least one E2E case")


def run_process(directory, entry, arguments, action, timeout, retain=False):
    if retain:
        return _run_retained_process(directory, entry, arguments, action, timeout)
    run = new_run_directory(directory, action)
    work = run / "work"
    work.mkdir()
    env = os.environ.copy()
    env.update(
        POLARIS_DEMO_RUN_DIR=str(run),
        POLARIS_DEMO_DIRECTORY=str(directory),
        PYTHONUNBUFFERED="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    env.pop("POLARIS_E2E_RETAIN", None)
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(REPO / "src"), str(REPO), env.get("PYTHONPATH", "")])
    )
    print(f"{action.upper()} {directory.relative_to(CASES_ROOT) or '.'}", flush=True)
    print(f"Run: {run}", flush=True)
    print(f"Logs: {run / 'polaris' / 'log'}", flush=True)
    print(f"AI logs: {run / 'polaris' / 'log' / 'ai'}", flush=True)
    print(f"Backups: {run / 'polaris' / 'backup'}", flush=True)
    command = [sys.executable, str(entry), *arguments]
    process_options = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    process = subprocess.Popen(
        command,
        cwd=work,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        **process_options,
    )
    timed_out = False
    interrupted = None
    finished = threading.Event()
    escalation = None

    def stop_tree(force=False):
        if os.name == "nt":
            try:
                root = psutil.Process(process.pid)
                try:
                    targets = root.children(recursive=True) + [root]
                except (psutil.AccessDenied, psutil.NoSuchProcess):
                    targets = [root]
                for target in targets:
                    try:
                        target.kill() if force else target.terminate()
                    except (psutil.AccessDenied, psutil.NoSuchProcess):
                        pass
            except psutil.NoSuchProcess:
                pass
            return
        try:
            os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)
        except ProcessLookupError:
            pass

    def force_stop():
        if not finished.is_set():
            stop_tree(force=True)

    def terminate_group():
        nonlocal escalation
        stop_tree()
        if escalation is None:
            escalation = threading.Timer(TERMINATE_GRACE_SECONDS, force_stop)
            escalation.daemon = True
            escalation.start()

    def interrupt(signum, frame):
        nonlocal interrupted
        interrupted = signum
        terminate_group()

    old_handlers = {
        value: signal.signal(value, interrupt) for value in (signal.SIGINT, signal.SIGTERM)
    }

    # A timer can interrupt a blocked stdout read as well as a quiet child.
    def expire():
        nonlocal timed_out
        if not finished.is_set():
            timed_out = True
            terminate_group()

    timer = threading.Timer(timeout, expire) if timeout else None
    if timer:
        timer.start()
    try:
        with (run / "console.log").open("w", encoding="utf-8") as logfile:
            for line in process.stdout:
                logfile.write(line)
                logfile.flush()
                print(line, end="", flush=True)
        code = process.wait()
    finally:
        finished.set()
        if timer:
            timer.cancel()
        if escalation:
            escalation.cancel()
        if process.poll() is None:
            stop_tree()
            try:
                process.wait(timeout=TERMINATE_GRACE_SECONDS)
            except subprocess.TimeoutExpired:
                stop_tree(force=True)
                process.wait()
        process.stdout.close()
        for value, handler in old_handlers.items():
            signal.signal(value, handler)
    result = {
        "entry": str(entry.relative_to(REPO)),
        "exit_code": code,
        "timed_out": timed_out,
        "interrupted": interrupted,
        "action": action,
    }
    (run / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(
        f"{'PASS' if code == 0 and not timed_out and not interrupted else 'FAIL'} {directory.relative_to(CASES_ROOT)}",
        flush=True,
    )
    return 128 + interrupted if interrupted else 124 if timed_out else code


def _run_retained_process(directory, entry, arguments, action, timeout):
    """Start one verifier and detach it after it reports a retained process."""
    run = new_run_directory(directory, action)
    work = run / "work"
    work.mkdir()
    ready_path = run / "retained.ready.json"
    env = os.environ.copy()
    env.update(
        POLARIS_DEMO_RUN_DIR=str(run),
        POLARIS_DEMO_DIRECTORY=str(directory),
        POLARIS_E2E_RETAIN="1",
        POLARIS_E2E_RETAIN_READY_FILE=str(ready_path),
        PYTHONUNBUFFERED="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(REPO / "src"), str(REPO), env.get("PYTHONPATH", "")])
    )
    print(f"{action.upper()} {directory.relative_to(CASES_ROOT) or '.'}", flush=True)
    print(f"Run: {run}", flush=True)
    print(f"Logs: {run / 'polaris' / 'log'}", flush=True)
    print(f"AI logs: {run / 'polaris' / 'log' / 'ai'}", flush=True)
    print(f"Backups: {run / 'polaris' / 'backup'}", flush=True)
    command = [sys.executable, str(entry), *arguments]
    process_options = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    log_path = run / "console.log"
    logfile = log_path.open("w", encoding="utf-8")
    process = subprocess.Popen(
        command,
        cwd=work,
        env=env,
        stdout=logfile,
        stderr=subprocess.STDOUT,
        text=True,
        **process_options,
    )
    timed_out = False
    interrupted = None
    code = None
    retained = False
    retained_pid = process.pid

    def stop_tree(force=False):
        if os.name == "nt":
            try:
                root = psutil.Process(process.pid)
                try:
                    targets = root.children(recursive=True) + [root]
                except (psutil.AccessDenied, psutil.NoSuchProcess):
                    targets = [root]
                for target in targets:
                    try:
                        target.kill() if force else target.terminate()
                    except (psutil.AccessDenied, psutil.NoSuchProcess):
                        pass
            except psutil.NoSuchProcess:
                pass
            return
        try:
            os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)
        except ProcessLookupError:
            pass

    def interrupt(signum, _frame):
        nonlocal interrupted
        interrupted = signum
        stop_tree()

    old_handlers = {
        value: signal.signal(value, interrupt) for value in (signal.SIGINT, signal.SIGTERM)
    }
    deadline = time.monotonic() + timeout
    try:
        while True:
            if ready_path.is_file():
                try:
                    payload = json.loads(ready_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    payload = None
                if isinstance(payload, dict) and process.poll() is None:
                    reported_pid = payload.get("pid")
                    if isinstance(reported_pid, int) and reported_pid > 0:
                        retained_pid = reported_pid
                    retained = True
                    code = 0
                    break
            code = process.poll()
            if code is not None:
                break
            if interrupted is not None:
                break
            if time.monotonic() >= deadline:
                timed_out = True
                stop_tree()
                break
            time.sleep(0.05)
    finally:
        for value, handler in old_handlers.items():
            signal.signal(value, handler)
        logfile.close()
        if not retained and process.poll() is None:
            stop_tree()
            try:
                process.wait(timeout=TERMINATE_GRACE_SECONDS)
            except subprocess.TimeoutExpired:
                stop_tree(force=True)
                process.wait()
    if code is None:
        code = process.wait()
    if interrupted is not None:
        code = 128 + interrupted
    elif timed_out:
        code = 124
    result = {
        "entry": str(entry.relative_to(REPO)),
        "exit_code": code,
        "timed_out": timed_out,
        "interrupted": interrupted,
        "action": action,
        "retained": retained,
    }
    if retained:
        result["pid"] = retained_pid
    (run / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    suffix = f" (retained pid {retained_pid})" if retained else ""
    print(
        f"{'PASS' if code == 0 and not timed_out and not interrupted else 'FAIL'} {directory.relative_to(CASES_ROOT)}{suffix}",
        flush=True,
    )
    return code


def log_files(scope):
    files = []
    scan_directories = directories(scope)
    if include_legacy_examples():
        scan_directories += legacy_example_directories(scope)
    for directory in scan_directories:
        root = directory / ".logs"
        if root.is_symlink() or not root.exists():
            continue
        files.extend(
            path
            for path in root.rglob("*")
            if path.is_file()
            and contained(path.resolve(), root.resolve())
            and (".log" in path.name or path.name == "result.json")
        )
    return sorted(set(files))


def console_address():
    configured = os.getenv("POLARIS_CONSOLE_ADDRESS")
    if configured:
        return configured.rstrip("/")
    registry = (
        (os.getenv("POLARIS_SERVER_ADDRESS") or os.getenv("POLARIS_SERVER_ADDRESSES", ""))
        .split(",", 1)[0]
        .strip()
    )
    if not registry:
        raise ValueError(
            "POLARIS_CONSOLE_ADDRESS or POLARIS_SERVER_ADDRESS is required to delete services"
        )
    host = registry.rsplit(":", 1)[0] if ":" in registry else registry
    return f"http://{host}:8090"


def service_token():
    return os.getenv("POLARIS_E2E_SERVICE_TOKEN") or os.getenv("POLARIS_SERVICE_TOKEN", "")


def current_registry_address(address):
    configured = registry_identity()
    if configured:
        return configured
    parsed = urllib.parse.urlparse(address)
    host = f"[{parsed.hostname}]" if ":" in (parsed.hostname or "") else parsed.hostname
    return f"{host}:8091"


def remote_service_names(address, namespace, token=""):
    """Return visible service names and their stable creation identities."""
    url = f"{address}/naming/v1/services?namespace={urllib.parse.quote(namespace)}"
    request = urllib.request.Request(url, headers={"X-Polaris-Token": token} if token else {})
    with urllib.request.urlopen(request, timeout=10) as response:
        body = json.loads(response.read().decode("utf-8"))
    if body.get("code") != 200000:
        raise RuntimeError(f"Polaris service query failed: {body}")
    return {
        item["name"]: {
            "id": str(item.get("id", "") or ""),
            "revision": str(item.get("revision", "") or ""),
            "ctime": str(item.get("ctime", "") or ""),
        }
        for item in body.get("services", [])
        if item.get("namespace") == namespace and isinstance(item.get("name"), str)
    }


def query_service_instances(address, namespace, name, token=""):
    request = urllib.request.Request(
        f"{address}/naming/v1/instances?namespace={urllib.parse.quote(namespace)}"
        f"&service={urllib.parse.quote(name)}",
        headers={"X-Polaris-Token": token} if token else {},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        body = json.loads(response.read().decode("utf-8"))
    if body.get("code") != 200000:
        raise RuntimeError(f"Polaris instance query failed for {name}: {body}")
    return list(body.get("instances") or [])


def _unowned_instances(service, instances):
    return sorted({
        instance.get("id", "")
        for instance in instances
        if instance.get("id", "") not in service.instance_ids
    })


def _ownership_error(service, address, registry):
    if not service.registry or not service.console or not service.service_id:
        return "ownership record is missing registry or service creation identity"
    if service.registry != registry:
        return f"registry mismatch: recorded {service.registry}, current {registry}"
    if service.console != address:
        return f"management endpoint mismatch: recorded {service.console}, current {address}"
    return None


def _verified_service(service, address, registry, token):
    error = _ownership_error(service, address, registry)
    if error is not None:
        return None, error
    identity = remote_service_names(address, service.namespace, token).get(service.name)
    if identity is None:
        return None, "service no longer exists"
    if identity["id"] != service.service_id:
        return None, "service creation id changed"
    instances = query_service_instances(address, service.namespace, service.name, token)
    unknown = _unowned_instances(service, instances)
    if unknown:
        return None, f"unrecorded instances: {', '.join(unknown)}"
    return instances, None


def test_services(scope=CASES_ROOT):
    """Return only remotely existing services proven to belong to this checkout."""
    owned = owned_service_records(scope)
    if not owned:
        return None, (), ()
    address = console_address()
    registry = current_registry_address(address)
    token = service_token()
    safe = []
    skipped = []
    for service in owned:
        _, error = _verified_service(service, address, registry, token)
        if error is not None:
            skipped.append((service, error))
            continue
        safe.append(service)
    return address, tuple(safe), tuple(skipped)


def delete_test_services(address, services):
    """Delete recorded services after rechecking their current instance ownership."""
    registry = current_registry_address(address)
    token = service_token()
    deleted = []
    skipped = []
    for service in services:
        instances, error = _verified_service(service, address, registry, token)
        if error is not None:
            skipped.append((service, error))
            continue
        deregister_test_instances(address, instances, token)
        request = urllib.request.Request(
            f"{address}/naming/v1/services/delete",
            data=json.dumps([
                {"namespace": service.namespace, "name": service.name},
            ]).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Polaris-Token": token},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            body = json.loads(response.read().decode("utf-8"))
        if body.get("code") != 200000:
            raise RuntimeError(f"Polaris service deletion failed: {body}")
        failures = [item for item in body.get("responses", []) if item.get("code") != 200000]
        if failures:
            raise RuntimeError(f"Polaris service deletion partially failed: {failures}")
        for record in service.records:
            record.unlink(missing_ok=True)
        deleted.append(service)
    return tuple(deleted), tuple(skipped)


def deregister_test_instances(address, instances, token=""):
    """Remove stale instances so their owned service records can be deleted."""
    from polaris.api.config import init_context_by_config
    from polaris.api.log import LogOptions
    from polaris.api.provider import ProviderAPI
    from polaris.pkg.config.api import Configuration
    from polaris.pkg.model.server import InstanceDeRegisterRequest

    if not instances:
        return 0

    config = Configuration()
    config.set_default()
    registry = (
        (os.getenv("POLARIS_SERVER_ADDRESS") or os.getenv("POLARIS_SERVER_ADDRESSES", ""))
        .split(",", 1)[0]
        .strip()
    )
    if not registry:
        parsed = urllib.parse.urlparse(address)
        host = f"[{parsed.hostname}]" if ":" in (parsed.hostname or "") else parsed.hostname
        registry = f"{host}:8091"
    config.get_global().get_server_connector().addresses = [registry]
    config.get_global().get_admin().port = 0
    config.get_global().get_stat_reporter().enable = False
    config.get_global().get_event_reporter().enable = False
    with tempfile.TemporaryDirectory(prefix="polaris-ai-cleanup-") as directory:
        context = init_context_by_config(
            config,
            log_options=LogOptions(log_dir=directory),
        )
        try:
            provider = ProviderAPI(context)
            for instance in instances:
                provider.deregister_instance(
                    InstanceDeRegisterRequest(
                        service=instance["service"],
                        service_token=instance.get("service_token", ""),
                        namespace=instance["namespace"],
                        host=instance["host"],
                        port=instance["port"],
                        instance_id=instance["id"],
                    )
                )
        finally:
            context.destroy()
    return len(instances)


def show_logs(scope, args):
    files = log_files(scope)
    if args.latest:
        roots = {}
        for path in files:
            base = CASES_ROOT if contained(path, CASES_ROOT) else EXAMPLES
            parts = path.relative_to(base).parts
            index = parts.index(".logs")
            key = parts[:index]
            run = base.joinpath(*parts[: index + 2])
            if key not in roots or run.stat().st_mtime > roots[key].stat().st_mtime:
                roots[key] = run
        files = [path for path in files if any(contained(path, root) for root in roots.values())]
    if args.category:
        files = [
            path
            for path in files
            if args.category in path.parts[path.parts.index(".logs") + 1 : -1]
        ]
    if not files:
        print("No logs found.")
        return 0
    if args.follow:
        print("Following logs; Ctrl+C stops viewing.", flush=True)
        return subprocess.call(["tail", "-n", str(args.tail or 50), "-f", *map(str, files)])
    for path in files:
        print(f"{path} ({path.stat().st_size} bytes)")
        if args.tail:
            from collections import deque

            with path.open(encoding="utf-8", errors="replace") as stream:
                print("".join(deque(stream, maxlen=args.tail)), end="")
    return 0


def owned_processes(scope):
    found, stale = {}, []
    scan_directories = directories(scope)
    if include_legacy_examples():
        scan_directories += legacy_example_directories(scope)
    for directory in scan_directories:
        records = directory / ".runtime" / "processes"
        if (
            records.is_symlink()
            or not records.exists()
            or not contained(records.resolve(), directory.resolve())
        ):
            continue
        for record in records.glob("*.json"):
            try:
                data = json.loads(record.read_text(encoding="utf-8"))
                process = psutil.Process(data["pid"])
                entry = Path(data["entry"])
                if (
                    process.pid in (os.getpid(), os.getppid())
                    or not (contained(entry, EXAMPLES) or contained(entry, INTEGRATION))
                    or abs(process.create_time() - data["created"]) > 0.01
                    or not same_process_command(process.cmdline(), data["command"])
                ):
                    stale.append(record)
                    continue
                found[process.pid] = (process, record)
            except (OSError, ValueError, KeyError, TypeError, psutil.Error):
                stale.append(record)
    return list(found.values()), stale


def owned_skill_states(scope):
    """Return recorded case Skill fixtures that passed local record validation."""
    found = []
    for directory in directories(scope):
        root = directory / ".runtime" / "skills"
        if (
            root.is_symlink()
            or not root.exists()
            or not contained(root.resolve(), directory.resolve())
        ):
            continue
        for path in sorted(root.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                created = data.get("created")
                skill = created.get("skill") if isinstance(created, dict) else None
                namespace = data.get("namespace")
                fixture_id = data.get("fixture_id")
                name = skill.get("name") if isinstance(skill, dict) else None
                if (
                    not isinstance(namespace, str)
                    or not namespace
                    or not isinstance(fixture_id, str)
                    or not fixture_id
                    or not isinstance(name, str)
                    or not name
                ):
                    continue
                found.append({
                    "path": path,
                    "namespace": namespace,
                    "name": name,
                    "version": str(skill.get("version", "") or ""),
                    "fixture_id": fixture_id,
                    "console": data.get("console", ""),
                })
            except (OSError, ValueError, TypeError):
                continue
    return found


def cleanup(scope, args):
    processes, _ = owned_processes(scope)
    keep_logs = getattr(args, "keep_logs", False)
    delete_services = getattr(args, "delete_services", False)
    services = test_services(scope) if delete_services else None
    skills = owned_skill_states(scope) if delete_services else []
    directories_to_clean = directories(scope)
    if include_legacy_examples():
        directories_to_clean += legacy_example_directories(scope)
    targets = [
        directory / relative
        for directory in directories_to_clean
        for relative in (".logs", ".runtime/processes")
        if (directory / relative).exists() or (directory / relative).is_symlink()
    ]
    if keep_logs:
        targets = []
    for process, record in processes:
        owner = record.parent.parent.parent
        base = CASES_ROOT if contained(owner, CASES_ROOT) else EXAMPLES
        print(f"Process: {process.pid} ({owner.relative_to(base)})")
    for path in targets:
        print(f"Directory: {path}")
    safe_services = ()
    skipped_services = ()
    if services is not None:
        address, safe_services, skipped_services = services
        for service in safe_services:
            print(f"Service: {address} {service.namespace}/{service.name}")
        for service, reason in skipped_services:
            print(f"Skipped service: {service.namespace}/{service.name} ({reason})")
    for skill in skills:
        print(
            f"Skill: {skill['namespace']}/{skill['name']}"
            + (f"@{skill['version']}" if skill["version"] else ""),
        )
    if args.dry_run:
        print("Dry run; nothing changed.")
        return 0
    if not targets and not processes and not safe_services and not skills:
        print("Nothing to clean.")
        return 0
    if not args.force:
        try:
            prompt = (
                "Stop these demo processes, delete listed services, and keep logs?"
                if keep_logs and delete_services
                else "Stop these demo processes and delete listed services?"
                if delete_services
                else "Stop these demo processes and keep logs?"
                if keep_logs
                else "Stop these demo processes and remove logs and process records?"
            )
            response = input(prompt + " [y/N] ")
        except EOFError:
            response = ""
        if response.lower() not in ("y", "yes"):
            print("Cleanup cancelled. Use --force for noninteractive cleanup.")
            return 0
    children = []
    for process, record in processes:
        try:
            try:
                children.extend(process.children(recursive=True))
            except (psutil.AccessDenied, PermissionError):
                # PID records still allow direct cleanup in a restricted shell.
                pass
            process.terminate()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs([process for process, _ in processes], timeout=10)
    for process in alive + children:
        try:
            process.terminate()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(alive + children, timeout=2)
    for process in alive:
        try:
            process.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(alive, timeout=2)
    for _, record in processes:
        record.unlink(missing_ok=True)
    if services is not None and safe_services:
        address = services[0]
        deleted, changed = delete_test_services(address, safe_services)
        for service in deleted:
            print(f"Deleted service: {service.namespace}/{service.name}")
        for service, reason in changed:
            print(f"Skipped service: {service.namespace}/{service.name} ({reason})")
    if skills:
        from integration.cloud import fixtures as cloud_fixtures

        for skill in skills:
            try:
                console = cloud_fixtures.ConsoleClient(skill["console"], timeout=20)
                errors = cloud_fixtures.cleanup_skill(
                    console,
                    skill["namespace"],
                    {"name": skill["name"]},
                    skill["fixture_id"],
                )
            except Exception as error:  # noqa: BLE001 - report and keep the record
                errors = [str(error)]
            if errors:
                print(
                    f"Skipped Skill: {skill['namespace']}/{skill['name']} "
                    f"({'; '.join(errors)})",
                )
                continue
            skill["path"].unlink(missing_ok=True)
            print(f"Deleted Skill: {skill['namespace']}/{skill['name']}")
    if keep_logs:
        print("Kept logs.")
        return 0
    for path in targets:
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)
        print(f"Removed: {path}")
    for directory in directories_to_clean:
        for relative in (".runtime/resources", ".runtime/skills", ".runtime"):
            path = directory / relative
            try:
                path.rmdir()
            except OSError:
                continue
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    commands = parser.add_subparsers(dest="action", required=True)
    verify = commands.add_parser("verify", help="run offline verification; no external registry")
    verify.add_argument("--only", help="comma-separated child demos (group directories)")
    verify.add_argument("--timeout", type=float, default=180, help="seconds per demo; default 180")
    verify_e2e = commands.add_parser(
        "verify-e2e", help="run verification against a real Polaris service"
    )
    verify_e2e.add_argument("--only", help="comma-separated child demos (group directories)")
    verify_e2e.add_argument(
        "--timeout", type=float, default=300, help="seconds per demo; default 300"
    )
    verify_e2e.add_argument(
        "--retain",
        action="store_true",
        help="keep provider or server processes for every selected case until cleanup",
    )
    logs = commands.add_parser("logs", help="list retained console and SDK logs")
    logs.add_argument("--tail", type=int, default=0, help="show the last N lines of each file")
    logs.add_argument("--follow", "-f", action="store_true")
    logs.add_argument("--latest", action="store_true")
    logs.add_argument(
        "--category", help="filter by SDK category, e.g. base/network/cache/circuitbreaker"
    )
    clean = commands.add_parser(
        "cleanup", help="stop owned demo processes and delete logs/runtime files"
    )
    clean.add_argument("--force", "-f", action="store_true")
    clean.add_argument("--dry-run", action="store_true")
    clean.add_argument(
        "--keep-logs",
        "--processes-only",
        dest="keep_logs",
        action="store_true",
        help="stop owned demo processes and keep logs",
    )
    clean.add_argument(
        "--delete-services",
        "--remote",
        dest="delete_services",
        action="store_true",
        help="delete only services with verified registry and creation identity",
    )
    args = parser.parse_args()
    directory = args.directory.resolve()
    if not contained(directory, CASES_ROOT):
        parser.error("directory must be inside integration/cases")
    name = directory.relative_to(CASES_ROOT).as_posix()
    name = "" if name == "." else name
    if name not in VERIFIERS and name not in GROUPS:
        parser.error("unknown integration case directory")
    try:
        if args.action == "logs":
            if args.tail < 0:
                parser.error("--tail must not be negative")
            return show_logs(directory, args)
        if args.action == "cleanup":
            return cleanup(directory, args)
        track_process(directory, __file__)
        if not 0 < args.timeout <= 3600:
            parser.error("--timeout must be between 0 and 3600 seconds")
        if args.action == "verify-e2e":
            targets = verification_targets(name, args.only, groups=REAL_GROUPS)
            if args.retain:
                try:
                    validate_retain_targets(targets)
                except ValueError as error:
                    parser.error(str(error))
            failed = []
            for target in targets:
                arguments = REAL_VERIFIERS[target]
                code = run_process(
                    CASES_ROOT / target,
                    CASES_SCRIPT,
                    arguments,
                    "verify-e2e",
                    args.timeout,
                    retain=args.retain,
                )
                if code:
                    failed.append(target)
                if code in (128 + signal.SIGINT, 128 + signal.SIGTERM):
                    print("Verification interrupted; remaining demos were not started.")
                    return code
            print(
                f"Real-service verification: {len(targets) - len(failed)} passed, {len(failed)} failed."
            )
            return bool(failed)
        targets = verification_targets(name, args.only)
        failed = []
        for target in targets:
            arguments = VERIFIERS[target]
            code = run_process(CASES_ROOT / target, CASES_SCRIPT, arguments, "verify", args.timeout)
            if code:
                failed.append(target)
            if code in (128 + signal.SIGINT, 128 + signal.SIGTERM):
                print("Verification interrupted; remaining demos were not started.")
                return code
        print(f"Verification: {len(targets) - len(failed)} passed, {len(failed)} failed.")
        return bool(failed)
    except (OSError, ValueError, psutil.Error) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
