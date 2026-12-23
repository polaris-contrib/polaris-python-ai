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

"""Tests for the cloud E2E Skill, mounted AI Agent and MCP fixture script."""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import threading
import urllib.parse
import zipfile
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from polaris.pkg.model.service import AgentSkill, ExtendedMetadata

REPO = Path(__file__).resolve().parents[1]
FIXTURES_PATH = REPO / "integration" / "cloud" / "fixtures.py"


def load_fixtures_module():
    spec = importlib.util.spec_from_file_location("cloud_fixtures", FIXTURES_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeInstance:
    def __init__(self, record):
        self.record = record

    def get_id(self):
        return self.record["id"]

    def get_host(self):
        return self.record["host"]

    def get_port(self):
        return self.record["port"]

    def is_healthy(self):
        return self.record.get("healthy", True)

    def is_isolated(self):
        return self.record.get("isolated", False)

    def get_protocol(self):
        return self.record["protocol"]

    def get_version(self):
        return self.record["version"]

    def get_metadata(self):
        return dict(self.record["metadata"])


class FakeBackend:
    def __init__(self):
        self.namespaces = {}
        self.skills = {}
        self.services = {}
        self.instances = {}
        self.contracts = {}
        self.requests = []
        self.fail = set()
        self.strip_contract_features = False
        self.next_skill_id = 10
        self.next_instance_id = 0
        self.closed_runtimes = 0

    def add_namespace(self, name):
        self.namespaces[name] = {"name": name}

    def add_skill(
        self,
        namespace,
        name,
        *,
        version="1.0.0",
        description="External fixture Skill",
        ext=None,
        published=True,
        files=None,
    ):
        existing = self.skills.get((namespace, name))
        if existing is None:
            existing = {
                "id": self.next_skill_id,
                "namespace": namespace,
                "name": name,
                "description": description,
                "ext": dict(ext or {}),
                "versions": {},
                "active": "",
            }
            self.next_skill_id += 1
            self.skills[(namespace, name)] = existing
        existing["versions"][version] = {
            "status": "published" if published else "draft",
            "description": description,
            "files": list(files or [
                {
                    "path": "SKILL.md",
                    "content": (
                        f"---\nname: {name}\ndescription: {description}\n---\n\nBody\n"
                    ),
                }
            ]),
        }
        if published:
            existing["active"] = version
        return existing

    def add_service(self, namespace, name, service_type, metadata=None, extended=None):
        record = {
            "namespace": namespace,
            "name": name,
            "service_type": service_type,
            "metadata": dict(metadata or {}),
            "extended_metadata": list(extended or []),
            "id": f"service-{len(self.services) + 1}",
            "revision": "1",
        }
        self.services[(namespace, name)] = record
        return record

    def services_for(self, namespace):
        return [item for (ns, _), item in self.services.items() if ns == namespace]

    def instances_for(self, namespace, name):
        return [
            item for (ns, svc, _), item in self.instances.items()
            if ns == namespace and svc == name
        ]

    def _skill_resource(self, record):
        return {
            "id": record["id"],
            "namespace": record["namespace"],
            "name": record["name"],
            "description": record["description"],
            "ext": dict(record["ext"]),
            "versionInfo": {"activeVersion": record["active"]},
        }

    def handle(self, method, path, query, payload):
        self.requests.append((method, path))
        if path == "/naming/v1/namespaces" and method == "POST":
            for item in payload or []:
                self.namespaces[item["name"]] = dict(item)
            return 200, {"code": 200000, "responses": [{"code": 200000}]}
        if path == "/skill/v1/skills":
            if method == "GET":
                namespace = (query.get("namespace") or [""])[0]
                name = (query.get("name") or [""])[0]
                version = (query.get("version") or [""])[0]
                record = self.skills.get((namespace, name))
                if record is None or (version and version not in record["versions"]):
                    return 200, {"code": 400202, "info": "not found"}
                return 200, {"code": 200000, "resource": self._skill_resource(record)}
            if method == "POST":
                key = (payload["namespace"], payload["name"])
                files = [
                    {
                        "path": item["path"],
                        "content": base64.b64decode(item["content"]).decode("utf-8"),
                    }
                    for item in payload.get("files") or []
                ]
                existing = self.skills.get(key)
                if existing is not None and payload["version"] in existing["versions"]:
                    return 200, {"code": 400201, "info": "existed"}
                if existing is None:
                    existing = self.add_skill(
                        payload["namespace"],
                        payload["name"],
                        version=payload["version"],
                        description=payload.get("description", ""),
                        ext=payload.get("ext"),
                        published=False,
                        files=files,
                    )
                else:
                    existing["versions"][payload["version"]] = {
                        "status": "draft",
                        "description": payload.get("description", ""),
                        "files": files,
                    }
                return 200, {"code": 200000, "resource": self._skill_resource(existing)}
            if method == "DELETE":
                namespace = (query.get("namespace") or [""])[0]
                name = (query.get("name") or [""])[0]
                if self.skills.pop((namespace, name), None) is None:
                    return 200, {"code": 400202, "info": "not found"}
                return 200, {"code": 200000, "info": "success"}
        if path == "/skill/v1/skills/publish" and method == "PUT":
            record = self.skills.get((payload["namespace"], payload["name"]))
            if record is None or payload["version"] not in record["versions"]:
                return 200, {"code": 400202, "info": "not found"}
            record["versions"][payload["version"]]["status"] = "published"
            record["active"] = payload["version"]
            return 200, {"code": 200000, "resource": self._skill_resource(record)}
        if path == "/naming/v1/services":
            if method == "POST":
                responses = []
                for item in payload or []:
                    if "service_create_mcp_fail" in self.fail and item.get("service_type") == (
                        "SERVICE_TYPE_MCP_SERVER"
                    ):
                        responses.append({"code": 500000, "info": "injected failure"})
                        continue
                    key = (item["namespace"], item["name"])
                    if key in self.services:
                        responses.append({"code": 400201, "info": "existed"})
                        continue
                    self.add_service(
                        item["namespace"],
                        item["name"],
                        item.get("service_type", "SERVICE_TYPE_MICROSERVICE"),
                        item.get("metadata"),
                    )
                    responses.append({"code": 200000})
                code = 200000 if all(
                    item["code"] == 200000 for item in responses
                ) else next(item["code"] for item in responses if item["code"] != 200000)
                return 200, {"code": code, "responses": responses}
            if method == "PUT":
                responses = []
                for item in payload or []:
                    record = self.services.get((item["namespace"], item["name"]))
                    if record is None:
                        responses.append({"code": 400202, "info": "not found"})
                        continue
                    if "extended_metadata" in item:
                        record["extended_metadata"] = list(item["extended_metadata"])
                    responses.append({"code": 200000})
                return 200, {"code": 200000, "responses": responses}
            if method == "GET":
                namespace = (query.get("namespace") or [""])[0]
                name = (query.get("name") or [""])[0]
                services = []
                for record in self.services_for(namespace):
                    if name and record["name"] != name:
                        continue
                    services.append({
                        "namespace": record["namespace"],
                        "name": record["name"],
                        "service_type": record["service_type"],
                        "metadata": dict(record["metadata"]),
                        "id": record["id"],
                        "revision": record["revision"],
                    })
                return 200, {"code": 200000, "services": services}
        if path == "/naming/v1/services/delete" and method == "POST":
            responses = []
            for item in payload or []:
                key = (item["namespace"], item["name"])
                if self.instances_for(*key):
                    responses.append({"code": 400801, "info": "service not empty"})
                    continue
                if self.services.pop(key, None) is None:
                    responses.append({"code": 400202, "info": "not found"})
                    continue
                responses.append({"code": 200000})
            code = 200000
            for item in responses:
                if item["code"] != 200000:
                    code = item["code"]
                    break
            return 200, {"code": code, "responses": responses}
        if path == "/naming/v1/instances" and method == "GET":
            namespace = (query.get("namespace") or [""])[0]
            name = (query.get("service") or [""])[0]
            instances = [
                {
                    "id": item["id"],
                    "namespace": namespace,
                    "service": name,
                    "host": item["host"],
                    "port": item["port"],
                }
                for item in self.instances_for(namespace, name)
            ]
            return 200, {"code": 200000, "instances": instances}
        if path == "/naming/v1/service/contracts/delete" and method == "POST":
            for item in payload or []:
                key = (
                    item["namespace"], item["service"], item.get("type") or item["service"],
                    item["protocol"], item["version"],
                )
                self.contracts.pop(key, None)
            return 200, {"code": 200000, "responses": [{"code": 200000}]}
        return 404, {"code": 404, "info": f"unhandled {method} {path}"}


class FakeRuntime:
    def __init__(self, backend, server, work_dir, *, skill_address="", timeout_ms=5000):
        self.backend = backend
        self.server = server
        self.work_dir = work_dir
        self.skill_address = skill_address
        self.timeout_ms = timeout_ms
        self.closed = False

    def close(self):
        if not self.closed:
            self.closed = True
            self.backend.closed_runtimes += 1

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def register_instance(self, request):
        if "register_instance_fail" in self.backend.fail:
            raise RuntimeError("register failed")
        self.backend.next_instance_id += 1
        instance_id = f"fixture-instance-{self.backend.next_instance_id}"
        self.backend.instances[(request.namespace, request.service, instance_id)] = {
            "id": instance_id,
            "namespace": request.namespace,
            "service": request.service,
            "host": request.host,
            "port": request.port,
            "protocol": request.protocol,
            "version": request.version,
            "metadata": dict(request.metadata),
            "healthy": True,
            "isolated": False,
        }
        return instance_id

    def deregister_instance(self, request):
        self.backend.instances.pop((request.namespace, request.service, request.instance_id), None)

    def report_service_contract(self, contract):
        if "contract_report_fail" in self.backend.fail:
            raise RuntimeError("contract report failed")
        identity = contract.type or contract.name or contract.service
        key = (
            contract.namespace, contract.service, identity,
            contract.protocol, contract.version,
        )
        self.backend.contracts[key] = contract

    def get_skill(self, request):
        record = self.backend.skills.get((request.namespace, request.name))
        if record is None or "skill_hidden" in self.backend.fail:
            return SimpleNamespace(code=400202, resource=None, version=None, content="")
        version = request.version or record["active"]
        item = record["versions"].get(version)
        if item is None or item["status"] != "published":
            return SimpleNamespace(code=400202, resource=None, version=None, content="")
        content = next(
            (
                file["content"] for file in item["files"]
                if file["path"].rsplit("/", 1)[-1] == "SKILL.md"
            ),
            "",
        )
        resource = SimpleNamespace(
            id=record["id"],
            namespace=record["namespace"],
            name=record["name"],
            description=item["description"],
        )
        return SimpleNamespace(
            code=200000,
            resource=resource,
            version=SimpleNamespace(version=version),
            content=content,
        )

    def download_skill(self, request):
        record = self.backend.skills.get((request.namespace, request.name))
        if record is None or "skill_hidden" in self.backend.fail:
            return SimpleNamespace(code=400202, data=b"", version="")
        version = request.version or record["active"]
        item = record["versions"].get(version)
        if item is None or item["status"] != "published":
            return SimpleNamespace(code=400202, data=b"", version="")
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            for file in item["files"]:
                archive.writestr(file["path"], file["content"])
        return SimpleNamespace(code=200000, data=stream.getvalue(), version=version)

    def _response(self, namespace, name, instances_only=False):
        service = self.backend.services.get((namespace, name))
        mounts = []
        if service is not None:
            for item in service["extended_metadata"]:
                if item.get("type") != "EXTENDED_METADATA_SKILL":
                    continue
                raw = item.get("agent_skill") or {}
                mounts.append(ExtendedMetadata(
                    type=ExtendedMetadata.SKILL,
                    agent_skill=AgentSkill(
                        id=raw.get("id", ""),
                        name=raw.get("name", ""),
                        description=raw.get("description", ""),
                        version=raw.get("version", ""),
                    ),
                ))
        instances = [
            FakeInstance(item)
            for item in self.backend.instances_for(namespace, name)
        ]
        return SimpleNamespace(
            get_extended_metadata=lambda: [] if instances_only else mounts,
            get_instances=lambda: instances,
        )

    def get_all_instances(self, request):
        return self._response(request.namespace, request.service)

    def get_healthy_instances(self, request):
        return self._response(request.namespace, request.service, instances_only=True)

    def get_service_contract(self, request):
        identity = request.type or request.name or request.service
        key = (
            request.namespace, request.service, identity, request.protocol, request.version,
        )
        if "contracts_hidden" in self.backend.fail or key not in self.backend.contracts:
            raise RuntimeError("contract not found")
        contract = self.backend.contracts[key]
        if self.backend.strip_contract_features:
            return replace(contract, service_features=[])
        return contract


@pytest.fixture
def cloud_fixtures(monkeypatch):
    module = load_fixtures_module()
    backend = FakeBackend()
    backend.add_namespace("polaris-python-integration")
    monkeypatch.setattr(
        module,
        "PolarisRuntime",
        lambda server, work_dir, **kwargs: FakeRuntime(backend, server, work_dir, **kwargs),
    )
    for key in module.ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("POLARIS_CONSOLE_ADDRESS", raising=False)
    return module, backend


@pytest.fixture
def console_server():
    servers = []

    def start(backend):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self._dispatch("GET")

            def do_POST(self):
                self._dispatch("POST")

            def do_PUT(self):
                self._dispatch("PUT")

            def do_DELETE(self):
                self._dispatch("DELETE")

            def log_message(self, *_):
                return

            def _dispatch(self, method):
                parsed = urllib.parse.urlsplit(self.path)
                length = int(self.headers.get("Content-Length", "0") or 0)
                payload = None
                if length:
                    payload = json.loads(self.rfile.read(length).decode("utf-8"))
                status, body = self.server.backend.handle(
                    method, parsed.path, urllib.parse.parse_qs(parsed.query), payload,
                )
                raw = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.backend = backend
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        servers.append((server, thread))
        return f"http://127.0.0.1:{server.server_address[1]}"

    yield start
    for server, thread in servers:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def prepare_args(console, tmp_path, namespace="polaris-python-integration", extra=()):
    return [
        "prepare",
        "--server", "127.0.0.1:8091",
        "--namespace", namespace,
        "--state", str(tmp_path / "fixtures.json"),
        "--env-file", str(tmp_path / "fixtures.env"),
        "--work-dir", str(tmp_path / "fixtures-sdk"),
        "--console-address", console,
        "--host", "10.0.0.5",
        "--timeout", "2",
        *extra,
    ]


def read_env_file(path):
    values = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        values[key] = value
    return values


def test_prepare_and_cleanup_create_and_remove_owned_fixtures(
    cloud_fixtures, console_server, tmp_path,
):
    module, backend = cloud_fixtures
    console = console_server(backend)
    args = prepare_args(console, tmp_path)
    assert module.main(args) == 0

    env = read_env_file(tmp_path / "fixtures.env")
    assert env["POLARIS_SKILL_VERSION"] == "1.0.0"
    skill_name = env["POLARIS_SKILL_NAME"]
    agent_name = env["POLARIS_AGENT_SERVICE"]
    mcp_name = env["POLARIS_MCP_SERVICE"]
    assert skill_name.startswith("polaris-ai-e2e-skill-")
    assert agent_name.startswith("polaris-ai-e2e-agent-")
    assert mcp_name.startswith("polaris-ai-e2e-mcp-")

    state = json.loads((tmp_path / "fixtures.json").read_text(encoding="utf-8"))
    assert set(state["created"]) == {"skill", "agent_service", "mcp_service"}
    assert state["effective_env"]["POLARIS_SKILL_NAME"] == skill_name
    assert state["external"] == []

    skill = backend.skills[("polaris-python-integration", skill_name)]
    assert skill["active"] == "1.0.0"
    agent = backend.services[("polaris-python-integration", agent_name)]
    assert agent["service_type"] == "SERVICE_TYPE_AI_AGENT"
    agent_mounts = agent["extended_metadata"]
    assert agent_mounts[0]["type"] == "EXTENDED_METADATA_SKILL"
    assert agent_mounts[0]["agent_skill"]["name"] == (
        f"polaris-python-integration:{skill_name}"
    )
    assert agent_mounts[0]["agent_skill"]["version"] == "1.0.0"
    assert len(backend.instances_for("polaris-python-integration", agent_name)) == 1
    mcp = backend.services[("polaris-python-integration", mcp_name)]
    assert mcp["service_type"] == "SERVICE_TYPE_MCP_SERVER"
    contract = backend.contracts[
        ("polaris-python-integration", mcp_name, mcp_name, "mcp-streamable-http", "1.0.0")
    ]
    disabled = [
        feature.name for feature in contract.service_features
        if int(feature.status) == 1
    ]
    assert disabled == ["disabled_tool"]
    assert backend.closed_runtimes == 1

    assert module.main(["cleanup", "--state", str(tmp_path / "fixtures.json")]) == 0
    assert ("polaris-python-integration", skill_name) not in backend.skills
    assert ("polaris-python-integration", agent_name) not in backend.services
    assert ("polaris-python-integration", mcp_name) not in backend.services
    assert not backend.instances
    assert not backend.contracts
    cleanup_state = json.loads((tmp_path / "fixtures.json").read_text(encoding="utf-8"))
    assert cleanup_state["cleanup"]["errors"] == []


def test_prepare_reuses_external_skill_and_cleanup_keeps_it(
    cloud_fixtures, console_server, tmp_path, monkeypatch,
):
    module, backend = cloud_fixtures
    console = console_server(backend)
    backend.add_skill(
        "polaris-python-integration",
        "shared-skill",
        version="2.3.0",
        description="Shared external Skill",
    )
    monkeypatch.setenv("POLARIS_SKILL_NAME", "shared-skill")
    assert module.main(prepare_args(console, tmp_path)) == 0

    env = read_env_file(tmp_path / "fixtures.env")
    assert "POLARIS_SKILL_NAME" not in env
    assert "POLARIS_SKILL_VERSION" not in env
    assert env["POLARIS_AGENT_SERVICE"].startswith("polaris-ai-e2e-agent-")
    assert env["POLARIS_MCP_SERVICE"].startswith("polaris-ai-e2e-mcp-")
    state = json.loads((tmp_path / "fixtures.json").read_text(encoding="utf-8"))
    assert state["external"] == ["POLARIS_SKILL_NAME"]
    assert "skill" not in state["created"]
    assert state["created"]["agent_service"]["mount"]["name"] == (
        "polaris-python-integration:shared-skill"
    )
    assert state["created"]["agent_service"]["mount"]["version"] == "2.3.0"

    assert module.main(["cleanup", "--state", str(tmp_path / "fixtures.json")]) == 0
    assert ("polaris-python-integration", "shared-skill") in backend.skills
    assert backend.services == {}
    assert backend.instances == {}


def test_prepare_with_all_external_values_creates_nothing(
    cloud_fixtures, console_server, tmp_path, monkeypatch,
):
    module, backend = cloud_fixtures
    console = console_server(backend)
    monkeypatch.setenv("POLARIS_SKILL_NAME", "external-skill")
    monkeypatch.setenv("POLARIS_AGENT_SERVICE", "external-agent")
    monkeypatch.setenv("POLARIS_MCP_SERVICE", "external-mcp")
    assert module.main(prepare_args(console, tmp_path)) == 0
    state = json.loads((tmp_path / "fixtures.json").read_text(encoding="utf-8"))
    assert state["created"] == {}
    assert set(state["external"]) == {
        "POLARIS_SKILL_NAME", "POLARIS_AGENT_SERVICE", "POLARIS_MCP_SERVICE",
    }
    assert not (tmp_path / "fixtures.env").read_text(encoding="utf-8").strip()
    assert backend.requests == []
    assert backend.services == {}
    assert module.main(["cleanup", "--state", str(tmp_path / "fixtures.json")]) == 0
    assert backend.requests == []


def test_prepare_failure_records_partial_state_that_cleanup_removes(
    cloud_fixtures, console_server, tmp_path,
):
    module, backend = cloud_fixtures
    console = console_server(backend)
    backend.fail.add("service_create_mcp_fail")
    assert module.main(prepare_args(console, tmp_path)) == 1

    state = json.loads((tmp_path / "fixtures.json").read_text(encoding="utf-8"))
    assert set(state["created"]) == {"skill", "agent_service", "mcp_service"}
    assert len(backend.skills) == 1
    assert len(backend.services) == 1

    assert module.main(["cleanup", "--state", str(tmp_path / "fixtures.json")]) == 0
    assert backend.skills == {}
    assert backend.services == {}
    assert backend.instances == {}
    cleanup_state = json.loads((tmp_path / "fixtures.json").read_text(encoding="utf-8"))
    assert cleanup_state["cleanup"]["errors"] == []


def test_prepare_accepts_readable_mcp_contract_without_feature_details(
    cloud_fixtures, console_server, tmp_path, capsys,
):
    module, backend = cloud_fixtures
    console = console_server(backend)
    backend.strip_contract_features = True
    assert module.main(prepare_args(console, tmp_path)) == 0

    env = read_env_file(tmp_path / "fixtures.env")
    assert env["POLARIS_MCP_SERVICE"].startswith("polaris-ai-e2e-mcp-")
    state = json.loads((tmp_path / "fixtures.json").read_text(encoding="utf-8"))
    assert "mcp_service" in state["created"]
    assert "returned no disabled Tool details" in capsys.readouterr().out

    assert module.main(["cleanup", "--state", str(tmp_path / "fixtures.json")]) == 0
    assert backend.services == {}
    assert backend.contracts == {}


def test_cleanup_refuses_resources_without_matching_ownership(
    cloud_fixtures, console_server, tmp_path,
):
    module, backend = cloud_fixtures
    console = console_server(backend)
    namespace = "polaris-python-integration"
    backend.add_skill(namespace, "shared-skill", ext={"owner": "someone-else"})
    backend.add_service(
        namespace,
        "shared-agent",
        "SERVICE_TYPE_AI_AGENT",
        metadata={"polaris.python.ai.e2e.owner": "someone-else"},
    )
    backend.add_service(
        namespace,
        "shared-mcp",
        "SERVICE_TYPE_MCP_SERVER",
        metadata={"polaris.python.ai.e2e.owner": "someone-else"},
    )
    state = {
        "version": 1,
        "server": "127.0.0.1:8091",
        "namespace": namespace,
        "console": console,
        "fixture_id": "fixture-1",
        "created": {
            "skill": {"name": "shared-skill", "version": "1.0.0"},
            "agent_service": {"name": "shared-agent"},
            "mcp_service": {
                "name": "shared-mcp",
                "contract": {
                    "type": "shared-mcp",
                    "protocol": "mcp-streamable-http",
                    "version": "1.0.0",
                },
            },
        },
    }
    state_path = tmp_path / "fixtures.json"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    assert module.main(["cleanup", "--state", str(state_path)]) == 1
    assert (namespace, "shared-skill") in backend.skills
    assert (namespace, "shared-agent") in backend.services
    assert (namespace, "shared-mcp") in backend.services
    cleanup_state = json.loads(state_path.read_text(encoding="utf-8"))
    assert cleanup_state["cleanup"]["errors"]
    assert all("ownership metadata" in error for error in cleanup_state["cleanup"]["errors"])


def test_prepare_rejects_existing_state_file(cloud_fixtures, console_server, tmp_path):
    module, backend = cloud_fixtures
    console = console_server(backend)
    state_path = tmp_path / "fixtures.json"
    state_path.write_text("{}", encoding="utf-8")
    assert module.main(prepare_args(console, tmp_path)) == 1
    assert backend.skills == {}
    assert backend.services == {}


def test_cleanup_missing_state_is_noop(cloud_fixtures, tmp_path):
    module, _ = cloud_fixtures
    assert module.main(["cleanup", "--state", str(tmp_path / "missing.json")]) == 0


def test_generated_agent_description_does_not_match_auto_discovery_query():
    module = load_fixtures_module()
    from polaris_ai.a2a.auto_discovery import _CatalogService, _query_features, _score_candidate

    service = _CatalogService(
        namespace="polaris-python-integration",
        name="polaris-ai-e2e-agent-20261222-120000-abcdef",
        description=module.AGENT_DESCRIPTION,
    )
    features = _query_features("help me refund order 123 a1b2c3d4e5f6")
    assert _score_candidate(features, service) == 0
