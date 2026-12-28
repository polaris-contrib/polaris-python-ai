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

"""Own, verify and clean up Polaris resources for monitoring verification."""

from __future__ import annotations

import json
import os
import secrets
import socket
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

OWNER = "polaris-python-ai-monitoring"
RUN_KEY = "polaris.python.ai.monitoring.run_id"
OWNER_KEY = "polaris.python.ai.monitoring.owner"

SERVICE_AI_AGENT = "SERVICE_TYPE_AI_AGENT"
SERVICE_MCP_SERVER = "SERVICE_TYPE_MCP_SERVER"

CODE_SUCCESS = 200000
CODE_NO_NEED_UPDATE = 200002
CODE_EXISTED = 400201
CODE_NOT_FOUND = 400202
CODE_NOT_FOUND_SERVICE = 400301
AUTH_CODES = {403001, 403002}

def log(message: str):
    print(f"[monitoring] {message}", flush=True)


def _code(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _url_host(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def normalize_server_address(value: str, default_port: int = 8091) -> tuple[str, str, int]:
    """Normalize a host or host:port into a gRPC address, host and port."""
    text = str(value or "").strip()
    if not text:
        raise ValueError("Polaris server address is required")
    if "://" in text:
        parsed = urllib.parse.urlsplit(text)
        if parsed.hostname is None:
            raise ValueError(f"invalid Polaris server address: {value!r}")
        host = parsed.hostname
        port = parsed.port or default_port
    elif text.startswith("["):
        host, separator, rest = text[1:].partition("]")
        if not separator:
            raise ValueError(f"invalid IPv6 server address: {value!r}")
        port = int(rest[1:]) if rest.startswith(":") else default_port
    elif text.count(":") == 1:
        host, port_text = text.rsplit(":", 1)
        port = int(port_text)
    else:
        host, port = text, default_port
    if not host or not 0 < int(port) < 65536:
        raise ValueError(f"invalid Polaris server address: {value!r}")
    address = f"{_url_host(host)}:{int(port)}"
    return address, host, int(port)


def derive_console_address(host: str, port: int = 8090, configured: str = "") -> str:
    if configured.strip():
        return configured.strip().rstrip("/")
    return f"http://{_url_host(host)}:{port}"


def local_host(server_address: str) -> str:
    address, _, _ = normalize_server_address(server_address)
    host, port = address.rsplit(":", 1)
    host = host.strip("[]")
    with socket.create_connection((host, int(port)), timeout=5) as connection:
        return connection.getsockname()[0]


def service_token() -> str:
    return (
        os.getenv("POLARIS_E2E_SERVICE_TOKEN")
        or os.getenv("POLARIS_SERVICE_TOKEN")
        or os.getenv("POLARIS_TOKEN", "")
    )


def console_tokens() -> list[str]:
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
    return values or [""]


def generate_run_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"monitoring-{stamp}-{secrets.token_hex(3)}"


def default_service_name(run_id: str, kind: str) -> str:
    suffix = kind
    safe = "".join(
        char if char.isalnum() or char in "-_" else "-"
        for char in run_id.strip()
    ).strip("-")
    return f"polaris-ai-mon-{safe[:48]}-{suffix}"


@dataclass
class ConsoleClient:
    """Minimal Polaris Console HTTP client with token fallback."""

    address: str
    timeout: int = 20

    def __post_init__(self):
        self.address = self.address.rstrip("/")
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
            raise RuntimeError(
                f"Polaris console {method} {path} returned an unexpected payload"
            )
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


def batch_codes(body: dict) -> list[int]:
    codes = [_code(body.get("code"))]
    responses = body.get("responses")
    if isinstance(responses, list):
        codes.extend(
            _code(item.get("code", CODE_SUCCESS))
            for item in responses
            if isinstance(item, dict)
        )
    return codes


def request_succeeded(body: dict, *, accept=(CODE_SUCCESS,)) -> bool:
    return all(code in accept for code in batch_codes(body))


def ensure_namespace(console: ConsoleClient, namespace: str):
    path = "/naming/v1/namespaces"
    status, body = console.request(
        "POST",
        path,
        [{"name": namespace, "comment": "polaris-python-ai monitoring verification"}],
    )
    if not request_succeeded(body, accept=(CODE_SUCCESS, CODE_EXISTED)):
        raise RuntimeError(f"POST {path} failed at {console.address} (HTTP {status}): {body}")


def query_service(console: ConsoleClient, namespace: str, name: str):
    query = urllib.parse.urlencode({"namespace": namespace, "name": name})
    status, body = console.request("GET", f"/naming/v1/services?{query}")
    code = _code(body.get("code"))
    if code in (CODE_NOT_FOUND, CODE_NOT_FOUND_SERVICE):
        return None
    if code != CODE_SUCCESS:
        raise RuntimeError(
            f"querying service {namespace}/{name} failed (HTTP {status}): {body}"
        )
    services = body.get("services") if isinstance(body.get("services"), list) else []
    matches = [
        item for item in services
        if isinstance(item, dict)
        and item.get("namespace") == namespace
        and item.get("name") == name
    ]
    return matches[0] if matches else None


def service_owned_by_run(service: dict, run_id: str) -> bool:
    metadata = service.get("metadata") if isinstance(service, dict) else None
    return bool(
        isinstance(metadata, dict)
        and metadata.get(OWNER_KEY) == OWNER
        and metadata.get(RUN_KEY) == run_id
    )


def create_service(
    console: ConsoleClient,
    namespace: str,
    name: str,
    service_type: str,
    run_id: str,
    *,
    metadata=None,
):
    path = "/naming/v1/services"
    payload = [
        {
            "namespace": namespace,
            "name": name,
            "service_type": service_type,
            "comment": "polaris-python-ai monitoring verification",
            "metadata": {
                **(metadata or {}),
                OWNER_KEY: OWNER,
                RUN_KEY: run_id,
            },
        }
    ]
    status, body = console.request("POST", path, payload)
    if not request_succeeded(body, accept=(CODE_SUCCESS, CODE_EXISTED)):
        raise RuntimeError(f"POST {path} failed at {console.address} (HTTP {status}): {body}")
    service = query_service(console, namespace, name)
    if service is None or not service_owned_by_run(service, run_id):
        raise RuntimeError(
            f"refusing to use existing unowned service {namespace}/{name}: {service!r}"
        )
    return {
        "namespace": namespace,
        "name": name,
        "service_type": service_type,
        "id": str(service.get("id", "") or ""),
    }


def prepare_resources(
    console: ConsoleClient,
    namespace: str,
    run_id: str,
    agent_service: str,
    mcp_service: str,
    *,
    state_path=None,
    remote_service: str = "",
) -> dict:
    state = {
        "namespace": namespace,
        "run_id": run_id,
        "owner": OWNER,
    }
    if state_path is not None:
        _write_state(state_path, state)
    ensure_namespace(console, namespace)
    services = [
        ("agent", agent_service, SERVICE_AI_AGENT, None),
        ("mcp", mcp_service, SERVICE_MCP_SERVER, None),
    ]
    if remote_service:
        services.append(("remote", remote_service, SERVICE_AI_AGENT, {
            "ai-agent-protocols": "langgraph",
            "ai-agent-description": "LangGraph native monitoring fixture",
        }))
    for kind, name, service_type, metadata in services:
        state[kind] = {
            "namespace": namespace,
            "name": name,
            "service_type": service_type,
            "id": "",
            "pending": True,
        }
        if state_path is not None:
            _write_state(state_path, state)
        state[kind] = create_service(
            console, namespace, name, service_type, run_id, metadata=metadata,
        )
        if state_path is not None:
            _write_state(state_path, state)
    return state


def _write_state(path, state: dict):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(state, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def query_instances(console: ConsoleClient, namespace: str, service: str) -> list[dict]:
    query = urllib.parse.urlencode({"namespace": namespace, "service": service})
    status, body = console.request("GET", f"/naming/v1/instances?{query}")
    code = _code(body.get("code"))
    if code in (CODE_NOT_FOUND, CODE_NOT_FOUND_SERVICE):
        return []
    if code != CODE_SUCCESS:
        raise RuntimeError(
            f"querying instances of {namespace}/{service} failed (HTTP {status}): {body}"
        )
    instances = body.get("instances") if isinstance(body.get("instances"), list) else []
    return [item for item in instances if isinstance(item, dict)]


def deregister_instances(
    console: ConsoleClient,
    grpc_address: str,
    namespace: str,
    service: str,
) -> list[str]:
    """Best-effort deregistration after a provider exits unexpectedly."""
    from polaris.api.config import init_context_by_config
    from polaris.api.log import LogOptions
    from polaris.api.provider import ProviderAPI
    from polaris.pkg.config.api import Configuration
    from polaris.pkg.model.server import InstanceDeRegisterRequest

    instances = query_instances(console, namespace, service)
    if not instances:
        return []
    errors = []
    config = Configuration()
    config.set_default()
    config.get_global().get_server_connector().addresses = [grpc_address]
    token = os.getenv("POLARIS_TOKEN", "")
    if token:
        config.get_global().get_server_connector().token = token
    config.get_global().get_admin().port = 0
    config.get_global().get_stat_reporter().enable = False
    config.get_global().get_event_reporter().enable = False
    with tempfile.TemporaryDirectory(prefix="polaris-monitoring-cleanup-") as directory:
        config.get_consumer().get_local_cache().persist_dir = directory
        sdk = init_context_by_config(
            config,
            log_options=LogOptions(log_dir=directory),
        )
        try:
            provider = ProviderAPI(sdk)
            for item in instances:
                host = str(item.get("host", "") or "")
                port = int(item.get("port", 0) or 0)
                instance_id = str(item.get("id", "") or "")
                if not host or port <= 0 or not instance_id:
                    errors.append(f"incomplete instance identity: {item!r}")
                    continue
                try:
                    provider.deregister_instance(
                        InstanceDeRegisterRequest(
                            namespace=namespace,
                            service=service,
                            service_token=service_token(),
                            host=host,
                            port=port,
                            instance_id=instance_id,
                        )
                    )
                except Exception as error:
                    errors.append(str(error))
        finally:
            sdk.destroy()
    return errors


def delete_mcp_contracts(
    console: ConsoleClient,
    namespace: str,
    service: str,
) -> list[str]:
    """Delete every Service Contract version reported for one owned MCP service."""
    from examples.agentscope.monitoring.scenario import MCP_PROTOCOL, MCP_VERSION

    errors = []
    query = urllib.parse.urlencode({"namespace": namespace, "service": service})
    status, body = console.request("GET", f"/naming/v1/service/contracts?{query}")
    code = _code(body.get("code"))
    contracts = []
    if code == CODE_SUCCESS:
        for key in ("data", "contracts"):
            value = body.get(key)
            if isinstance(value, list):
                contracts.extend(item for item in value if isinstance(item, dict))
    elif code not in (CODE_NOT_FOUND, CODE_NOT_FOUND_SERVICE):
        errors.append(
            f"querying Service Contract for {namespace}/{service} failed "
            f"(HTTP {status}): {body}"
        )
    if not contracts:
        contracts = [{
            "type": service,
            "protocol": MCP_PROTOCOL,
            "version": MCP_VERSION,
        }]
    for contract in contracts:
        payload = [{
            "namespace": namespace,
            "service": service,
            "type": contract.get("type") or contract.get("name") or service,
            "protocol": contract.get("protocol") or MCP_PROTOCOL,
            "version": contract.get("version") or MCP_VERSION,
        }]
        path = "/naming/v1/service/contracts/delete"
        status, deleted = console.request("POST", path, payload)
        if not request_succeeded(
            deleted,
            accept=(CODE_SUCCESS, CODE_NO_NEED_UPDATE, CODE_NOT_FOUND, CODE_NOT_FOUND_SERVICE),
        ):
            errors.append(
                f"deleting Service Contract for {namespace}/{service} failed "
                f"(HTTP {status}): {deleted}"
            )
    return errors


def delete_owned_service(console: ConsoleClient, state: dict, kind: str) -> list[str]:
    record = state.get(kind) if isinstance(state, dict) else None
    if not isinstance(record, dict):
        return [f"missing ownership record for {kind}"]
    namespace = record.get("namespace", "")
    name = record.get("name", "")
    run_id = state.get("run_id", "")
    if not namespace or not name or not run_id:
        return [f"incomplete ownership record for {kind}"]
    service = query_service(console, namespace, name)
    if service is None:
        return []
    if not service_matches_record(service, record, run_id):
        return [f"refusing to delete unowned service {namespace}/{name}"]
    errors = []
    if kind == "mcp":
        errors.extend(delete_mcp_contracts(console, namespace, name))
    path = "/naming/v1/services/delete"
    status, body = console.request(
        "POST", path, [{"namespace": namespace, "name": name}],
    )
    if not request_succeeded(
        body,
        accept=(CODE_SUCCESS, CODE_NOT_FOUND, CODE_NOT_FOUND_SERVICE),
    ):
        errors.append(
            f"deleting service {namespace}/{name} failed (HTTP {status}): {body}"
        )
    return errors


def service_matches_record(service: dict, record: dict, run_id: str) -> bool:
    """Whether one live service still has the exact recorded run ownership."""
    if not service_owned_by_run(service, run_id):
        return False
    expected_id = str(record.get("id", "") or "")
    actual_id = str(service.get("id", "") or "")
    return not expected_id or not actual_id or expected_id == actual_id


def _append_errors(errors: list[str], values) -> list[str]:
    for value in values:
        text = str(value)
        if text not in errors:
            errors.append(text)
    return errors


def _is_permanent_cleanup_error(error) -> bool:
    """Whether retrying the same Console/SDK failure cannot succeed."""
    code = getattr(error, "err_code", None)
    if code in AUTH_CODES:
        return True
    text = str(error)
    return (
        any(str(item) in text for item in AUTH_CODES)
        or "HTTP 401" in text
        or "HTTP 403" in text
    )


def cleanup_resources(
    console: ConsoleClient,
    state: dict,
    *,
    grpc_address: str,
    timeout: float = 15.0,
) -> dict:
    """Delete only resources owned by this run, retrying transient cache states.

    Ownership is verified before instance deregistration so a stale state file or
    reused service name can never remove another run's instances.
    """
    deadline = time.monotonic() + timeout
    pending = [
        kind for kind in ("mcp", "agent", "remote")
        if isinstance(state.get(kind), dict) and state[kind].get("name")
    ]
    if not pending:
        return {"ok": True, "remaining": [], "errors": [], "attempts": {}}
    permanent: list[str] = []
    errors: list[str] = []
    attempts = {kind: 0 for kind in pending}
    while pending and time.monotonic() < deadline:
        next_remaining = []
        for kind in pending:
            attempts[kind] += 1
            record = state.get(kind, {})
            namespace = record.get("namespace", "")
            name = record.get("name", "")
            run_id = state.get("run_id", "")
            if not namespace or not name or not run_id:
                permanent.append(kind)
                _append_errors(errors, [f"incomplete ownership record for {kind}"])
                continue
            try:
                service = query_service(console, namespace, name)
            except Exception as error:
                _append_errors(errors, [str(error)])
                if _is_permanent_cleanup_error(error):
                    permanent.append(kind)
                else:
                    next_remaining.append(kind)
                continue
            if service is None:
                continue
            if not service_matches_record(service, record, run_id):
                permanent.append(kind)
                _append_errors(
                    errors,
                    [f"refusing to deregister or delete unowned service "
                     f"{namespace}/{name}"],
                )
                continue
            try:
                deregister_errors = deregister_instances(
                    console, grpc_address, namespace, name,
                )
            except Exception as error:
                deregister_errors = [str(error)]
            if deregister_errors:
                _append_errors(errors, deregister_errors)
                if any(_is_permanent_cleanup_error(error)
                       for error in deregister_errors):
                    permanent.append(kind)
                else:
                    next_remaining.append(kind)
                continue
            try:
                delete_errors = delete_owned_service(console, state, kind)
            except Exception as error:
                delete_errors = [str(error)]
            if delete_errors:
                _append_errors(errors, delete_errors)
                if any(_is_permanent_cleanup_error(error)
                       for error in delete_errors):
                    permanent.append(kind)
                else:
                    next_remaining.append(kind)
            else:
                log(f"cleaned owned resource: {namespace}/{name}")
        pending = next_remaining
        if pending:
            time.sleep(0.5)
    remaining = pending + [kind for kind in permanent if kind not in pending]
    if remaining:
        return {
            "ok": False,
            "remaining": remaining,
            "errors": errors,
            "attempts": attempts,
        }
    return {"ok": True, "remaining": [], "errors": [], "attempts": attempts}
