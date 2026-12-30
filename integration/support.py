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

"""Shared state and artifact helpers for integration verification."""

import atexit
import json
import os
import sys
import traceback
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import psutil
from polaris.pkg.model.error import ServerCode

DEFAULT_E2E_NAMESPACE = "polaris-python-ai-integration"
_tracked = set()


def track_process(directory, entry):
    """Record process identity so cleanup cannot signal a reused PID."""
    directory = Path(directory).resolve()
    if directory in _tracked:
        return
    process = psutil.Process()
    records = directory / ".runtime" / "processes"
    records.mkdir(parents=True, exist_ok=True)
    record = records / f"{process.pid}.json"
    data = {
        "pid": process.pid,
        "created": process.create_time(),
        "command": process.cmdline(),
        "entry": str(Path(entry).resolve()),
    }
    record.write_text(json.dumps(data), encoding="utf-8")
    _tracked.add(directory)
    atexit.register(record.unlink, missing_ok=True)


def e2e_namespace(*, allow_default=False):
    """Return the namespace reserved for real AgentScope example verification."""
    namespace = os.getenv("POLARIS_E2E_NAMESPACE", DEFAULT_E2E_NAMESPACE).strip()
    namespace = namespace or DEFAULT_E2E_NAMESPACE
    if namespace == "default" and not allow_default:
        raise ValueError("POLARIS_E2E_NAMESPACE must name an isolated E2E namespace")
    return namespace


