#!/usr/bin/env python3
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

"""Prepare and clean up external fixtures for polaris-python-ai real E2E runs.

The prepare command creates and verifies three resources in one Polaris
namespace:

1. A published multi-file Skill that can be read and downloaded through the SDK.
2. An AI_AGENT service with mounted Skill metadata and a registered instance.
3. An MCP_SERVER service with a healthy instance and a reported Service Contract.

Every created resource is recorded in the state file before the request is sent,
so cleanup can remove partial results after a failed prepare. Resources supplied
through POLARIS_SKILL_NAME, POLARIS_AGENT_SERVICE or POLARIS_MCP_SERVICE are
reused and never deleted.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import secrets
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

OWNER = "polaris-python-ai-cloud-e2e"
OWNER_KEY = "polaris.python.ai.e2e.owner"
FIXTURE_KEY = "polaris.python.ai.e2e.fixture_id"
KIND_KEY = "polaris.python.ai.e2e.kind"

SKILL_VERSION = "1.0.0"
AGENT_VERSION = "1.0.0"
MCP_VERSION = "1.0.0"
MCP_PROTOCOL = "mcp-streamable-http"
MCP_PROTOCOL_VERSION = "2025-06-18"
AGENT_DESCRIPTION = "Polaris E2E fixture agent for mounted Skill loading"
SKILL_DESCRIPTION = "Polaris E2E fixture Skill for python integration verification"

SERVICE_AI_AGENT = "SERVICE_TYPE_AI_AGENT"
SERVICE_MCP_SERVER = "SERVICE_TYPE_MCP_SERVER"

ENV_KEYS = (
    "POLARIS_SKILL_NAME",
    "POLARIS_SKILL_VERSION",
    "POLARIS_AGENT_SERVICE",
    "POLARIS_MCP_SERVICE",
)

CODE_SUCCESS = 200000
CODE_NO_NEED_UPDATE = 200002
CODE_EXISTED = 400201
CODE_NOT_FOUND = 400202
CODE_NOT_FOUND_SERVICE = 400301
AUTH_CODES = {403001, 403002}


def log(message):
    print(f"[fixtures] {message}", flush=True)


def _code(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def generate_fixture_id(now=None):
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{secrets.token_hex(3)}"


def split_host_port(address):
    value = str(address or "").strip()
    if not value:
        raise ValueError("Polaris address is required")
    if value.startswith("["):
        host, separator, rest = value[1:].partition("]")
        if not separator or not rest.startswith(":"):
            raise ValueError(f"invalid IPv6 address: {value!r}")
        port_text = rest[1:]
    else:
        host, separator, port_text = value.rpartition(":")
        if not separator:
            raise ValueError(f"address must include a port: {value!r}")
    try:
        port = int(port_text)
    except ValueError as error:
        raise ValueError(f"invalid port in address: {value!r}") from error
    if not host or not 0 < port < 65536:
        raise ValueError(f"invalid address: {value!r}")
    return host, str(port)


def _url_host(host):
    return f"[{host}]" if ":" in host else host


def derive_console_address(server):
    configured = os.getenv("POLARIS_CONSOLE_ADDRESS", "").strip()
    if configured:
        return configured.rstrip("/")
    host, _ = split_host_port(server)
    return f"http://{_url_host(host)}:8090"


def derive_skill_address(server):
    configured = os.getenv("POLARIS_SKILL_SERVER_ADDRESS", "").strip()
    if configured:
        return configured
    host, _ = split_host_port(server)
    return f"{_url_host(host)}:8094"


def local_host(server):
    host, port = split_host_port(server)
    with socket.create_connection((host, int(port)), timeout=5) as connection:
        return connection.getsockname()[0]


def service_token():
    return os.getenv("POLARIS_E2E_SERVICE_TOKEN") or os.getenv("POLARIS_SERVICE_TOKEN", "")


def connector_token():
    return os.getenv("POLARIS_TOKEN", "")


def console_tokens():
    values = []
    for key in (
        "POLARIS_CONSOLE_TOKEN",
        "POLARIS_TOKEN",
        "POLARIS_E2E_SERVICE_TOKEN",
        "POLARIS_SERVICE_TOKEN",
    ):
        value = os.getenv(key, "").strip()
        if value and value not in values:
            values.append(value)
    if not values:
        values.append("")
    return values


class ConsoleClient:
    """Minimal Polaris Console HTTP client with token fallback."""

    def __init__(self, address, *, timeout=20):
        self.address = address.rstrip("/")
        self.timeout = timeout
        self.tokens = console_tokens()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _once(self, method, path, payload, token):
        headers = {}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token:
            headers["X-Polaris-Token"] = token
        request = urllib.request.Request(
            f"{self.address}{path}", data=data, headers=headers, method=method,
        )
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                raw = response.read()
                status = response.status
        except urllib.error.HTTPError as error:
            raw = error.read()
            status = error.code
        except (urllib.error.URLError, OSError) as error:
            reason = getattr(error, "reason", error)
            raise RuntimeError(
                f"Polaris console {method} {path} is unreachable at {self.address}: {reason}"
            ) from error
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            preview = raw[:300].decode("utf-8", errors="replace")
            raise RuntimeError(
                f"Polaris console {method} {path} returned HTTP {status}: {preview}"
            ) from error
        if not isinstance(body, dict):
            raise RuntimeError(f"Polaris console {method} {path} returned an unexpected payload")
        return status, body

    def request(self, method, path, payload=None):
        last = None
        for index, token in enumerate(self.tokens):
            status, body = self._once(method, path, payload, token)
            code = _code(body.get("code"))
            if (status in (401, 403) or code in AUTH_CODES) and index + 1 < len(self.tokens):
                last = (status, body)
                continue
            return status, body
        return last


def batch_codes(body):
    codes = [_code(body.get("code"))]
    items = body.get("responses")
    if isinstance(items, list):
        codes.extend(
            _code(item.get("code", CODE_SUCCESS))
            for item in items
            if isinstance(item, dict)
        )
    return codes


def request_succeeded(body, *, accept=(CODE_SUCCESS,)):
    if _code(body.get("code")) not in accept:
        return False
    items = body.get("responses")
    if isinstance(items, list):
        return all(
            _code(item.get("code", CODE_SUCCESS)) in accept
            for item in items
            if isinstance(item, dict)
        )
    return True


def format_failure(method, path, body):
    info = body.get("info", "") if isinstance(body, dict) else ""
    code = body.get("code") if isinstance(body, dict) else None
    return f"Polaris console {method} {path} failed: code={code} info={info!r}"


def save_state(path, state):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def write_env_file(path, values):
    if path is None:
        return
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{key}={values[key]}" for key in ENV_KEYS if values.get(key)]
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    temporary.replace(path)


def skill_publish_not_before(now):
    """Older Polaris Skill caches use one-second mtime granularity."""
    return now.replace(microsecond=0) + timedelta(seconds=1, milliseconds=200)


def skill_files(name, fixture_id):
    markdown = (
        "---\n"
        f"name: {name}\n"
        f"description: {SKILL_DESCRIPTION}\n"
        "---\n\n"
        "# Polaris E2E Skill\n\n"
        "Use this fixture to verify published and mounted Skill loading.\n"
    )
    return [
        {
            "path": "SKILL.md",
            "contentType": "text",
            "content": base64.b64encode(markdown.encode("utf-8")).decode("ascii"),
        },
        {
            "path": "references/data.md",
            "contentType": "text",
            "content": base64.b64encode(
                f"Reference file for {name} ({fixture_id}).\n".encode("utf-8")
            ).decode("ascii"),
        },
    ]


def skill_owner_matches(body, namespace, name, fixture_id):
    resource = body.get("resource") if isinstance(body, dict) else None
    if not isinstance(resource, dict):
        return False
    ext = resource.get("ext") or {}
    return (
        resource.get("namespace") == namespace
        and resource.get("name") == name
        and ext.get(OWNER_KEY) == OWNER
        and ext.get(FIXTURE_KEY) == fixture_id
    )


def skill_active_version(body):
    resource = body.get("resource") if isinstance(body, dict) else None
    if not isinstance(resource, dict):
        return ""
    info = resource.get("versionInfo") or resource.get("version_info") or {}
    if not isinstance(info, dict):
        return ""
    return str(info.get("activeVersion") or info.get("active_version") or "")


def _zip_has_skill_md(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return any(
                name.rsplit("/", 1)[-1] == "SKILL.md" for name in archive.namelist()
            )
    except (zipfile.BadZipFile, OSError):
        return False


class PolarisRuntime:
    """Blocking SDK facade used by fixture prepare and cleanup."""

    def __init__(self, server, work_dir, *, skill_address="", timeout_ms=5000):
        from polaris.api.config import init_context_by_config
        from polaris.api.consumer import ConsumerAPI
        from polaris.api.log import LogOptions
        from polaris.api.provider import ProviderAPI
        from polaris.api.skill import SkillAPI
        from polaris.pkg.config.api import Configuration

        work = Path(work_dir)
        work.mkdir(parents=True, exist_ok=True)
        config = Configuration()
        config.set_default()
        config.get_global().get_server_connector().addresses = [server]
        config.get_global().get_server_connector().token = connector_token()
        config.get_global().get_api().timeout = timeout_ms
        config.get_global().get_admin().port = 0
        config.get_global().get_stat_reporter().enable = False
        config.get_global().get_event_reporter().enable = False
        cache = config.get_consumer().get_local_cache()
        cache.persist_enable = False
        cache.persist_dir = str(work / "polaris" / "backup")
        connector = config.get_ai().get_skill().get_server_connector()
        connector.addresses = [skill_address or derive_skill_address(server)]
        connector.token = os.getenv("POLARIS_SKILL_TOKEN") or os.getenv("POLARIS_TOKEN", "")
        connector.persist_enable = False
        connector.fallback_to_local_cache = False
        log_dir = work / "polaris" / "log"
        log_dir.mkdir(parents=True, exist_ok=True)
        self.context = init_context_by_config(
            config, log_options=LogOptions(level="info", log_dir=str(log_dir)),
        )
        self.provider = ProviderAPI(self.context)
        self.consumer = ConsumerAPI(self.context)
        self.skills = SkillAPI(self.context)

    def close(self):
        self.context.destroy()

    def register_instance(self, request):
        return self.provider.register(request).instance_id

    def deregister_instance(self, request):
        self.provider.deregister(request)

    def report_service_contract(self, contract):
        self.provider.report_service_contract(contract)

    def get_skill(self, request):
        return self.skills.get_skill(request)

    def download_skill(self, request):
        return self.skills.download_skill(request)

    def get_all_instances(self, request):
        return self.consumer.get_all_instances(request)

    def get_healthy_instances(self, request):
        return self.consumer.get_healthy_instances(request)

    def get_service_contract(self, request):
        return self.consumer.get_service_contract(request)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def ensure_namespace(console, namespace):
    path = "/naming/v1/namespaces"
    status, body = console.request(
        "POST", path, [{"name": namespace, "comment": f"{OWNER} fixtures"}],
    )
    codes = batch_codes(body)
    if any(code not in (CODE_SUCCESS, CODE_EXISTED) for code in codes):
        raise RuntimeError(f"{format_failure('POST', path, body)} (HTTP {status})")


def query_skill(console, namespace, name, version=""):
    query = {"namespace": namespace, "name": name}
    if version:
        query["version"] = version
    path = f"/skill/v1/skills?{urllib.parse.urlencode(query)}"
    return console.request("GET", path)[1]


def create_published_skill(console, runtime, namespace, fixture_id, state, state_path, timeout):
    name = f"polaris-ai-e2e-skill-{fixture_id}"
    record = {"name": name, "version": SKILL_VERSION, "namespace": namespace}
    state["created"]["skill"] = record
    save_state(state_path, state)

    existing = query_skill(console, namespace, name, SKILL_VERSION)
    code = _code(existing.get("code"))
    already_published = False
    if code == CODE_SUCCESS:
        if not skill_owner_matches(existing, namespace, name, fixture_id):
            raise RuntimeError(
                f"existing Skill {namespace}/{name} is not owned by fixture {fixture_id}"
            )
        already_published = skill_active_version(existing) == SKILL_VERSION
    elif code == CODE_NOT_FOUND:
        payload = {
            "namespace": namespace,
            "name": name,
            "version": SKILL_VERSION,
            "description": SKILL_DESCRIPTION,
            "scope": "PRIVATE",
            "author": OWNER,
            "tags": ["polaris-python-ai-e2e", "skill"],
            "ext": {OWNER_KEY: OWNER, FIXTURE_KEY: fixture_id},
            "files": skill_files(name, fixture_id),
        }
        path = "/skill/v1/skills"
        status, created = console.request("POST", path, payload)
        created_code = _code(created.get("code"))
        if created_code not in (CODE_SUCCESS, CODE_EXISTED):
            current = query_skill(console, namespace, name, SKILL_VERSION)
            if _code(current.get("code")) != CODE_SUCCESS or not skill_owner_matches(
                current, namespace, name, fixture_id,
            ):
                raise RuntimeError(f"{format_failure('POST', path, created)} (HTTP {status})")
            already_published = skill_active_version(current) == SKILL_VERSION
    else:
        raise RuntimeError(
            f"querying Skill {namespace}/{name} failed: code={code} info={existing.get('info')!r}"
        )

    deadline = time.monotonic() + timeout
    visible = None
    while time.monotonic() < deadline:
        current = query_skill(console, namespace, name, SKILL_VERSION)
        current_code = _code(current.get("code"))
        if current_code == CODE_SUCCESS:
            if not skill_owner_matches(current, namespace, name, fixture_id):
                raise RuntimeError(
                    f"existing Skill {namespace}/{name} is not owned by fixture {fixture_id}"
                )
            visible = current
            already_published = already_published or (
                skill_active_version(current) == SKILL_VERSION
            )
            break
        if current_code not in (CODE_NOT_FOUND, CODE_EXISTED):
            raise RuntimeError(
                f"querying created Skill {namespace}/{name} failed: "
                f"code={current_code} info={current.get('info')!r}"
            )
        time.sleep(0.2)
    if visible is None:
        raise RuntimeError(f"created Skill {namespace}/{name} is not visible after {timeout}s")

    if not already_published:
        now = datetime.now()
        sleep_seconds = (skill_publish_not_before(now) - now).total_seconds()
        if sleep_seconds > 0:
            time.sleep(sleep_seconds)
        path = "/skill/v1/skills/publish"
        status, published = console.request(
            "PUT",
            path,
            {
                "namespace": namespace,
                "name": name,
                "version": SKILL_VERSION,
                "comment": "polaris-python-ai E2E fixture",
            },
        )
        published_code = _code(published.get("code"))
        if published_code not in (CODE_SUCCESS, CODE_NO_NEED_UPDATE):
            current = query_skill(console, namespace, name, SKILL_VERSION)
            if (
                _code(current.get("code")) != CODE_SUCCESS
                or skill_active_version(current) != SKILL_VERSION
                or not skill_owner_matches(current, namespace, name, fixture_id)
            ):
                raise RuntimeError(f"{format_failure('PUT', path, published)} (HTTP {status})")

    resource = wait_skill_downloadable(runtime, namespace, name, SKILL_VERSION, timeout)
    record["id"] = int(getattr(resource, "id", 0) or 0)
    record["description"] = getattr(resource, "description", "") or SKILL_DESCRIPTION
    save_state(state_path, state)
    return resource, SKILL_VERSION


def wait_skill_downloadable(runtime, namespace, name, version, timeout):
    from polaris.pkg.model.skill import SkillDownloadRequest, SkillGetRequest

    deadline = time.monotonic() + timeout
    last_error = "not readable yet"
    while time.monotonic() < deadline:
        try:
            response = runtime.get_skill(
                SkillGetRequest(namespace=namespace, name=name, version=version, timeout=5000),
            )
        except Exception as error:  # noqa: BLE001 - retry transient replica cache errors
            last_error = f"GetSkill failed: {error}"
        else:
            code = _code(getattr(response, "code", 0))
            resource = getattr(response, "resource", None)
            content = getattr(response, "content", "") or ""
            if (
                code in (0, CODE_SUCCESS)
                and resource is not None
                and getattr(resource, "name", "") == name
                and getattr(resource, "namespace", "") == namespace
                and content.strip()
            ):
                try:
                    download = runtime.download_skill(
                        SkillDownloadRequest(
                            namespace=namespace,
                            name=name,
                            version=version,
                            timeout=10000,
                            format="zip",
                        ),
                    )
                except Exception as error:  # noqa: BLE001 - retry until replicas refresh
                    last_error = f"DownloadSkill failed: {error}"
                else:
                    download_code = _code(getattr(download, "code", 0))
                    data = getattr(download, "data", b"") or b""
                    if (
                        download_code in (0, CODE_SUCCESS)
                        and data
                        and _zip_has_skill_md(data)
                    ):
                        return resource
                    last_error = f"DownloadSkill code={download_code} bytes={len(data)}"
            else:
                last_error = (
                    f"GetSkill code={code} content_bytes={len(content.encode('utf-8'))}"
                )
        time.sleep(0.25)
    raise RuntimeError(
        f"published Skill {namespace}/{name}@{version} is not readable and downloadable "
        f"within {timeout}s: {last_error}"
    )


def resolve_external_skill(runtime, namespace, name, version_hint, timeout):
    from polaris.pkg.model.skill import SkillGetRequest

    response = runtime.get_skill(
        SkillGetRequest(namespace=namespace, name=name, version=version_hint, timeout=5000),
    )
    code = _code(getattr(response, "code", 0))
    if code not in (0, CODE_SUCCESS):
        raise RuntimeError(
            f"external Skill POLARIS_SKILL_NAME={name!r} is not published in "
            f"{namespace!r}: code={code}"
        )
    actual_version = getattr(getattr(response, "version", None), "version", "") or ""
    if version_hint and actual_version and actual_version != version_hint:
        raise RuntimeError(
            f"external Skill POLARIS_SKILL_NAME={name!r} resolved version "
            f"{actual_version!r}, expected {version_hint!r}"
        )
    if not actual_version:
        raise RuntimeError(f"external Skill {namespace}/{name} has no active version")
    resource = wait_skill_downloadable(runtime, namespace, name, actual_version, timeout)
    return resource, actual_version


def skill_mount(namespace, resource, version):
    return {
        "id": str(getattr(resource, "id", 0) or 0),
        "name": f"{namespace}:{getattr(resource, 'name', '')}",
        "description": getattr(resource, "description", "") or "",
        "version": version,
    }


def create_service(console, namespace, name, service_type, fixture_id, kind):
    path = "/naming/v1/services"
    payload = [
        {
            "namespace": namespace,
            "name": name,
            "service_type": service_type,
            "metadata": {
                OWNER_KEY: OWNER,
                FIXTURE_KEY: fixture_id,
                KIND_KEY: kind,
            },
        }
    ]
    status, body = console.request("POST", path, payload)
    codes = batch_codes(body)
    if any(code not in (CODE_SUCCESS, CODE_EXISTED) for code in codes):
        raise RuntimeError(f"{format_failure('POST', path, body)} (HTTP {status})")
    if CODE_EXISTED in codes:
        service = query_service(console, namespace, name)
        if service is None or not service_owner_matches(service, fixture_id):
            raise RuntimeError(
                f"existing service {namespace}/{name} is not owned by fixture {fixture_id}"
            )


def update_service_mounts(console, namespace, name, mount):
    path = "/naming/v1/services"
    payload = [
        {
            "namespace": namespace,
            "name": name,
            "extended_metadata": [
                {"type": "EXTENDED_METADATA_SKILL", "agent_skill": mount},
            ],
        }
    ]
    status, body = console.request("PUT", path, payload)
    if not request_succeeded(body, accept=(CODE_SUCCESS, CODE_NO_NEED_UPDATE)):
        raise RuntimeError(f"{format_failure('PUT', path, body)} (HTTP {status})")


def query_service(console, namespace, name):
    query = urllib.parse.urlencode({"namespace": namespace, "name": name})
    body = console.request("GET", f"/naming/v1/services?{query}")[1]
    code = _code(body.get("code"))
    if code in (CODE_NOT_FOUND, CODE_NOT_FOUND_SERVICE):
        return None
    if code != CODE_SUCCESS:
        raise RuntimeError(
            f"querying service {namespace}/{name} failed: "
            f"code={code} info={body.get('info')!r}"
        )
    services = body.get("services") if isinstance(body.get("services"), list) else []
    matches = [
        item for item in services
        if isinstance(item, dict)
        and item.get("namespace") == namespace
        and item.get("name") == name
    ]
    return matches[0] if matches else None


def service_owner_matches(service, fixture_id):
    metadata = service.get("metadata") if isinstance(service, dict) else None
    if not isinstance(metadata, dict):
        return False
    return (
        metadata.get(OWNER_KEY) == OWNER
        and metadata.get(FIXTURE_KEY) == fixture_id
    )


def query_service_instances(console, namespace, name):
    query = urllib.parse.urlencode({"namespace": namespace, "service": name})
    body = console.request("GET", f"/naming/v1/instances?{query}")[1]
    code = _code(body.get("code"))
    if code in (CODE_NOT_FOUND, CODE_NOT_FOUND_SERVICE):
        return []
    if code != CODE_SUCCESS:
        raise RuntimeError(
            f"querying instances of {namespace}/{name} failed: "
            f"code={code} info={body.get('info')!r}"
        )
    instances = body.get("instances") if isinstance(body.get("instances"), list) else []
    return [item for item in instances if isinstance(item, dict)]


def wait_for_agent_mount(runtime, namespace, name, mount, instance_id, timeout):
    from polaris.pkg.model.service import ExtendedMetadata, GetAllInstancesRequest

    deadline = time.monotonic() + timeout
    last_error = "mounted Skill metadata is not visible yet"
    while time.monotonic() < deadline:
        try:
            response = runtime.get_all_instances(
                GetAllInstancesRequest(namespace=namespace, service=name, timeout=3000),
            )
        except Exception as error:  # noqa: BLE001 - retry until discovery cache refreshes
            last_error = f"GetAllInstances failed: {error}"
        else:
            mounts = []
            for meta in response.get_extended_metadata():
                if getattr(meta, "type", None) != ExtendedMetadata.SKILL:
                    continue
                item = getattr(meta, "agent_skill", None)
                if item is not None:
                    mounts.append(item)
            healthy = [
                item for item in response.get_instances()
                if item.get_id() == instance_id and item.is_healthy() and not item.is_isolated()
            ]
            if healthy and any(
                item.name == mount["name"] and item.version == mount["version"]
                for item in mounts
            ):
                return
            last_error = (
                f"mounts={[(item.name, item.version) for item in mounts]} "
                f"healthy_instance={bool(healthy)}"
            )
        time.sleep(0.25)
    raise RuntimeError(
        f"AI Agent service {namespace}/{name} did not expose mounted Skill "
        f"{mount['name']}@{mount['version']} within {timeout}s: {last_error}"
    )


def create_agent_service(
    console, runtime, namespace, fixture_id, host, mount, state, state_path, timeout,
):
    from polaris.pkg.model.server import InstanceRegisterRequest

    from polaris_ai.a2a._card import prepare_agent_card
    from polaris_ai.agentscope.cards import build_agent_card

    name = f"polaris-ai-e2e-agent-{fixture_id}"
    record = {
        "name": name,
        "namespace": namespace,
        "type": SERVICE_AI_AGENT,
        "mount": mount,
    }
    state["created"]["agent_service"] = record
    save_state(state_path, state)

    create_service(console, namespace, name, SERVICE_AI_AGENT, fixture_id, "agent")
    update_service_mounts(console, namespace, name, mount)

    card = build_agent_card(
        name=name,
        url=f"http://{_url_host(host)}:18080/",
        description=AGENT_DESCRIPTION,
        version=AGENT_VERSION,
    )
    prepared = prepare_agent_card(card)
    request = InstanceRegisterRequest(
        namespace=namespace,
        service=name,
        service_token=service_token(),
        host=host,
        port=1,
        version=AGENT_VERSION,
        protocol="",
        metadata={
            "ai-agent-name": name,
            "ai-agent-card": prepared.payload,
            "ai-a2a-version": prepared.a2a_version,
            "ai-agent-description": AGENT_DESCRIPTION,
            OWNER_KEY: OWNER,
            FIXTURE_KEY: fixture_id,
            KIND_KEY: "agent",
        },
        ttl=None,
        auto_heartbeat=False,
    )
    instance_id = runtime.register_instance(request)
    record["instance"] = {"id": instance_id, "host": host, "port": 1, "version": AGENT_VERSION}
    save_state(state_path, state)

    wait_for_agent_mount(runtime, namespace, name, mount, instance_id, timeout)
    return name


def mcp_contract(namespace, name):
    from polaris.pkg.model.contract import (
        ServiceContract,
        ServiceFeature,
        ServiceFeatureStatus,
        ServiceFeatureType,
    )

    return ServiceContract(
        namespace=namespace,
        service=name,
        protocol=MCP_PROTOCOL,
        version=MCP_VERSION,
        service_features=[
            ServiceFeature(
                type=ServiceFeatureType.MCP_TOOL,
                name="search_docs",
                description="Search fixture documents",
                content='{"name":"search_docs"}',
                status=ServiceFeatureStatus.ENABLED,
            ),
            ServiceFeature(
                type=ServiceFeatureType.MCP_TOOL,
                name="disabled_tool",
                description="Disabled by the fixture Service Contract",
                content='{"name":"disabled_tool"}',
                status=ServiceFeatureStatus.DISABLED,
            ),
        ],
    )


def wait_for_mcp(runtime, namespace, name, instance_id, timeout):
    from polaris.pkg.model.contract import (
        GetServiceContractRequest,
        ServiceFeatureStatus,
        ServiceFeatureType,
    )
    from polaris.pkg.model.service import GetHealthyInstancesRequest

    deadline = time.monotonic() + timeout
    last_error = "MCP instance and Service Contract are not visible yet"
    while time.monotonic() < deadline:
        try:
            response = runtime.get_healthy_instances(
                GetHealthyInstancesRequest(
                    namespace=namespace,
                    service=name,
                    timeout=3000,
                    exclude_offline_service=True,
                ),
            )
        except Exception as error:  # noqa: BLE001 - retry until discovery cache refreshes
            last_error = f"GetHealthyInstances failed: {error}"
            time.sleep(0.25)
            continue
        candidate = next(
            (
                item for item in response.get_instances()
                if item.get_id() == instance_id
                and item.is_healthy()
                and not item.is_isolated()
                and item.get_protocol() == MCP_PROTOCOL
                and MCP_PROTOCOL_VERSION
                in item.get_metadata().get("mcp-protocol-version", "")
            ),
            None,
        )
        if candidate is None:
            last_error = "MCP instance is not healthy or protocol metadata does not match"
            time.sleep(0.25)
            continue
        try:
            contract = runtime.get_service_contract(
                GetServiceContractRequest(
                    namespace=namespace,
                    service=name,
                    protocol=MCP_PROTOCOL,
                    version=MCP_VERSION,
                    timeout=3000,
                ),
            )
        except Exception as error:  # noqa: BLE001 - contract propagation can lag discovery
            last_error = f"GetServiceContract failed: {error}"
            time.sleep(0.25)
            continue
        if contract is None:
            last_error = "GetServiceContract returned no contract"
            time.sleep(0.25)
            continue
        mismatches = [
            f"{field}={value!r} (expected {expected!r})"
            for field, value, expected in (
                ("namespace", getattr(contract, "namespace", ""), namespace),
                ("service", getattr(contract, "service", ""), name),
                ("protocol", getattr(contract, "protocol", ""), MCP_PROTOCOL),
                ("version", getattr(contract, "version", ""), MCP_VERSION),
            )
            if value and value != expected
        ]
        if mismatches:
            last_error = f"Service Contract identity mismatch: {', '.join(mismatches)}"
            time.sleep(0.25)
            continue
        disabled = [
            feature.name
            for feature in getattr(contract, "service_features", ()) or ()
            if feature.type == ServiceFeatureType.MCP_TOOL
            and feature.status == ServiceFeatureStatus.DISABLED
        ]
        if "disabled_tool" in disabled:
            return
        # Several Polaris releases return contract metadata from the gRPC
        # GetServiceContract cache without ServiceFeature details. The contract
        # itself is still readable and usable by PolarisMCPResolver, which is
        # what the real MCP E2E case requires.
        log(
            f"MCP Service Contract {namespace}/{name} is readable, but "
            "GetServiceContract returned no disabled Tool details; "
            "disabled_tool filtering cannot be asserted on this server"
        )
        return
    raise RuntimeError(
        f"MCP service {namespace}/{name} is not discoverable with its Service Contract "
        f"within {timeout}s: {last_error}"
    )


def create_mcp_service(console, runtime, namespace, fixture_id, host, state, state_path, timeout):
    from polaris.pkg.model.server import InstanceRegisterRequest

    name = f"polaris-ai-e2e-mcp-{fixture_id}"
    record = {
        "name": name,
        "namespace": namespace,
        "type": SERVICE_MCP_SERVER,
        "contract": {
            "type": name,
            "protocol": MCP_PROTOCOL,
            "version": MCP_VERSION,
        },
    }
    state["created"]["mcp_service"] = record
    save_state(state_path, state)

    create_service(console, namespace, name, SERVICE_MCP_SERVER, fixture_id, "mcp")
    request = InstanceRegisterRequest(
        namespace=namespace,
        service=name,
        service_token=service_token(),
        host=host,
        port=18081,
        version=MCP_VERSION,
        protocol=MCP_PROTOCOL,
        metadata={
            "mcp-server-name": name,
            "mcp-protocol-version": MCP_PROTOCOL_VERSION,
            "mcp-endpoint-path": "/mcp",
            "mcp-scheme": "http",
            OWNER_KEY: OWNER,
            FIXTURE_KEY: fixture_id,
            KIND_KEY: "mcp",
        },
        ttl=None,
        auto_heartbeat=False,
    )
    instance_id = runtime.register_instance(request)
    record["instance"] = {
        "id": instance_id,
        "host": host,
        "port": 18081,
        "version": MCP_VERSION,
    }
    save_state(state_path, state)

    runtime.report_service_contract(mcp_contract(namespace, name))
    wait_for_mcp(runtime, namespace, name, instance_id, timeout)
    return name


def effective_environment(created_env):
    effective = {}
    for key in ENV_KEYS:
        configured = os.getenv(key, "").strip()
        effective[key] = configured or created_env.get(key, "")
    return effective


def describe_state(state):
    created_env = state.get("created_env") or {}
    effective = state.get("effective_env") or {}
    created = state.get("created") or {}
    external = set(state.get("external") or ())
    log(
        f"namespace={state.get('namespace')} server={state.get('server')} "
        f"fixture_id={state.get('fixture_id')}"
    )
    for env_key, label in (
        ("POLARIS_SKILL_NAME", "Skill"),
        ("POLARIS_AGENT_SERVICE", "AI Agent service"),
        ("POLARIS_MCP_SERVICE", "MCP service"),
    ):
        source = "external" if env_key in external or not created_env.get(env_key) else "created"
        log(f"{label}: {effective.get(env_key, '') or '<unset>'} ({source})")
    if "POLARIS_SKILL_VERSION" in created_env or effective.get("POLARIS_SKILL_VERSION"):
        log(f"Skill version: {effective.get('POLARIS_SKILL_VERSION', '') or '<active>'}")
    skill = created.get("skill")
    if skill:
        log(f"Published Skill: {skill.get('namespace')}/{skill.get('name')}@{skill.get('version')}")
    agent = created.get("agent_service")
    if agent:
        mount = agent.get("mount") or {}
        log(
            f"Mounted Skill metadata: {mount.get('name')}@{mount.get('version')} "
            f"on {agent.get('namespace')}/{agent.get('name')}"
        )
    mcp = created.get("mcp_service")
    if mcp:
        contract = mcp.get("contract") or {}
        log(
            f"MCP Service Contract: {mcp.get('namespace')}/{mcp.get('name')} "
            f"protocol={contract.get('protocol')} version={contract.get('version')}"
        )


def prepare(args):
    state_path = Path(args.state)
    if state_path.exists():
        raise RuntimeError(
            f"fixture state already exists: {state_path}; clean it first or choose a new --state"
        )
    namespace = args.namespace.strip()
    if not namespace or namespace == "default":
        raise RuntimeError("namespace must not be empty or default")
    server = args.server.strip()
    if not server:
        raise RuntimeError("--server is required")
    console_address = args.console_address or derive_console_address(server)
    skill_address = args.skill_address or derive_skill_address(server)
    work_dir = Path(args.work_dir).resolve()
    state = {
        "version": 1,
        "server": server,
        "namespace": namespace,
        "console": console_address,
        "skill_address": skill_address,
        "work_dir": str(work_dir),
        "run_id": args.run_id,
        "fixture_id": generate_fixture_id(),
        "started_at": _utc_now(),
        "created": {},
        "created_env": {},
        "external": [],
        "effective_env": {},
    }
    external_skill = os.getenv("POLARIS_SKILL_NAME", "").strip()
    external_agent = os.getenv("POLARIS_AGENT_SERVICE", "").strip()
    external_mcp = os.getenv("POLARIS_MCP_SERVICE", "").strip()
    if external_skill and external_agent and external_mcp:
        state["external"] = [
            "POLARIS_SKILL_NAME",
            "POLARIS_AGENT_SERVICE",
            "POLARIS_MCP_SERVICE",
        ]
        state["effective_env"] = effective_environment(state["created_env"])
        save_state(state_path, state)
        write_env_file(args.env_file, state["created_env"])
        describe_state(state)
        log("All three fixture values are provided externally; nothing was created.")
        return 0

    console = ConsoleClient(console_address, timeout=args.request_timeout)
    created_env = state["created_env"]
    ensure_namespace(console, namespace)
    with PolarisRuntime(
        server,
        work_dir,
        skill_address=skill_address,
        timeout_ms=int(args.request_timeout * 1000),
    ) as runtime:
        host = args.host or local_host(server)
        if external_skill:
            state["external"].append("POLARIS_SKILL_NAME")
            resource, skill_version = resolve_external_skill(
                runtime,
                namespace,
                external_skill,
                os.getenv("POLARIS_SKILL_VERSION", "").strip(),
                args.timeout,
            )
        else:
            resource, skill_version = create_published_skill(
                console, runtime, namespace, state["fixture_id"],
                state, state_path, args.timeout,
            )
            created_env["POLARIS_SKILL_NAME"] = resource.name
            created_env["POLARIS_SKILL_VERSION"] = skill_version
            state["effective_env"] = effective_environment(created_env)
            save_state(state_path, state)
            write_env_file(args.env_file, created_env)

        if external_agent:
            state["external"].append("POLARIS_AGENT_SERVICE")
        else:
            mount = skill_mount(namespace, resource, skill_version)
            created_env["POLARIS_AGENT_SERVICE"] = create_agent_service(
                console, runtime, namespace, state["fixture_id"], host,
                mount, state, state_path, args.timeout,
            )
        state["effective_env"] = effective_environment(created_env)
        save_state(state_path, state)
        write_env_file(args.env_file, created_env)

        if external_mcp:
            state["external"].append("POLARIS_MCP_SERVICE")
        else:
            created_env["POLARIS_MCP_SERVICE"] = create_mcp_service(
                console, runtime, namespace, state["fixture_id"], host,
                state, state_path, args.timeout,
            )
        state["effective_env"] = effective_environment(created_env)
        state["finished_at"] = _utc_now()
        save_state(state_path, state)
        write_env_file(args.env_file, created_env)
    describe_state(state)
    return 0


def deregister_instances(console, runtime, namespace, name):
    from polaris.pkg.model.server import InstanceDeRegisterRequest

    errors = []
    instances = query_service_instances(console, namespace, name)
    for item in instances:
        try:
            port = int(item.get("port", 0) or 0)
            host = str(item.get("host", "") or "")
            instance_id = str(item.get("id", "") or "")
            if not host or port <= 0 or not instance_id:
                raise ValueError("instance identity is incomplete")
            runtime.deregister_instance(
                InstanceDeRegisterRequest(
                    namespace=namespace,
                    service=name,
                    service_token=service_token(),
                    host=host,
                    port=port,
                    instance_id=instance_id,
                ),
            )
        except Exception as error:  # noqa: BLE001 - service deletion decides the final result
            errors.append(
                f"deregistering {namespace}/{name} instance {item.get('id', '')}: {error}"
            )
    return errors


def delete_mcp_contract(console, namespace, name, contract):
    path = "/naming/v1/service/contracts/delete"
    payload = [
        {
            "namespace": namespace,
            "service": name,
            "type": contract.get("type") or name,
            "protocol": contract.get("protocol", MCP_PROTOCOL),
            "version": contract.get("version", MCP_VERSION),
        }
    ]
    status, body = console.request("POST", path, payload)
    if not request_succeeded(
        body, accept=(CODE_SUCCESS, CODE_NOT_FOUND, CODE_NOT_FOUND_SERVICE),
    ):
        return f"{format_failure('POST', path, body)} (HTTP {status})"
    return None


def contract_exists(runtime, namespace, name, contract):
    from polaris.pkg.model.contract import GetServiceContractRequest

    try:
        result = runtime.get_service_contract(
            GetServiceContractRequest(
                namespace=namespace,
                service=name,
                protocol=contract.get("protocol", MCP_PROTOCOL),
                version=contract.get("version", MCP_VERSION),
                timeout=3000,
            ),
        )
    except Exception:  # noqa: BLE001 - a missing contract is the expected cleanup result
        return False
    return result is not None


def cleanup_service(console, runtime, namespace, record, fixture_id, timeout):
    name = record["name"]
    service = query_service(console, namespace, name)
    if service is None:
        log(f"Service already absent: {namespace}/{name}")
        return []
    if not service_owner_matches(service, fixture_id):
        return [
            f"refusing to delete {namespace}/{name}: ownership metadata does not match "
            f"fixture {fixture_id}"
        ]
    deadline = time.monotonic() + timeout
    last_error = ""
    deregister_errors = []
    while True:
        try:
            deregister_errors = deregister_instances(console, runtime, namespace, name)
        except Exception as error:  # noqa: BLE001 - retry until the cleanup deadline
            deregister_errors = [f"querying instances: {error}"]
        path = "/naming/v1/services/delete"
        try:
            status, body = console.request(
                "POST", path, [{"namespace": namespace, "name": name}],
            )
        except Exception as error:  # noqa: BLE001 - retry until the cleanup deadline
            last_error = f"service delete failed: {error}"
        else:
            if request_succeeded(
                body, accept=(CODE_SUCCESS, CODE_NOT_FOUND, CODE_NOT_FOUND_SERVICE),
            ):
                log(f"Deleted service: {namespace}/{name}")
                return []
            last_error = f"{format_failure('POST', path, body)} (HTTP {status})"
        if time.monotonic() >= deadline:
            return [
                *deregister_errors,
                f"deleting service {namespace}/{name}: {last_error}",
            ]
        time.sleep(0.5)


def cleanup_skill(console, namespace, record, fixture_id):
    name = record["name"]
    query = urllib.parse.urlencode({"namespace": namespace, "name": name})
    path = f"/skill/v1/skills?{query}"
    status, body = console.request("GET", path)
    code = _code(body.get("code"))
    if code == CODE_NOT_FOUND:
        log(f"Skill already absent: {namespace}/{name}")
        return []
    if code != CODE_SUCCESS:
        return [f"querying Skill {namespace}/{name}: code={code} info={body.get('info')!r}"]
    if not skill_owner_matches(body, namespace, name, fixture_id):
        return [
            f"refusing to delete {namespace}/{name}: ownership metadata does not match "
            f"fixture {fixture_id}"
        ]
    status, deleted = console.request("DELETE", path)
    if _code(deleted.get("code")) not in (CODE_SUCCESS, CODE_NOT_FOUND):
        return [f"{format_failure('DELETE', path, deleted)} (HTTP {status})"]
    log(f"Deleted Skill: {namespace}/{name}")
    return []


def cleanup(args):
    state_path = Path(args.state)
    if not state_path.exists():
        log(f"No fixture state to clean: {state_path}")
        return 0
    state = json.loads(state_path.read_text(encoding="utf-8"))
    created = state.get("created") or {}
    namespace = state.get("namespace", "")
    fixture_id = state.get("fixture_id", "")
    if getattr(args, "dry_run", False):
        for kind, label in (
            ("mcp_service", "MCP service"),
            ("agent_service", "AI Agent service"),
            ("skill", "Skill"),
        ):
            record = created.get(kind)
            if isinstance(record, dict) and record.get("name"):
                log(f"Would delete {label}: {namespace}/{record['name']}")
        return 0
    errors = []
    console = ConsoleClient(
        args.console_address or state.get("console") or derive_console_address(state["server"]),
        timeout=args.request_timeout,
    )
    work_dir = args.work_dir or state.get("work_dir") or "cloud-fixtures"
    runtime = None
    try:
        if created:
            try:
                runtime = PolarisRuntime(
                    state["server"],
                    work_dir,
                    skill_address=state.get("skill_address") or "",
                    timeout_ms=int(args.request_timeout * 1000),
                )
            except Exception as error:  # noqa: BLE001 - still delete Console-owned Skill
                errors.append(f"initializing SDK runtime for cleanup: {error}")
        mcp = created.get("mcp_service")
        if mcp:
            service = None
            try:
                service = query_service(console, namespace, mcp["name"])
            except Exception as error:  # noqa: BLE001 - report and continue other resources
                errors.append(f"querying MCP service {namespace}/{mcp['name']}: {error}")
            contract_delete_failed = False
            if service is not None and service_owner_matches(service, fixture_id):
                contract = mcp.get("contract") or {
                    "type": mcp["name"], "protocol": MCP_PROTOCOL, "version": MCP_VERSION,
                }
                error = delete_mcp_contract(console, namespace, mcp["name"], contract)
                if error:
                    contract_delete_failed = True
                    log(f"WARNING: MCP contract deletion returned: {error}")
            elif service is not None:
                errors.append(
                    f"refusing to delete MCP contract for {namespace}/{mcp['name']}: "
                    "ownership metadata does not match"
                )
            if runtime is not None:
                try:
                    errors.extend(
                        cleanup_service(
                            console, runtime, namespace, mcp, fixture_id, args.timeout,
                        )
                    )
                except Exception as error:  # noqa: BLE001 - report and continue other resources
                    errors.append(f"cleaning MCP service {namespace}/{mcp['name']}: {error}")
                if service is not None and contract_delete_failed and contract_exists(
                    runtime, namespace, mcp["name"], mcp.get("contract") or {},
                ):
                    errors.append(
                        f"MCP Service Contract for {namespace}/{mcp['name']} still exists"
                    )
            elif service is not None:
                errors.append(
                    f"deleting MCP service {namespace}/{mcp['name']}: SDK runtime unavailable"
                )
        agent = created.get("agent_service")
        if agent:
            if runtime is not None:
                try:
                    errors.extend(
                        cleanup_service(
                            console, runtime, namespace, agent, fixture_id, args.timeout,
                        )
                    )
                except Exception as error:  # noqa: BLE001 - report and continue other resources
                    errors.append(
                        f"cleaning AI Agent service {namespace}/{agent['name']}: {error}"
                    )
            else:
                errors.append(
                    f"deleting AI Agent service {namespace}/{agent['name']}: "
                    "SDK runtime unavailable"
                )
        skill = created.get("skill")
        if skill:
            try:
                errors.extend(cleanup_skill(console, namespace, skill, fixture_id))
            except Exception as error:  # noqa: BLE001 - report and finish cleanup
                errors.append(f"cleaning Skill {namespace}/{skill.get('name')}: {error}")
    except Exception as error:  # noqa: BLE001 - persist what failed and return non-zero
        errors.append(f"fixture cleanup failed: {error}")
    finally:
        if runtime is not None:
            runtime.close()

    state["cleanup"] = {
        "attempted_at": _utc_now(),
        "errors": errors,
    }
    save_state(state_path, state)
    if errors:
        for error in errors:
            log(f"ERROR: {error}")
        return 1
    log("Fixture cleanup complete.")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare_parser = subparsers.add_parser(
        "prepare", help="create and verify the Skill, mounted AI Agent and MCP fixtures",
    )
    prepare_parser.add_argument("--server", required=True, help="Polaris registry address host:port")
    prepare_parser.add_argument("--namespace", required=True, help="isolated E2E namespace")
    prepare_parser.add_argument("--state", required=True, help="fixture ownership state JSON file")
    prepare_parser.add_argument("--env-file", help="write created POLARIS_* values to this file")
    prepare_parser.add_argument("--work-dir", default="cloud-fixtures", help="SDK cache and log root")
    prepare_parser.add_argument("--run-id", default="", help="cloud run ID recorded in the state")
    prepare_parser.add_argument("--host", help="advertised instance IP; default: route source IP")
    prepare_parser.add_argument("--console-address", help="override the Polaris Console HTTP address")
    prepare_parser.add_argument("--skill-address", help="override the Skill gRPC address")
    prepare_parser.add_argument(
        "--timeout", type=float, default=60, help="visibility timeout per resource in seconds",
    )
    prepare_parser.add_argument(
        "--request-timeout", type=float, default=20, help="single HTTP request timeout in seconds",
    )

    cleanup_parser = subparsers.add_parser(
        "cleanup", help="delete only the fixtures recorded in a state file",
    )
    cleanup_parser.add_argument("--state", required=True, help="fixture ownership state JSON file")
    cleanup_parser.add_argument(
        "--dry-run", action="store_true", help="preview recorded fixtures without deleting",
    )
    cleanup_parser.add_argument("--work-dir", help="override the SDK cache and log root")
    cleanup_parser.add_argument("--console-address", help="override the Polaris Console HTTP address")
    cleanup_parser.add_argument(
        "--timeout", type=float, default=60, help="deletion retry timeout in seconds",
    )
    cleanup_parser.add_argument(
        "--request-timeout", type=float, default=20, help="single HTTP request timeout in seconds",
    )
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if getattr(args, "timeout", 0) <= 0:
        raise SystemExit("--timeout must be positive")
    if getattr(args, "request_timeout", 0) <= 0:
        raise SystemExit("--request-timeout must be positive")
    try:
        if args.command == "prepare":
            return prepare(args)
        return cleanup(args)
    except Exception as error:  # noqa: BLE001 - CLI boundary reports one actionable error
        log(f"ERROR: {error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