def new_run_directory(directory, action):
    """Give concurrent and repeated runs separate, inspectable output directories."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = Path(directory) / ".logs" / f"{action}-{stamp}-{uuid.uuid4().hex[:8]}"
    path.mkdir(parents=True)
    return path


def record_external_process(directory, process, entry):
    """Record a child process so cleanup can verify identity before signaling it."""
    directory = Path(directory).resolve()
    records = directory / ".runtime" / "processes"
    records.mkdir(parents=True, exist_ok=True)
    record = records / f"{process.pid}.json"
    data = {
        "pid": process.pid,
        "created": process.create_time(),
        "command": process.cmdline(),
        "entry": str(Path(entry).resolve()),
    }
    record.write_text(json.dumps(data), encoding="utf-8")
    return record


def registry_identity(address=None):
    """Return the first normalized Polaris registration address."""
    configured = address
    if configured is None:
        configured = (
            os.getenv("POLARIS_SERVER_ADDRESS")
            or os.getenv("POLARIS_SERVER_ADDRESSES", "")
        )
    if not isinstance(configured, str):
        return ""
    return configured.split(",", 1)[0].strip()


def management_address(registry):
    """Return the management endpoint paired with one registration address."""
    configured = os.getenv("POLARIS_CONSOLE_ADDRESS", "").strip()
    if configured:
        return configured.rstrip("/")
    registry = registry_identity(registry)
    if not registry:
        raise ValueError("Polaris registration address is required")
    host = registry.rsplit(":", 1)[0] if ":" in registry else registry
    return f"http://{host}:8090"


def update_service_skill_mounts(registry, namespace, service, skills, token=""):
    """Replace one owned service's Skill mounts through the management API."""
    if not isinstance(namespace, str) or not namespace.strip():
        raise ValueError("namespace is required")
    if not isinstance(service, str) or not service.strip():
        raise ValueError("service is required")
    if not isinstance(skills, (list, tuple)):
        raise ValueError("skills must be a sequence")
    token = (
        token or os.getenv("POLARIS_E2E_SERVICE_TOKEN") or os.getenv("POLARIS_SERVICE_TOKEN", "")
    )
    payload = [
        {
            "namespace": namespace.strip(),
            "name": service.strip(),
            "extended_metadata": [
                {
                    "type": "EXTENDED_METADATA_SKILL",
                    "agent_skill": dict(skill),
                }
                for skill in skills
            ],
        }
    ]
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Polaris-Token"] = token

    def update(extended_metadata):
        request_payload = [{**payload[0], "extended_metadata": extended_metadata}]
        request = urllib.request.Request(
            f"{management_address(registry)}/naming/v1/services",
            data=json.dumps(request_payload).encode("utf-8"),
            headers=headers,
            method="PUT",
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.loads(response.read().decode("utf-8"))

    body = update(payload[0]["extended_metadata"])
    if body.get("code") == ServerCode.NoNeedUpdate and not skills:
        # Older servers treat an empty JSON repeated field as absent and keep the
        # old mounts. A single empty entry replaces the list and serializes as [].
        body = update([{}])
    if body.get("code") not in (ServerCode.ExecuteSuccess, ServerCode.NoNeedUpdate):
        raise RuntimeError(f"Polaris service update failed: {body}")
    failures = [
        item for item in body.get("responses", [])
        if item.get("code") not in (ServerCode.ExecuteSuccess, ServerCode.NoNeedUpdate)
    ]
    if failures:
        raise RuntimeError(f"Polaris service update partially failed: {failures}")
    return body


def ensure_ai_agent_service(registry, namespace, service, token=""):
    """Create the AI_AGENT service that an A2A provider registers an instance into."""
    if not isinstance(namespace, str) or not namespace.strip():
        raise ValueError("namespace is required")
    if not isinstance(service, str) or not service.strip():
        raise ValueError("service is required")
    token = (
        token or os.getenv("POLARIS_E2E_SERVICE_TOKEN") or os.getenv("POLARIS_SERVICE_TOKEN", "")
    )
    payload = [
        {
            "namespace": namespace.strip(),
            "name": service.strip(),
            "service_type": "SERVICE_TYPE_AI_AGENT",
        }
    ]
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Polaris-Token"] = token
    request = urllib.request.Request(
        f"{management_address(registry)}/naming/v1/services",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        body = json.loads(response.read().decode("utf-8"))
    codes = [body.get("code")]
    items = body.get("responses")
    if isinstance(items, list):
        codes.extend(
            item.get("code", ServerCode.ExecuteSuccess)
            for item in items
            if isinstance(item, dict)
        )
    if any(code not in (ServerCode.ExecuteSuccess, ServerCode.ExistedResource) for code in codes):
        raise RuntimeError(f"Polaris service creation failed: {body}")
    return body


def _write_record(record, data):
    temporary = record.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(data), encoding="utf-8")
    temporary.replace(record)


def record_owned_service(directory, registry, namespace, service):
    """Persist one run's exact registry, management endpoint and service identity."""
    registry = registry_identity(registry)
    if not isinstance(namespace, str) or not namespace.strip():
        raise ValueError("namespace is required")
    if not isinstance(service, str) or not service.strip():
        raise ValueError("service is required")
    if not registry:
        raise ValueError("Polaris registration address is required")
    directory = Path(directory).resolve()
    records = directory / ".runtime" / "resources"
    records.mkdir(parents=True, exist_ok=True)
    ownership_id = uuid.uuid4().hex
    record = records / f"{ownership_id}.json"
    data = {
        "ownership_id": ownership_id,
        "registry": registry,
        "console": management_address(registry),
        "namespace": namespace.strip(),
        "service": service.strip(),
        "service_id": "",
        "service_revision": "",
        "service_created_at": "",
        "instance_ids": [],
    }
    _write_record(record, data)
    return record


def record_owned_service_identity(record, identity):
    """Bind one ownership record to the service creation ID observed remotely."""
    record = Path(record)
    data = json.loads(record.read_text(encoding="utf-8"))
    service_id = identity.get("id") if isinstance(identity, dict) else None
    if not isinstance(service_id, str) or not service_id:
        raise ValueError("Polaris service creation id is required")
    data["service_id"] = service_id
    data["service_revision"] = str(identity.get("revision", "") or "")
    data["service_created_at"] = str(identity.get("ctime", "") or "")
    _write_record(record, data)
    return record


def capture_owned_service_identity(record, token=""):
    """Read and persist the stable service creation ID from the paired console."""
    record = Path(record)
    data = json.loads(record.read_text(encoding="utf-8"))
    token = token or os.getenv("POLARIS_E2E_SERVICE_TOKEN") or os.getenv(
        "POLARIS_SERVICE_TOKEN", ""
    )
    url = (
        f"{data['console']}/naming/v1/services?"
        f"namespace={urllib.parse.quote(data['namespace'])}"
        f"&name={urllib.parse.quote(data['service'])}"
    )
    request = urllib.request.Request(url, headers={"X-Polaris-Token": token} if token else {})
    with urllib.request.urlopen(request, timeout=10) as response:
        body = json.loads(response.read().decode("utf-8"))
    if body.get("code") != 200000:
        raise RuntimeError(f"Polaris service query failed: {body}")
    matches = [
        item for item in body.get("services", [])
        if item.get("namespace") == data["namespace"] and item.get("name") == data["service"]
    ]
    if len(matches) != 1:
        raise RuntimeError(
            f"Expected one Polaris service for {data['namespace']}/{data['service']}, "
            f"found {len(matches)}"
        )
    return record_owned_service_identity(record, matches[0])


def record_owned_instance(record, instance_id):
    """Add one observed instance ID to an existing service ownership record."""
    if not isinstance(instance_id, str) or not instance_id:
        raise ValueError("instance_id is required")
    record = Path(record)
    data = json.loads(record.read_text(encoding="utf-8"))
    instance_ids = {
        item for item in data.get("instance_ids", ())
        if isinstance(item, str) and item
    }
    instance_ids.add(instance_id)
    data["instance_ids"] = sorted(instance_ids)
    _write_record(record, data)
    return record


class _Tee:
    def __init__(self, stream, logfile):
        self.stream, self.logfile = stream, logfile

    def write(self, value):
        self.logfile.write(value)
        self.logfile.flush()
        return self.stream.write(value)

    def flush(self):
        self.logfile.flush()
        self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


@contextmanager
def verification_directory(entry):
    """Retain console output, SDK logs and caches after either success or failure."""
    directory = Path(entry).resolve().parent
    configured = os.getenv("POLARIS_DEMO_RUN_DIR")
    run = Path(configured) if configured else new_run_directory(directory, "verify")
    work = run / "work"
    work.mkdir(parents=True, exist_ok=True)
    previous = {
        name: os.environ.get(name) for name in ("POLARIS_DEMO_RUN_DIR", "POLARIS_DEMO_DIRECTORY")
    }
    os.environ["POLARIS_DEMO_RUN_DIR"] = str(run)
    os.environ.setdefault("POLARIS_DEMO_DIRECTORY", str(directory))
    track_process(os.environ["POLARIS_DEMO_DIRECTORY"], entry)
    output, errors = sys.stdout, sys.stderr
    try:
        with (run / "verification.log").open("a", encoding="utf-8") as logfile:
            sys.stdout, sys.stderr = _Tee(output, logfile), _Tee(errors, logfile)
            try:
                yield work
            except BaseException:
                traceback.print_exc(file=logfile)
                raise
            finally:
                sys.stdout, sys.stderr = output, errors
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        print(f"Logs: {run / 'polaris' / 'log'}", file=sys.stderr)
        print(f"AI logs: {run / 'polaris' / 'log' / 'ai'}", file=sys.stderr)
        print(f"Backups: {run / 'polaris' / 'backup'}", file=sys.stderr)
